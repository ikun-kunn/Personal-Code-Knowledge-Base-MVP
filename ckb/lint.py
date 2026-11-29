"""Optional executable rule cards via ast-grep (knowledge -> constraint).

Inner layer: no CLI/MCP imports and no print. ast-grep-py is an optional extra;
when it is absent callers receive actionable install guidance instead of a
crash. Only active rule cards carrying a ``pattern`` are executed; draft and
deprecated cards stay inert, preserving the project's governance philosophy.
"""

from __future__ import annotations

import ast
import importlib.util
from dataclasses import asdict, dataclass
from os.path import normcase
from pathlib import Path

from .model import LINT_LANGUAGES, card_applies, normalize_scope
from .project import config_for, load_cards
from .sources import SourceIssue, source_files
from .structure import decode_python_text


LINT_EXTENSIONS = {
    "python": (".py",),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx", ".mts", ".cts"),
    "java": (".java",),
}
_EXT_LANGUAGE = {ext: language for language, exts in LINT_EXTENSIONS.items() for ext in exts}
_PARSER_VARIANTS = {language: (language,) for language in LINT_LANGUAGES}
_PARSER_VARIANTS["typescript"] = ("typescript", "tsx")


@dataclass
class Finding:
    rule_path: str
    rule_line: int
    rule_title: str
    severity: str
    language: str
    pattern: str
    path: str
    start_line: int
    end_line: int
    text: str


def lint_available() -> bool:
    return importlib.util.find_spec("ast_grep_py") is not None


def _require_sg_root():
    if not lint_available():
        raise ValueError('Install lint support with python -m pip install -e ".[lint]"')
    try:
        from ast_grep_py import SgRoot
    except (ImportError, OSError, RuntimeError) as exc:
        raise ValueError('Repair lint support with python -m pip install -e ".[lint]"') from exc
    return SgRoot


def _pattern_errors(SgRoot, pattern: str, language: str) -> dict[str, str]:
    errors = {}
    for variant in _PARSER_VARIANTS[language]:
        try:
            SgRoot("", variant).root().find_all(pattern=pattern)
        except Exception as exc:  # matcher errors are raised by the optional native binding
            errors[variant] = f"invalid {variant} pattern: {exc}"
    return errors


def validate_pattern(pattern: str, language: str) -> str | None:
    """Check matcher compilation in at least one supported grammar variant."""
    if language not in LINT_LANGUAGES or not lint_available():
        return None
    try:
        errors = _pattern_errors(_require_sg_root(), pattern, language)
    except ValueError as exc:
        return str(exc)
    return "; ".join(errors.values()) if len(errors) == len(_PARSER_VARIANTS[language]) else None


def _display_path(root: Path, path: Path) -> str:
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.name
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return rel.encode("unicode_escape").decode("ascii")
    return rel


def _require_complete_tree(node) -> None:
    """Reject recovered error nodes and missing tokens in ast-grep's tree.

    The binding does not expose Tree-sitter's has_error/is_missing flags.
    Missing tokens have zero-width ranges; an empty root is valid, but a
    zero-width non-root node cannot establish complete structural evidence.
    Walk the existing tree without requiring another optional grammar.
    """
    stack = [(node, True)]
    while stack:
        current, is_root = stack.pop()
        if current.kind() == "ERROR":
            raise ValueError(f"syntax error at line {current.range().start.line + 1}")
        if not is_root:
            region = current.range()
            if (region.start.line, region.start.column) == (region.end.line, region.end.column):
                raise ValueError(f"incomplete syntax tree at line {region.start.line + 1}")
        stack.extend((child, False) for child in current.children())


def lint_rules(root: Path, *, scope: str = "", limit: int = 200, _card: str = "") -> dict:
    """Run active executable rule cards over matching sources (dual evidence)."""
    if limit < 1:
        raise ValueError("limit must be a positive integer")
    root = root.resolve()
    config = config_for(root)
    scope = normalize_scope(scope)
    SgRoot = _require_sg_root()
    cards, card_errors = load_cards(root)
    active = [(rel, meta) for rel, meta in cards
              if meta["kind"] == "rule" and meta.get("pattern")
              and (rel == _card if _card else meta["status"] == "active")]
    if _card and not active:
        raise ValueError("No valid executable rule at the preview path")
    errors: list[dict] = []
    skipped: set[str] = set()
    scanned: set[str] = set()
    findings: list[Finding] = []
    total_findings = 0

    def report_error(stage: str, path: str, message: str, rule_path: str = "") -> None:
        errors.append({"stage": stage, "path": path, "rule_path": rule_path, "message": message})

    for rel, message in card_errors:
        report_error("card", rel, message, rel)

    rules = []
    case_reports = []
    for rel, meta in active:
        if meta.get("cases"):
            from .rulecases import verify_rule_cases
            case_report = verify_rule_cases(root, rel, meta, matcher=SgRoot)
            case_reports.append(case_report)
            if not case_report["passed"]:
                report_error("rule_cases", rel, f"Rule self-test is {case_report['status']}; run ckb rule test --card {rel}", rel)
                continue
        problems = _pattern_errors(SgRoot, meta["pattern"], meta["language"])
        if len(problems) == len(_PARSER_VARIANTS[meta["language"]]):
            report_error("pattern", rel, "; ".join(problems.values()), rel)
            continue
        rules.append((rel, meta, problems))

    def applicable(path: Path) -> list[tuple[str, dict, dict]]:
        frel = path.relative_to(root).as_posix()
        language = _EXT_LANGUAGE.get(path.suffix.lower())
        if not language or (scope and not card_applies(frel, scope)):
            return []
        return [(rel, meta, problems) for rel, meta, problems in rules
                if meta["language"] == language and card_applies(frel, meta["scope"])]

    discovery_issues: list[SourceIssue] = []
    files = source_files(root, config, issues=discovery_issues) if rules else []
    for issue in discovery_issues:
        # A directory I/O error prevents knowing which rules would apply.
        if issue.directory or applicable(issue.path):
            frel = _display_path(root, issue.path)
            report_error("discovery", frel, issue.message)
            if not issue.directory:
                skipped.add(frel)

    for path in files:
        matching_rules = applicable(path)
        if not matching_rules:
            continue
        frel = path.relative_to(root).as_posix()
        language = _EXT_LANGUAGE[path.suffix.lower()]
        variant = "tsx" if path.suffix.lower() == ".tsx" else language
        try:
            if normcase(str(path.resolve(strict=True))) != normcase(str(path)):
                raise ValueError("source path must remain within the project")
            raw = path.read_bytes()
            if len(raw) > config["max_file_bytes"]:
                raise ValueError("source exceeds max_file_bytes")
            text = decode_python_text(raw, strict=True) if language == "python" else raw.decode("utf-8-sig")
        except (OSError, ValueError, RuntimeError) as exc:
            report_error("read", frel, str(exc))
            skipped.add(frel)
            continue
        try:
            # Python's own parser also checks syntax that error-recovery
            # grammars may accept. The matcher tree is shared by all rules.
            if language == "python":
                ast.parse(text, filename=frel)
            node = SgRoot(text, variant).root()
            _require_complete_tree(node)
        except Exception as exc:
            report_error("parse", frel, str(exc))
            skipped.add(frel)
            continue
        for rel, meta, problems in matching_rules:
            if variant in problems:
                report_error("pattern", frel, problems[variant], rel)
                skipped.add(frel)
                continue
            try:
                matches = node.find_all(pattern=meta["pattern"])
            except Exception as exc:
                report_error("match", frel, str(exc), rel)
                skipped.add(frel)
                continue
            scanned.add(frel)
            total_findings += len(matches)
            for match in matches:
                if len(findings) >= limit:
                    break
                region = match.range()
                findings.append(Finding(
                    rel, meta["pattern_line"], meta["title"], meta.get("severity", "warning"),
                    language, meta["pattern"],
                    frel, region.start.line + 1, region.end.line + 1, match.text()))
    return {
        "available": True,
        "rules": len(active),
        "files_scanned": len(scanned),
        "skipped_files": len(skipped),
        "finding_count": len(findings),
        "total_findings": total_findings,
        "truncated": total_findings > len(findings),
        "complete": not errors,
        "passed": not errors and not total_findings,
        "error_count": len(errors),
        "errors": errors,
        "rule_case_reports": case_reports,
        "preview_card": _card,
        "findings": [asdict(finding) for finding in findings],
    }
