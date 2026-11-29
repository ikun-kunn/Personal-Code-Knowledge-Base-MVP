"""Human-approved incident-to-rule workflow; fixtures are never executed."""

from __future__ import annotations

import hashlib
import os
import re
import stat
import tempfile
from collections import deque
from pathlib import Path

from .doctor import knowledge_health
from .indexer import index
from .lint import lint_rules
from .model import is_card_path, normalize_scope
from .project import _local_path, config_for, load_cards, parse_card
from .rulecases import load_cases, verify_rule_cases
from .storage import IndexStore


def _card_path(value: str) -> str:
    path = normalize_scope(value)
    if not is_card_path(path) or any(ch in path for ch in "*?[]"):
        raise ValueError("Provide a concrete .ckb/knowledge/*.md card path")
    return path


def _line(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 1000 or value.splitlines() != [value]:
        raise ValueError(f"{name} must be a nonempty single line of at most 1000 characters")
    return value.strip()


def propose_rule(root: Path, incident: str, *, title: str, summary: str, language: str, pattern: str,
                 cases: str, scope: str = "", severity: str = "error", rationale: str = "") -> dict:
    """Write a new draft based on an explicitly identified active incident."""
    root = root.resolve()
    config_for(root)
    incident = _card_path(incident)
    cards, errors = load_cards(root)
    if errors:
        raise ValueError("Invalid knowledge: " + errors[0][1])
    origin = dict(cards).get(incident)
    if origin is None or origin["kind"] != "incident" or origin["status"] != "active":
        raise ValueError("Rule proposals require an active incident card")
    title = _line(title, "title")
    summary, language, pattern = (_line(summary, "summary"), _line(language, "language"), _line(pattern, "pattern"))
    cases, severity = _line(cases, "cases"), _line(severity, "severity")
    scope = _line(scope or origin["scope"], "scope")
    if not isinstance(rationale, str) or len(rationale) > 16000:
        raise ValueError("rationale must be text of at most 16000 characters")
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]
    if not slug:
        slug = "rule-" + hashlib.sha256(title.encode("utf-8")).hexdigest()[:12]
    rel = f".ckb/knowledge/{slug}.md"
    text = (f"---\nkind: rule\nstatus: draft\ntitle: {title}\nsummary: {summary}\nscope: {scope}\n"
            f"depends_on: {incident}\nlanguage: {language}\nseverity: {severity}\npattern: {pattern}\n"
            f"cases: {cases}\n---\n\nDerived from `{incident}`.\n\n{rationale.strip()}\n")
    meta = parse_card(text, rel)
    load_cases(root, meta["cases"], meta["language"])
    path = _local_path(root, rel)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(text)
    return {"card_path": rel, "status": "draft", "incident": incident, "suite_path": meta["cases"],
            "promotion": "requires explicit review and approval"}


def _hash_file(root: Path, rel: str) -> str:
    path = _local_path(root, rel)
    if not path.is_file():
        raise ValueError(f"Evidence file is missing: {rel}")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def rule_readiness(root: Path, card: str) -> dict:
    """Verify provenance, freshness, case counts and a draft's actual scan."""
    root = root.resolve()
    card = _card_path(card)
    index(root)
    cards, errors = load_cards(root)
    by_path = dict(cards)
    meta = by_path.get(card)
    if meta is None or meta["kind"] != "rule":
        raise ValueError("Provide a valid rule card")
    issues = [{"stage": "card", "path": path, "message": message} for path, message in errors]

    def issue(stage: str, path: str, message: str) -> None:
        issues.append({"stage": stage, "path": path, "message": message})

    if meta["status"] != "draft" or not meta.get("pattern") or not meta.get("cases"):
        issue("rule", card, "Promotion requires a draft executable rule with a case suite")
    prerequisites = set()
    queue = deque(meta["depends_on"])
    while queue:
        path = queue.popleft()
        if path in prerequisites:
            continue
        prerequisites.add(path)
        dependency = by_path.get(path)
        if dependency is None or dependency["status"] != "active":
            issue("dependency", path, "Prerequisite must be an active valid card")
            continue
        queue.extend(dependency["depends_on"])
    # A readiness proof must not rely on circular prerequisites.
    included = prerequisites | {card}
    outgoing = {path: {target for target in by_path[path]["depends_on"] if target in included}
                for path in included if path in by_path}
    reverse = {path: set() for path in included}
    for path, targets in outgoing.items():
        for target in targets:
            reverse[target].add(path)
    ready_nodes = deque(path for path, targets in outgoing.items() if not targets)
    visited = set()
    while ready_nodes:
        path = ready_nodes.popleft()
        if path in visited:
            continue
        visited.add(path)
        for dependent in reverse[path]:
            outgoing[dependent].discard(path)
            if not outgoing[dependent]:
                ready_nodes.append(dependent)
    if set(outgoing) - visited:
        issue("dependency", card, "Circular or unresolved prerequisites cannot certify a promotion")
    incidents = [path for path in meta["depends_on"] if path in by_path and by_path[path]["kind"] == "incident"
                 and by_path[path]["status"] == "active"]
    if not incidents:
        issue("provenance", card, "Declare a direct active incident dependency")
    regression = []
    for path in incidents:
        parent = by_path[path]
        if not parent["anchors"] or not parent["tests"]:
            issue("provenance", path, "Incident requires source anchors and declared regression tests")
        regression.extend({"card": path, "path": file, "symbol": symbol, "verification": "declared_not_executed"}
                          for file, symbol in parent["tests"])
    health = knowledge_health(root)
    stale = [row for row in health["stale"] if row["card"] in included]
    for row in stale:
        issue("freshness", row["card"], "Review stale evidence before promotion")
    evidence = set(included)
    for path in included:
        if path not in by_path:
            continue
        dependency = by_path[path]
        evidence.update(file for file, _ in dependency["anchors"] + dependency["tests"])
        if dependency.get("cases"):
            evidence.add(dependency["cases"])
    hashes = {}
    with IndexStore(root) as store, store.snapshot():
        for path in sorted(evidence):
            indexed = store.file_digest(path)
            if indexed is None:
                issue("evidence", path, "Evidence is not indexed")
                continue
            try:
                if _hash_file(root, path) != indexed:
                    issue("evidence", path, "Evidence changed after index refresh")
                else:
                    hashes[path] = indexed
            except (ValueError, OSError) as exc:
                issue("evidence", path, str(exc))
    case_report = verify_rule_cases(root, card, meta) if meta.get("pattern") else {"status": "not_configured", "passed": False}
    if not case_report["passed"]:
        issue("cases", card, "Rule self-test did not pass")
    elif hashes.get(meta["cases"]) != case_report["suite_sha256"]:
        issue("cases", meta["cases"], "Case suite changed during verification")
    preview = {"status": "not_run"}
    if not issues:
        try:
            preview = lint_rules(root, _card=card, limit=50)
            if not preview["passed"]:
                issue("preview", card, "Draft rule has findings or incomplete execution in the current project")
        except (ValueError, OSError) as exc:
            issue("preview", card, str(exc))
    for path, digest in hashes.items():
        try:
            if _hash_file(root, path) != digest:
                issue("evidence", path, "Evidence changed during verification")
        except (ValueError, OSError) as exc:
            issue("evidence", path, str(exc))
    return {"card_path": card, "status": meta["status"], "ready": not issues, "issues": issues,
            "incidents": incidents, "prerequisites": sorted(prerequisites), "stale": stale,
            "declared_regression_tests": regression, "case_report": case_report, "preview": preview,
            "evidence_sha256": hashes, "approval_required": True}


def promote_rule(root: Path, card: str, *, approve: bool = False) -> dict:
    """Explicit human CLI operation; never called by MCP or automatic indexing."""
    if approve is not True:
        raise ValueError("Explicit human approval is required to promote a rule")
    root = root.resolve()
    result = rule_readiness(root, card)
    if not result["ready"]:
        return {**result, "promoted": False}
    card = result["card_path"]
    path = _local_path(root, card)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != result["evidence_sha256"].get(card):
        raise ValueError("Rule changed after verification; review it again")
    lines = raw.decode("utf-8").splitlines(keepends=True)
    for pos in range(1, len(lines)):
        line = lines[pos]
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key.strip() == "status" and value.strip() == "draft":
            ending = line[len(line.rstrip("\r\n")):]
            lines[pos] = f"{key}: active{ending}"
            break
    updated = "".join(lines)
    if parse_card(updated, card)["status"] != "active":
        raise ValueError("Cannot locate draft status for promotion")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".rule-promote-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(updated.encode("utf-8"))
        os.chmod(temporary, stat.S_IMODE(path.stat().st_mode))
        for rel, digest in result["evidence_sha256"].items():
            if _hash_file(root, rel) != digest:
                raise ValueError("Evidence changed before promotion; review it again")
        os.replace(temporary, _local_path(root, card))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return {**result, "status": "active", "promoted": True, "refresh_required": True}
