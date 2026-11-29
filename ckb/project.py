"""Project configuration and editable Markdown knowledge assets."""

from __future__ import annotations

import hashlib
import json
import re
from os.path import normcase
from pathlib import Path

from .model import KINDS, LINT_LANGUAGES, LINT_SEVERITIES, STATUSES, is_card_path, is_rule_cases_path, normalize_scope, physical_lines


DEFAULT_CONFIG = {
    "extensions": [".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts",
                   ".go", ".rs", ".java", ".vue", ".md"],
    "exclude": [".git", ".venv", "venv", "node_modules", "dist", "build", "coverage", "__pycache__", ".next"],
    "max_file_bytes": 262144,
    "chunk_lines": 80,
    "overlap_lines": 10,
}


def _local_path(root: Path, relative: str) -> Path:
    path = root / relative
    try:
        local = not path.is_symlink() and normcase(str(path.resolve())) == normcase(str(path))
    except (OSError, RuntimeError) as exc:
        raise ValueError(f"{relative}: cannot resolve project path") from exc
    if not local:
        raise ValueError(f"{relative}: must not redirect through a symlink")
    return path


def init(root: Path) -> list[Path]:
    root = root.resolve()
    knowledge = _local_path(root, ".ckb/knowledge")
    config = _local_path(root, ".ckb/config.json")
    example = _local_path(root, ".ckb/knowledge/style.md")
    knowledge.mkdir(parents=True, exist_ok=True)
    made = []
    if not config.exists():
        try:
            with config.open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(DEFAULT_CONFIG, indent=2, ensure_ascii=False) + "\n")
            made.append(config)
        except FileExistsError:
            # Another process initialized the project between exists() and
            # open(); its file is authoritative and needs no rewrite.
            pass
    if not example.exists():
        try:
            with example.open("x", encoding="utf-8") as stream:
                stream.write(
                    "---\nkind: rule\nstatus: draft\ntitle: Project coding conventions\n"
                    "summary: Replace this example with your team's naming, layering, error, test and API rules.\n"
                    "scope: **\n---\n\n"
                    "## Naming\nDocument naming rules.\n\n## Layers\nDocument dependency direction.\n\n"
                    "## Errors\nDocument error handling.\n\n## Tests\nDocument test expectations.\n\n"
                    "## APIs\nDocument interface contracts.\n"
                )
            made.append(example)
        except FileExistsError:
            pass
    return made


def config_for(root: Path) -> dict:
    path = _local_path(root.resolve(), ".ckb/config.json")
    if not path.exists():
        raise ValueError("Run `ckb init` in the project first.")
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f".ckb/config.json: {exc}") from exc
    if not isinstance(config, dict):
        raise ValueError(".ckb/config.json must contain a JSON object")
    missing = sorted(DEFAULT_CONFIG.keys() - config.keys())
    if missing:
        raise ValueError(f".ckb/config.json: missing {', '.join(missing)}")
    extensions = config["extensions"]
    if not isinstance(extensions, list) or any(
        not isinstance(ext, str) or len(ext) < 2 or not ext.startswith(".")
        or any(ch.isspace() or ch in "/\\:\0" for ch in ext) for ext in extensions
    ):
        raise ValueError("extensions must be a list of file extensions, e.g. ['.py', '.md']")
    exclude = config["exclude"]
    if not isinstance(exclude, list) or any(
        not isinstance(name, str) or not name.strip() or name in {".", ".."}
        or any(ch in name for ch in "/\\:\0\r\n") for name in exclude
    ):
        raise ValueError("exclude must be a list of directory names")
    for key in ("chunk_lines", "max_file_bytes"):
        if type(config[key]) is not int or config[key] <= 0:
            raise ValueError(f"{key} must be a positive integer")
    if type(config["overlap_lines"]) is not int or not 0 <= config["overlap_lines"] < config["chunk_lines"]:
        raise ValueError("overlap_lines must be a nonnegative integer less than chunk_lines")
    return {**config, "extensions": [ext.lower() for ext in extensions]}


_ANCHOR_SYMBOL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")


def _parse_anchors(value: str, path: str, *, field: str = "anchors") -> list[tuple[str, str]]:
    """Parse ``path[:qualified_symbol], ...`` into concrete anchor targets."""
    anchors = []
    for item in value.split(","):
        item = item.strip()
        if not item:
            raise ValueError(f"{path}: {field} contains an empty item")
        target, sep, symbol = item.partition(":")
        try:
            target = normalize_scope(target.strip())
        except ValueError as exc:
            raise ValueError(f"{path}: {field} {item!r}: {exc}") from exc
        if not target or any(ch in target for ch in "*?[]"):
            raise ValueError(f"{path}: {field} {item!r} must be a concrete project-relative file path")
        symbol = symbol.strip()
        if sep and not _ANCHOR_SYMBOL.fullmatch(symbol):
            raise ValueError(f"{path}: {field} symbol must be a dotted identifier: {item!r}")
        anchors.append((target, symbol))
    return anchors


def _parse_dependencies(value: str, path: str) -> list[str]:
    dependencies = []
    for item in value.split(","):
        target = normalize_scope(item.strip())
        if not is_card_path(target) or any(ch in target for ch in "*?[]"):
            raise ValueError(f"{path}: depends_on requires a concrete .ckb/knowledge/*.md path")
        if target == path:
            raise ValueError(f"{path}: a knowledge card cannot depend on itself")
        dependencies.append(target)
    return list(dict.fromkeys(dependencies))


def _check_pattern_balance(pattern: str, path: str, language: str) -> None:
    """Best-effort bracket check, without counting literal/comment contents.

    Defer ambiguous ECMAScript regex/JSX syntax to the actual matcher rather
    than rejecting valid patterns with a language-agnostic bracket counter.
    """
    pairs = {")": "(", "]": "[", "}": "{"}
    stack: list[str] = []
    ecmascript = language in {"javascript", "typescript"}
    index = 0
    unbalanced = False
    while index < len(pattern):
        ch = pattern[index]
        if ch in "\"'" or (ecmascript and ch == "`"):
            delimiter = ch * 3 if language == "python" and pattern.startswith(ch * 3, index) else ch
            index += len(delimiter)
            while index < len(pattern) and not pattern.startswith(delimiter, index):
                index += 2 if pattern[index] == "\\" else 1
            if index >= len(pattern):
                # The matcher handles ambiguous/partial literal syntax.
                return
            index += len(delimiter)
            continue
        if (language == "python" and ch == "#") or (language != "python" and pattern.startswith("//", index)):
            break
        if language != "python" and pattern.startswith("/*", index):
            end = pattern.find("*/", index + 2)
            if end == -1:
                return
            index = end + 2
            continue
        if ecmascript and ch in "/<":
            # Regex literals, JSX text and tags are not ordinary brackets.
            return
        if ch in "([{":
            stack.append(ch)
        elif ch in pairs:
            if not stack or stack.pop() != pairs[ch]:
                unbalanced = True
        index += 1
    if stack or unbalanced:
        raise ValueError(f"{path}: pattern has unbalanced brackets")


def parse_card(text: str, path: str) -> dict:
    lines = physical_lines(text)
    if not lines or lines[0].strip() != "---":
        raise ValueError(f"{path}: missing front matter")
    try:
        end = next(index for index in range(1, len(lines)) if lines[index].strip() == "---")
    except StopIteration as exc:
        raise ValueError(f"{path}: unclosed front matter") from exc
    meta = {}
    field_lines: dict[str, int] = {}
    for line_number, line in enumerate(lines[1:end], start=2):
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"{path}: invalid front matter line: {line}")
        key, value = line.split(":", 1)
        key = key.strip()
        if not key or key in meta:
            raise ValueError(f"{path}: invalid or duplicate front matter key: {key!r}")
        meta[key] = value.strip()
        field_lines[key] = line_number
    if meta.get("kind") not in KINDS:
        raise ValueError(f"{path}: kind must be one of {', '.join(sorted(KINDS))}")
    if meta.get("status") not in STATUSES:
        raise ValueError(f"{path}: status must be one of {', '.join(sorted(STATUSES))}")
    if not meta.get("title") or not meta.get("summary") or not meta.get("scope"):
        raise ValueError(f"{path}: title, summary and scope are required")
    try:
        meta["scope"] = normalize_scope(meta["scope"])
    except ValueError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if not meta["scope"]:
        raise ValueError(f"{path}: scope is required")
    if "pinned" in meta:
        if meta["pinned"] not in ("true", "false"):
            raise ValueError(f"{path}: pinned must be true or false")
        if meta["kind"] != "rule":
            raise ValueError(f"{path}: pinned is only valid for rule cards")
    meta["anchors"] = _parse_anchors(meta["anchors"], path) if "anchors" in meta else []
    meta["tests"] = _parse_anchors(meta["tests"], path, field="tests") if "tests" in meta else []
    if any(is_card_path(target) for target, _ in meta["tests"]):
        raise ValueError(f"{path}: tests must reference source/test files, not knowledge cards")
    meta["depends_on"] = _parse_dependencies(meta["depends_on"], path) if "depends_on" in meta else []
    meta["evidence_lines"] = {key: field_lines[key] for key in ("anchors", "tests", "depends_on", "pattern", "cases")
                              if key in field_lines}
    if "language" in meta and meta["language"] not in LINT_LANGUAGES:
        raise ValueError(f"{path}: language must be one of {', '.join(sorted(LINT_LANGUAGES))}")
    if "severity" in meta and meta["severity"] not in LINT_SEVERITIES:
        raise ValueError(f"{path}: severity must be one of {', '.join(sorted(LINT_SEVERITIES))}")
    if "pattern" in meta:
        if meta["kind"] != "rule":
            raise ValueError(f"{path}: pattern is only valid for rule cards")
        pattern = meta["pattern"]
        if not pattern or len(pattern.splitlines()) != 1 or pattern.splitlines()[0] != pattern:
            raise ValueError(f"{path}: pattern must be a nonempty single line")
        if meta.get("language") not in LINT_LANGUAGES:
            raise ValueError(f"{path}: pattern requires language: {', '.join(sorted(LINT_LANGUAGES))}")
        _check_pattern_balance(pattern, path, meta["language"])
        meta["pattern_line"] = field_lines["pattern"]
    if "cases" in meta:
        cases = normalize_scope(meta["cases"])
        if not meta.get("pattern") or not is_rule_cases_path(cases) or any(ch in cases for ch in "*?[]"):
            raise ValueError(f"{path}: cases requires an executable rule and a concrete .ckb/rule-cases/*.json file")
        if any(target == cases for target, _ in meta["tests"]):
            raise ValueError(f"{path}: declare rule fixtures using cases, not tests")
        meta["cases"] = cases

    first = end + 1
    last = len(lines)
    while first < last and not lines[first].strip():
        first += 1
    while last > first and not lines[last - 1].strip():
        last -= 1
    meta["body"] = "\n".join(lines[first:last])
    # An empty body still has usable title/summary evidence in the front matter.
    meta["start_line"] = first + 1 if first < last else 1
    meta["end_line"] = last if first < last else end + 1
    return meta


def card_evidence_specs(meta: dict, path: str) -> list[tuple[str, str, str, int, str]]:
    """Exact front-matter citations for derived knowledge evidence edges."""
    lines = meta["evidence_lines"]
    specs = [(relation, target, symbol, lines[field], "")
             for relation, field in (("anchor", "anchors"), ("test", "tests"))
             for target, symbol in meta[field]]
    specs.extend(("depends_on", target, "", lines["depends_on"], "") for target in meta["depends_on"])
    if meta.get("pattern"):
        detail = json.dumps({"pattern": meta["pattern"], "language": meta["language"],
                             "severity": meta.get("severity", "warning"), "cases": meta.get("cases", "")}, ensure_ascii=False)
        specs.append(("rule_check", path, "", lines["pattern"], detail))
    if meta.get("cases"):
        specs.append(("test", meta["cases"], "", lines["cases"], '{"test_kind":"rule_cases"}'))
    return list(dict.fromkeys(specs))


def add_card(root: Path, kind: str, title: str, summary: str, body: str, *,
             scope: str = "**", status: str = "draft") -> str:
    root = root.resolve()
    config_for(root)
    if not isinstance(kind, str) or kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(sorted(KINDS))}")
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError(f"status must be one of {', '.join(sorted(STATUSES))}")
    if not isinstance(body, str):
        raise ValueError("body must be a string")
    for name, value in (("title", title), ("summary", summary), ("scope", scope)):
        if not isinstance(value, str) or not value.strip() or len(value.splitlines()) != 1 or value.splitlines()[0] != value:
            raise ValueError(f"{name} must be a nonempty single line")
    scope = normalize_scope(scope)
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    if not slug:
        slug = "card-" + hashlib.sha256(title.encode("utf-8")).hexdigest()[:12]
    path = _local_path(root, f".ckb/knowledge/{slug}.md")
    card = (f"---\nkind: {kind}\nstatus: {status}\n"
            f"title: {title}\nsummary: {summary}\nscope: {scope}\n---\n\n{body.strip()}\n")
    parse_card(card, path.name)
    with path.open("x", encoding="utf-8") as stream:
        stream.write(card)
    return path.relative_to(root).as_posix()


def load_cards(root: Path) -> tuple[list[tuple[str, dict]], list[tuple[str, str]]]:
    """Read local cards and return valid metadata plus path-linked errors."""
    root = root.resolve()
    cards: list[tuple[str, dict]] = []
    errors: list[tuple[str, str]] = []
    try:
        knowledge = _local_path(root, ".ckb/knowledge")
        # iterdir propagates directory I/O errors instead of hiding them in a glob.
        try:
            paths = sorted(path for path in knowledge.iterdir() if path.suffix.lower() == ".md")
        except FileNotFoundError:
            paths = []
    except (ValueError, OSError) as exc:
        return cards, [(".ckb/knowledge", str(exc))]
    for path in paths:
        rel = path.relative_to(root).as_posix()
        try:
            rel.encode("utf-8")
        except UnicodeEncodeError:
            errors.append((rel.encode('unicode_escape').decode('ascii'),
                           "knowledge card file name is not UTF-8 encodable"))
            continue
        try:
            _local_path(root, rel)
            if not path.is_file():
                raise ValueError(f"{rel}: expected a Markdown file")
            cards.append((rel, parse_card(path.read_text(encoding="utf-8"), rel)))
        except (ValueError, OSError) as exc:
            errors.append((rel, str(exc)))
    return cards, errors


def validate(root: Path) -> list[str]:
    root = root.resolve()
    errors = []
    try:
        config_for(root)
    except (ValueError, OSError) as exc:
        errors.append(str(exc))
    cards, card_errors = load_cards(root)
    errors.extend(message if message.startswith(f"{rel}:") else f"{rel}: {message}"
                  for rel, message in card_errors)
    for rel, meta in cards:
        if meta.get("cases"):
            from .rulecases import load_cases
            try:
                load_cases(root, meta["cases"], meta["language"])
            except (ValueError, OSError) as exc:
                errors.append(f"{rel}: {exc}")
        if meta.get("pattern"):
            # Optional deeper syntax validation when the lint extra is present;
            # without it the structural pre-check in parse_card still applies.
            from .lint import validate_pattern
            problem = validate_pattern(meta["pattern"], meta["language"])
            if problem:
                errors.append(f"{rel}: {problem}")
    return errors
