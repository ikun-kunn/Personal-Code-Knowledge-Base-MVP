"""Shared knowledge entries and project-relative scope rules."""

from __future__ import annotations

import fnmatch
from dataclasses import dataclass
from pathlib import PurePosixPath


KINDS = {"rule", "decision", "pattern", "incident", "note"}
STATUSES = {"active", "draft", "deprecated"}
# Languages the optional ast-grep lint extra can parse. Vue is intentionally
# excluded: ast-grep has no Vue grammar and requesting one panics natively.
LINT_LANGUAGES = {"python", "javascript", "typescript", "java"}
LINT_SEVERITIES = {"warning", "error"}
MAX_RULE_CASE_BYTES = 262144


def physical_lines(text: str, *, universal_newlines: bool = True) -> list[str]:
    """Split source lines without treating Unicode separators as newlines.

    Python and Markdown use universal newlines; Tree-sitter source rows
    advance on LF. Normalize CRLF for display in either case.
    """
    text = text.replace("\r\n", "\n")
    if universal_newlines:
        text = text.replace("\r", "\n")
    return text.removesuffix("\n").split("\n") if text else []


@dataclass
class Entry:
    path: str
    kind: str
    status: str
    title: str
    summary: str
    scope: str
    content: str
    start_line: int
    end_line: int
    score: float = 0.0
    pinned: bool = False


def is_card_path(rel: str) -> bool:
    path = PurePosixPath(rel.replace("\\", "/"))
    return len(path.parts) == 3 and path.parts[:2] == (".ckb", "knowledge") and path.suffix == ".md"


def is_rule_cases_path(rel: str) -> bool:
    path = PurePosixPath(rel.replace("\\", "/"))
    return len(path.parts) == 3 and path.parts[:2] == (".ckb", "rule-cases") and path.suffix == ".json"


def normalize_scope(scope: str) -> str:
    """Normalize a relative source path or glob for platform-independent matching."""
    if not isinstance(scope, str):
        raise ValueError("Scope must be a string")
    path = PurePosixPath(scope.replace("\\", "/"))
    if ":" in scope or path.is_absolute() or ".." in path.parts or any(ch in scope for ch in "\0\r\n"):
        raise ValueError("Use a project-relative file path or scope")
    return "/".join(path.parts)


def card_applies(scope: str, pattern: str) -> bool:
    scope = normalize_scope(scope)
    pattern = normalize_scope(pattern)
    return fnmatch.fnmatchcase(scope, pattern) if scope else pattern == "**"


def is_test_path(path: str) -> bool:
    """Filename heuristic for candidate tests, not proof of test coverage."""
    parts = path.split("/")
    name = parts[-1]
    return (any(part in {"test", "tests", "__tests__"} for part in parts[:-1]) or
            name.startswith("test_") or name.endswith("_test.py") or ".test." in name or ".spec." in name)
