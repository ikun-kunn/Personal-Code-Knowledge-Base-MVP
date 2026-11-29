"""Deterministic, non-executing positive/negative examples for rule cards."""

from __future__ import annotations

import ast
import hashlib
import json
from importlib import metadata
from pathlib import Path

from .language_structure import _grammar, _parse_error
from .model import LINT_LANGUAGES, MAX_RULE_CASE_BYTES, is_card_path, is_rule_cases_path, normalize_scope
from .project import _local_path, config_for, load_cards


_MAX_CASES = 64
_MAX_SOURCE_CHARS = 16000


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_cases(root: Path, path: str, language: str) -> dict:
    """Validate a bounded, local suite; never run or import fixture source."""
    path = normalize_scope(path)
    if not is_rule_cases_path(path) or any(ch in path for ch in "*?[]"):
        raise ValueError("Provide .ckb/rule-cases/<name>.json")
    if language not in LINT_LANGUAGES:
        raise ValueError("Rule cases require a supported rule language")
    local = _local_path(root.resolve(), path)
    if not local.is_file():
        raise ValueError(f"{path}: case suite is missing")
    if local.stat().st_size > MAX_RULE_CASE_BYTES:
        raise ValueError(f"{path}: case suite exceeds size limit")
    raw = local.read_bytes()
    if len(raw) > MAX_RULE_CASE_BYTES:
        raise ValueError(f"{path}: case suite exceeds size limit")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ValueError(f"{path}: invalid case JSON ({exc})") from exc
    if (not isinstance(data, dict) or set(data) != {"version", "cases"}
            or type(data["version"]) is not int or data["version"] != 1
            or not isinstance(data["cases"], list) or not 2 <= len(data["cases"]) <= _MAX_CASES):
        raise ValueError(f"{path}: require version 1 and 2–{_MAX_CASES} cases")
    variants = {language, "tsx"} if language == "typescript" else {language}
    names = set()
    cases = []
    for item in data["cases"]:
        if (not isinstance(item, dict) or not {"name", "source", "expect"} <= item.keys()
                or not item.keys() <= {"name", "source", "expect", "variant"}):
            raise ValueError(f"{path}: case fields are name, source, expect and optional variant")
        name, source, expected = item["name"], item["source"], item["expect"]
        variant = item.get("variant", language)
        if (not isinstance(name, str) or not name.strip() or len(name) > 100 or name in names
                or not isinstance(source, str) or not source.strip() or len(source) > _MAX_SOURCE_CHARS
                or type(expected) is not int or not 0 <= expected <= 1000
                or not isinstance(variant, str) or variant not in variants):
            raise ValueError(f"{path}: invalid case name, source, match count or grammar variant")
        try:
            source.encode("utf-8")
        except UnicodeError as exc:
            raise ValueError(f"{path}: case source is not UTF-8 encodable") from exc
        names.add(name)
        cases.append({"name": name, "source": source, "expect": expected, "variant": variant})
    if not any(case["expect"] == 0 for case in cases) or not any(case["expect"] > 0 for case in cases):
        raise ValueError(f"{path}: require at least one compliant case and one violating case")
    return {"path": path, "sha256": hashlib.sha256(raw).hexdigest(), "cases": cases}


def _check_source(source: str, variant: str) -> None:
    # A malformed negative sample must not pass merely because the matcher
    # found nothing. Validate the complete fixture grammar, without execution.
    if variant == "python":
        try:
            ast.parse(source)
        except (SyntaxError, ValueError, RecursionError) as exc:
            raise ValueError(f"fixture syntax error: {exc}") from exc
        return
    parser, grammar, error = _grammar(variant)
    if error:
        raise ValueError(f"Fixture grammar unavailable: {error}")
    tree = parser(grammar).parse(source.encode("utf-8"))
    if tree.root_node.has_error:
        raise ValueError("fixture syntax error: " + _parse_error(tree.root_node))


def verify_rule_cases(root: Path, card: str, meta: dict, *, matcher=None) -> dict:
    """Return exact expected/observed match counts for one declared suite."""
    result = {"card_path": card, "card_status": meta["status"], "rule_line": meta.get("pattern_line", 0),
              "pattern": meta.get("pattern", ""), "language": meta.get("language", ""),
              "pattern_sha256": hashlib.sha256((meta.get("language", "") + "\0" + meta.get("pattern", "")).encode("utf-8")).hexdigest(),
              "suite_path": meta.get("cases", ""), "suite_sha256": "", "cases": [],
              "variants": [], "complete": False, "passed": False, "status": "incomplete"}
    if not meta.get("cases"):
        return {**result, "status": "not_configured", "reason": "No cases field"}
    try:
        suite = load_cases(root, meta["cases"], meta["language"])
        result["suite_sha256"] = suite["sha256"]
        if matcher is None:
            from .lint import _require_sg_root
            matcher = _require_sg_root()
    except (ValueError, OSError) as exc:
        return {**result, "reason": str(exc)}
    result["variants"] = sorted({case["variant"] for case in suite["cases"]})
    try:
        result["engine_version"] = metadata.version("ast-grep-py")
    except metadata.PackageNotFoundError:
        result["engine_version"] = "unknown"
    for case in suite["cases"]:
        observed = {"name": case["name"], "variant": case["variant"], "expected": case["expect"], "actual": None}
        try:
            _check_source(case["source"], case["variant"])
            matches = matcher(case["source"], case["variant"]).root().find_all(pattern=meta["pattern"])
            observed["actual"] = len(matches)
            observed["match_lines"] = [match.range().start.line + 1 for match in matches[:10]]
            observed["status"] = "passed" if len(matches) == case["expect"] else "failed"
        except Exception as exc:
            observed.update({"status": "incomplete", "reason": str(exc)})
        result["cases"].append(observed)
    statuses = {case["status"] for case in result["cases"]}
    result["complete"] = "incomplete" not in statuses
    result["passed"] = statuses == {"passed"}
    result["status"] = "passed" if result["passed"] else "failed" if "failed" in statuses else "incomplete"
    return result


def test_rule_cases(root: Path, *, card: str = "", include_inactive: bool = False, require_cases: bool = False) -> dict:
    """Run configured suites; an explicitly named draft may be tested inertly."""
    root = root.resolve()
    config_for(root)
    if not isinstance(card, str) or type(include_inactive) is not bool or type(require_cases) is not bool:
        raise ValueError("Provide a card path and boolean rule test options")
    if card:
        card = normalize_scope(card)
        if not is_card_path(card):
            raise ValueError("Provide a concrete knowledge card path")
    cards, errors = load_cards(root)
    selected = [(path, meta) for path, meta in cards if meta["kind"] == "rule" and meta.get("pattern")
                and (path == card if card else (meta["status"] == "active" or include_inactive))]
    if card and not selected:
        raise ValueError("No valid executable rule card at the requested path")
    reports = [verify_rule_cases(root, path, meta) for path, meta in selected]
    statuses = {report["status"] for report in reports}
    configured = [report for report in reports if report["status"] != "not_configured"]
    skipped = len(reports) - len(configured)
    incomplete = bool(errors) or "incomplete" in statuses or bool(skipped and (require_cases or card))
    status = ("failed" if "failed" in statuses else "incomplete" if incomplete else
              "passed" if configured else "not_applicable")
    return {"status": status, "passed": status == "passed", "complete": not incomplete,
            "rules_selected": len(selected), "rules_configured": len(configured), "skipped_unconfigured": skipped,
            "cases_run": sum(case["actual"] is not None for report in reports for case in report["cases"]),
            "rules": reports, "errors": [{"path": path, "message": message} for path, message in errors]}
