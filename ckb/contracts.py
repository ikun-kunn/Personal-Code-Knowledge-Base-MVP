"""Local, evidence-linked change contracts for trusted Git worktrees.

The baseline is the actual working tree (including pre-existing uncommitted
changes), not HEAD. Verification reports observations, not proof of runtime
correctness. No source, rule or Git index is edited by this module.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from os.path import normcase
from pathlib import Path

from .doctor import knowledge_health
from .evidence import knowledge_requirements
from .impact import analyze_impact
from .indexer import index
from .language_structure import structural_language
from .lint import lint_available, lint_rules
from .model import card_applies, is_test_path, normalize_scope
from .project import _local_path, config_for, load_cards, validate
from .retrieval import context_details
from .storage import IndexStore


_VERSION = 1
_MAX_FILES = 20000
_MAX_IMPACT_TARGETS = 5
_MAX_REPORTED_CHANGES = 200
TEST_PROFILES = ("none", "python-unittest")
_ID = re.compile(r"[0-9a-f]{32}")


def _digest(value) -> str:
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scopes(scopes: list[str]) -> list[str]:
    if not isinstance(scopes, list) or not scopes or len(scopes) > 64:
        raise ValueError("Provide 1–64 project-relative contract scopes")
    result = []
    for scope in scopes:
        scope = normalize_scope(scope)
        if not scope:
            raise ValueError("Contract scopes must not be empty; use ** for the whole project")
        if scope not in result:
            result.append(scope)
    return result


def _in_scope(path: str, scopes: list[str]) -> bool:
    return any(card_applies(path, scope) or
               (not any(ch in scope for ch in "*?[]") and path.startswith(scope + "/"))
               for scope in scopes)


def _git(root: Path, *args: str) -> bytes:
    try:
        return subprocess.run(["git", "-C", str(root), *args], stdin=subprocess.DEVNULL,
                              capture_output=True, check=True, timeout=20).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise ValueError("Change contracts require an accessible Git working tree at the project root") from exc


def _observed_paths(root: Path) -> set[str]:
    try:
        git_root = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").rstrip(b"\r\n"))).resolve()
        if normcase(str(git_root)) != normcase(str(root)):
            raise ValueError("The contract root must be the Git worktree root")
        raw = _git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
        paths = {item.decode("utf-8") for item in raw.split(b"\0") if item}
    except UnicodeError as exc:
        raise ValueError("Contract cannot represent a non-UTF-8 Git path") from exc
    # Project metadata is authoritative even when a project's ignore rules
    # exclude it. Derived SQLite files and contract receipts are never inputs.
    paths.add(".ckb/config.json")
    knowledge = _local_path(root, ".ckb/knowledge")
    try:
        paths.update(path.relative_to(root).as_posix() for path in knowledge.iterdir()
                     if path.suffix.lower() == ".md")
    except FileNotFoundError:
        pass
    fixtures = _local_path(root, ".ckb/rule-cases")
    try:
        paths.update(path.relative_to(root).as_posix() for path in fixtures.iterdir() if path.suffix == ".json")
    except FileNotFoundError:
        pass
    return {rel for rel in paths if not (rel == ".ckb/contracts" or rel.startswith(".ckb/contracts/")
                                         or rel == ".ckb/context-receipts" or rel.startswith(".ckb/context-receipts/")
                                         or rel == ".ckb/harness" or rel.startswith(".ckb/harness/")
                                         or rel.startswith(".ckb/index.sqlite3"))}


def _file_state(root: Path, rel: str) -> dict | None:
    if normalize_scope(rel) != rel:
        raise ValueError(f"Noncanonical project path in snapshot: {rel!r}")
    path = root / rel
    # Do not dereference links or walk through redirected parent directories.
    path = _local_path(root, rel)
    try:
        before = path.stat()
    except FileNotFoundError:
        return None  # a tracked file already deleted from the working tree
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"Contract snapshot supports regular files only: {rel}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_mode) != (after.st_size, after.st_mtime_ns, after.st_mode):
        raise ValueError(f"File changed while taking contract snapshot: {rel}")
    return {"sha256": digest.hexdigest(), "size": after.st_size,
            "executable": bool(after.st_mode & stat.S_IXUSR)}


def _snapshot(root: Path, *, prior_paths=()) -> dict[str, dict]:
    # Keep observing previously recorded files if an ignore rule changes.
    paths = _observed_paths(root) | set(prior_paths)
    if len(paths) > _MAX_FILES:
        raise ValueError(f"Contract snapshot exceeds {_MAX_FILES} files")
    result = {}
    for rel in sorted(paths):
        state = _file_state(root, rel)
        if state is not None:
            result[rel] = state
    return result


def _changes(before: dict, after: dict, scopes: list[str]) -> list[dict]:
    changes = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        kind = "added" if old is None else "deleted" if new is None else "modified"
        changes.append({"path": path, "kind": kind, "in_scope": _in_scope(path, scopes),
                        "before": old, "after": new})
    return changes


def _card_evidence(cards: list[tuple[str, dict]], manifest: dict) -> list[dict]:
    return [{"path": rel, "kind": meta["kind"], "title": meta["title"], "summary": meta["summary"],
             "scope": meta["scope"], "anchors": [list(anchor) for anchor in meta["anchors"]],
             "tests": [list(test) for test in meta["tests"]], "depends_on": meta["depends_on"],
             "cases": meta.get("cases", ""),
             "executable": bool(meta.get("pattern")), "sha256": manifest.get(rel, {}).get("sha256", "")}
            for rel, meta in cards if meta["status"] == "active"]


def _relevant(card: dict, paths: list[str]) -> bool:
    return (any(card_applies(path, card["scope"]) for path in paths) or
            any(anchor[0] in paths for anchor in card["anchors"]))


def _impacts(root: Path, paths: list[str]) -> dict:
    targets = sorted({path for path in paths if structural_language(path)})
    results = []
    candidates = {path for path in targets if is_test_path(path)}
    for path in targets[:_MAX_IMPACT_TARGETS]:
        try:
            report = analyze_impact(root, path, max_depth=2, limit=12)
            # Dataclass tuples become JSON arrays in persisted receipts; keep
            # the in-memory API identical to the reloaded contract.
            results.append(json.loads(json.dumps(asdict(report), ensure_ascii=False)))
            candidates.update(item.path for item in report.results if is_test_path(item.path))
        except (ValueError, OSError) as exc:
            results.append({"target_path": path, "unavailable": str(exc)})
    return {"targets": len(targets), "target_limit": _MAX_IMPACT_TARGETS,
            "truncated": len(targets) > _MAX_IMPACT_TARGETS, "reports": results,
            "test_candidates": sorted(candidates), "advisory": True}


def _lint_evidence(root: Path, cards: list[dict]) -> dict:
    if not any(card["kind"] == "rule" and card["executable"] for card in cards):
        return {"status": "not_applicable", "reason": "No active executable rule cards"}
    if not lint_available():
        return {"status": "incomplete", "reason": 'Install lint support with python -m pip install -e ".[lint]"'}
    try:
        report = lint_rules(root, limit=100)
    except (ValueError, OSError) as exc:
        return {"status": "incomplete", "reason": str(exc)}
    status = "failed" if report["total_findings"] else "passed" if report["complete"] else "incomplete"
    return {"status": status, "report": report}


def _structure_evidence(root: Path, paths: list[str]) -> dict:
    targets = sorted(path for path in paths if structural_language(path))
    if not targets:
        return {"status": "not_applicable", "reason": "No changed existing source with a supported grammar"}
    with IndexStore(root) as store, store.snapshot():
        modules = {module.path: module for module in [*store.python_modules(), *store.foreign_modules()]}
    issues = []
    for path in targets:
        module = modules.get(path)
        if module is None:
            issues.append({"path": path, "reason": "Source is not present in the structure index"})
        elif not getattr(module, "parser_available", True) or module.parse_error:
            issues.append({"path": path, "reason": module.parse_error or "Parser unavailable"})
    return {"status": "incomplete" if issues else "passed", "targets": len(targets), "issues": issues}


def _contract_path(root: Path, contract_id: str) -> Path:
    if not isinstance(contract_id, str) or not _ID.fullmatch(contract_id):
        raise ValueError("Provide a valid contract ID (32 lowercase hexadecimal characters)")
    return _local_path(root, f".ckb/contracts/{contract_id}.json")


def _public(contract: dict) -> dict:
    return {**{key: value for key, value in contract.items() if key not in {"baseline_files", "baseline_rules"}},
            "receipt_path": f".ckb/contracts/{contract['id']}.json"}


def begin_contract(root: Path, task: str, *, scopes: list[str], budget: int = 6000,
                   test_profile: str = "none") -> dict:
    """Capture an immutable baseline and a bounded, cited planning receipt."""
    root = root.resolve()
    if not isinstance(task, str) or not task.strip() or len(task) > 4000:
        raise ValueError("Provide a task of 1–4000 characters")
    scopes = _scopes(scopes)
    if type(budget) is not int or not 500 <= budget <= 16000:
        raise ValueError("Contract context budget must be 500–16000 characters")
    if test_profile not in TEST_PROFILES:
        raise ValueError(f"Unknown test profile: {test_profile!r}")
    config_for(root)
    before = _snapshot(root)
    issues = validate(root)
    if issues:
        raise ValueError("Cannot establish a contract with invalid knowledge/configuration: " + issues[0])
    for scope in scopes:
        if not any(ch in scope for ch in "*?[]") and (root / scope).is_file() and scope not in before:
            raise ValueError(f"Scope is outside the observed Git worktree: {scope}")
    refresh = index(root)
    cards, card_errors = load_cards(root)
    if card_errors:
        raise ValueError("Cannot establish a contract with invalid knowledge: " + card_errors[0][0])
    evidence = _card_evidence(cards, before)
    scoped = [path for path in before if _in_scope(path, scopes)]
    requested = [scope for scope in scopes if not any(ch in scope for ch in "*?[]")]
    relevance_paths = sorted(set(scoped + requested))
    requirements = knowledge_requirements(root, relevance_paths)
    related = set(requirements["applicable_cards"])
    applicable = [card for card in evidence if card["path"] in related or _relevant(card, relevance_paths)]
    primary = requested[0] if requested else ""
    details = context_details(root, task, scope=primary, budget=budget)
    pack = details["text"]
    health = knowledge_health(root)
    stale = [item for item in health["stale"] if any(card["path"] == item["card"] for card in applicable)]
    impact = _impacts(root, scoped)
    contract = {"version": _VERSION, "id": uuid.uuid4().hex, "created_at": _now(),
                "task": task.strip(), "scopes": scopes, "test_profile": test_profile, "budget": budget,
                "baseline_digest": _digest(before), "baseline_count": len(before), "baseline_files": before,
                "baseline_rules": [card for card in evidence if card["kind"] == "rule"],
                "applicable_knowledge": applicable, "baseline_stale": stale, "knowledge_evidence": requirements,
                "context_scope": primary, "context": pack, "context_digest": _digest(pack),
                "context_evidence": {"sections": details["sections"], "index_revision": details["index_revision"],
                                     "strategy": details["strategy"], "compiler": details.get("compiler"),
                                     "symbol_requests": details.get("symbol_requests", []),
                                     "symbol_suggestions": details.get("symbol_suggestions", []),
                                     "symbol_evidence": details.get("symbol_evidence", [])},
                "impact": impact, "index_warnings": refresh["warnings"],
                "coverage": "Git tracked/unignored working files plus CKB metadata; no runtime-call guarantee"}
    if _snapshot(root, prior_paths=before) != before:
        raise ValueError("Working tree changed while planning the contract; retry with a stable tree")
    contract["checksum"] = _digest(contract)
    path = _contract_path(root, contract["id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with _contract_path(root, contract["id"]).open("x", encoding="utf-8") as stream:
        json.dump(contract, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return _public(contract)


def _load_contract(root: Path, contract_id: str) -> dict:
    path = _contract_path(root, contract_id)
    try:
        contract = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read change contract {contract_id}") from exc
    if not isinstance(contract, dict):
        raise ValueError("Invalid change contract format")
    checksum = contract.pop("checksum", None)
    if (contract.get("version") != _VERSION or contract.get("id") != contract_id
            or checksum != _digest(contract)):
        raise ValueError("Invalid or modified change contract receipt")
    baseline = contract.get("baseline_files")
    if (not isinstance(baseline, dict) or len(baseline) > _MAX_FILES
            or contract.get("baseline_count") != len(baseline) or contract.get("baseline_digest") != _digest(baseline)):
        raise ValueError("Invalid change contract baseline")
    _scopes(contract.get("scopes"))
    if contract.get("test_profile") not in TEST_PROFILES:
        raise ValueError("Invalid change contract test profile")
    if (not isinstance(contract.get("baseline_rules"), list)
            or not isinstance(contract.get("impact"), dict)
            or not isinstance(contract["impact"].get("test_candidates"), list)
            or not isinstance(contract.get("coverage"), str)):
        raise ValueError("Invalid change contract evidence")
    contract["checksum"] = checksum
    return contract


def show_contract(root: Path, contract_id: str) -> dict:
    return _public(_load_contract(root.resolve(), contract_id))


def _run_unittest(root: Path) -> dict:
    """Run only the explicit fixed test profile, never commands from cards."""
    if not _local_path(root, "tests").is_dir():
        return {"status": "incomplete", "reason": "No local tests directory"}
    command = [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"]
    with tempfile.TemporaryFile() as log:
        try:
            proc = subprocess.run(command, cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, timeout=120,
                                  env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"status": "incomplete", "reason": f"Test runner did not complete: {type(exc).__name__}"}
        log.seek(0, os.SEEK_END)
        size = log.tell()
        log.seek(max(0, size - 8192))
        tail = log.read()
        counts = re.findall(rb"(?m)^Ran (\d+) tests? in ", tail)
        count = int(counts[-1]) if counts else 0
        skipped_counts = re.findall(rb"(?m)^OK \([^\n]*\bskipped=(\d+)", tail)
        skipped = int(skipped_counts[-1]) if skipped_counts else 0
        log.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: log.read(1024 * 1024), b""):
            digest.update(block)
    # Python versions differ in the exit status for an empty test suite.
    if not count and proc.returncode in (0, 5):
        status = "incomplete"
    else:
        status = "failed" if proc.returncode else "passed" if count > skipped else "incomplete"
    return {"status": status, "profile": "python-unittest", "exit_code": proc.returncode,
            "tests_run": count, "tests_skipped": skipped, "output_sha256": digest.hexdigest(), "output_bytes": size}


def _test_evidence(root: Path, profile: str, run_tests: bool) -> dict:
    if profile == "none":
        return {"status": "not_required", "reason": "No test profile selected; tests are not verified"}
    if not run_tests:
        return {"status": "incomplete", "reason": "Required tests not run; explicitly enable --run-tests"}
    try:
        return _run_unittest(root)
    except (ValueError, OSError) as exc:
        return {"status": "incomplete", "reason": str(exc)}


def _save_verification(root: Path, report: dict) -> dict:
    verification_id = uuid.uuid4().hex
    receipt = f".ckb/contracts/{report['id']}.verify-{verification_id}.json"
    report.update({"verification_id": verification_id, "receipt_path": receipt})
    report["checksum"] = _digest(report)
    with _local_path(root, receipt).open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return report


def verify_contract(root: Path, contract_id: str, *, run_tests: bool = False) -> dict:
    """Check actual changes, governance, freshness and optional test evidence."""
    root = root.resolve()
    contract = _load_contract(root, contract_id)
    if type(run_tests) is not bool or (run_tests and contract["test_profile"] == "none"):
        raise ValueError("Tests may be run only for an explicitly selected test profile")
    before = contract["baseline_files"]
    checks: dict[str, dict] = {}
    try:
        current = _snapshot(root, prior_paths=before)
    except (ValueError, OSError) as exc:
        return _save_verification(root, {"id": contract_id, "status": "incomplete", "complete": False,
                                        "passed": False, "verified_at": _now(),
                                        "checks": {"snapshot": {"status": "incomplete", "reason": str(exc)}}})
    changes = _changes(before, current, contract["scopes"])
    changed_paths = [change["path"] for change in changes]
    unexpected = [change["path"] for change in changes if not change["in_scope"]]
    checks["scope"] = {"status": "failed" if unexpected else "passed" if changes else "incomplete",
                       "changed_count": len(changes), "unexpected_count": len(unexpected),
                       "unexpected_paths": unexpected[:_MAX_REPORTED_CHANGES]}

    validation = validate(root)
    checks["metadata"] = {"status": "failed" if validation else "passed", "errors": validation}
    cards, card_errors = load_cards(root)
    evidence = _card_evidence(cards, current)
    old_rules = {card["path"]: card["sha256"] for card in contract["baseline_rules"]}
    new_rules = {card["path"]: card["sha256"] for card in evidence if card["kind"] == "rule"}
    drift = sorted(path for path in old_rules.keys() | new_rules.keys() if old_rules.get(path) != new_rules.get(path))
    drift.extend(path for path in (".ckb/config.json", ".gitignore") if path in changed_paths)
    suite_paths = {card.get("cases", "") for card in contract["baseline_rules"] + evidence
                   if card["kind"] == "rule" and card.get("cases")}
    drift.extend(path for path in changed_paths if path in suite_paths)
    checks["governance"] = {"status": "review_required" if drift else "passed", "changed_policy_paths": sorted(set(drift))}
    if card_errors:
        checks["rules"] = {"status": "incomplete", "reason": "Knowledge cards could not be loaded"}
    else:
        checks["rules"] = _lint_evidence(root, evidence)

    impact = {"advisory": True, "reports": [], "test_candidates": []}
    try:
        refresh = index(root)
        health = knowledge_health(root)
        requirements = knowledge_requirements(root, changed_paths)
        related = set(requirements["applicable_cards"])
        relevant = [card for card in evidence if card["path"] in related or _relevant(card, changed_paths)]
        relevant_paths = {card["path"] for card in relevant}
        stale = [item for item in health["stale"] if item["card"] in relevant_paths]
        checks["knowledge"] = {"status": "review_required" if stale else "passed",
                               "stale": stale, "relevant_cards": sorted(relevant_paths),
                               "affected_cards": requirements["affected_cards"],
                               "declared_tests": requirements["declared_tests"],
                               "index_warnings": refresh["warnings"]}
        changed_existing = [path for path in changed_paths if path in current]
        checks["structure"] = _structure_evidence(root, changed_existing)
        impact = _impacts(root, changed_existing)
        impact["deleted_targets"] = [path for path in changed_paths if path not in current and structural_language(path)]
        impact["test_candidates"] = sorted(set(impact["test_candidates"] + contract["impact"]["test_candidates"]))
    except (ValueError, OSError, sqlite3.Error) as exc:
        checks["knowledge"] = {"status": "incomplete", "reason": str(exc)}
        checks.setdefault("structure", {"status": "incomplete", "reason": "Structure index unavailable"})
    checks["tests"] = _test_evidence(root, contract["test_profile"], run_tests)
    try:
        stable = _snapshot(root, prior_paths=before.keys() | current.keys()) == current
        checks["snapshot"] = {"status": "passed" if stable else "incomplete",
                              "reason": "Stable working tree" if stable else "Working tree changed during verification"}
    except (ValueError, OSError) as exc:
        checks["snapshot"] = {"status": "incomplete", "reason": str(exc)}
    statuses = {item["status"] for item in checks.values()}
    status = next((state for state in ("failed", "incomplete", "review_required") if state in statuses), "passed")
    # A lint report can contain both findings and incomplete execution.
    lint_complete = checks.get("rules", {}).get("report", {}).get("complete", True)
    return _save_verification(root, {"id": contract_id, "status": status, "passed": status == "passed",
            "complete": "incomplete" not in statuses and lint_complete,
            "verified_at": _now(), "baseline_digest": contract["baseline_digest"], "current_digest": _digest(current),
            "changes": changes[:_MAX_REPORTED_CHANGES], "changed_count": len(changes),
            "changes_truncated": len(changes) > _MAX_REPORTED_CHANGES,
            "checks": checks, "impact": impact, "coverage": contract["coverage"]})
