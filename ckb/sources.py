"""Discover project sources and turn their text into cited entries."""

from __future__ import annotations

import os
import stat
import subprocess
from dataclasses import dataclass
from os.path import normcase
from pathlib import Path

from .model import Entry, MAX_RULE_CASE_BYTES, is_card_path, is_rule_cases_path, physical_lines
from .project import parse_card


@dataclass(frozen=True)
class SourceIssue:
    path: Path
    message: str
    directory: bool = False


def _local(root: Path, path: Path) -> bool:
    rel = path.relative_to(root)
    return (".." not in rel.parts and not path.is_symlink()
            and normcase(str(path.resolve())) == normcase(str(path)))


def _utf8_encodable(rel: str) -> bool:
    """SQLite TEXT parameters cannot carry filesystem surrogate escapes."""
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _display_rel(rel: str) -> str:
    """Render a non-encodable path safely for warnings and JSON output."""
    return rel.encode("unicode_escape").decode("ascii")


def _eligible(path: Path, root: Path, config: dict) -> str | None:
    """Return None when the source is indexable, else a short rejection reason."""
    rel = path.relative_to(root)
    if any(part in config["exclude"] or part.startswith(".") for part in rel.parts[:-1]):
        return "excluded"
    if path.suffix.lower() not in config["extensions"]:
        return "extension"
    if not _local(root, path):
        return "not_local"
    try:
        info = path.stat()
    except FileNotFoundError:
        # An intentionally deleted tracked file is no longer a source.
        return "not_local"
    if not stat.S_ISREG(info.st_mode):
        return "not_local"
    if info.st_size > config["max_file_bytes"]:
        return "oversize"
    return None


def _walk(root: Path, config: dict, issues: list[SourceIssue] | None = None):
    def on_error(exc: OSError) -> None:
        if issues is not None:
            issues.append(SourceIssue(Path(exc.filename) if exc.filename else root,
                                      f"cannot discover sources ({exc})", directory=True))

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=on_error):
        folder = Path(directory)
        keep = []
        for name in sorted(dirs):
            if name in config["exclude"] or name.startswith("."):
                continue
            try:
                if _local(root, folder / name):
                    keep.append(name)
            except (OSError, ValueError, RuntimeError) as exc:
                if issues is not None:
                    issues.append(SourceIssue(folder / name, f"cannot discover sources ({exc})", directory=True))
                continue
        dirs[:] = keep
        for name in sorted(files):
            yield folder / name


def source_files(root: Path, config: dict, warnings: list[str] | None = None, *,
                 issues: list[SourceIssue] | None = None) -> list[Path]:
    root = root.resolve()
    command = ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard", "-z"]
    try:
        # Preserve the MCP transport's stdin; Git discovery never reads it.
        result = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True)
        candidates = (root / x.decode("utf-8", errors="surrogateescape") for x in result.stdout.split(b"\0") if x)
    except (OSError, subprocess.CalledProcessError):
        candidates = _walk(root, config, issues)
    files = set()
    for path in candidates:
        try:
            rel = path.relative_to(root).as_posix()
            if not _utf8_encodable(rel):
                if (issues is not None and path.suffix.lower() in config["extensions"]
                        and not any(part in config["exclude"] or part.startswith(".")
                                    for part in path.relative_to(root).parts[:-1])):
                    issues.append(SourceIssue(path, "source file name is not UTF-8 encodable"))
                continue
            reason = _eligible(path, root, config)
            if reason is None:
                files.add(path)
            elif reason == "oversize":
                message = f"skipped source over max_file_bytes ({config['max_file_bytes']})"
                if warnings is not None:
                    warnings.append(f"{rel}: {message}; raise the limit to index it")
                if issues is not None:
                    issues.append(SourceIssue(path, message))
        except (OSError, ValueError, RuntimeError) as exc:
            if issues is not None:
                issues.append(SourceIssue(path, f"cannot discover source ({exc})"))
            continue
    knowledge = root / ".ckb" / "knowledge"
    # Cards are indexed whole regardless of the source-file extension or byte limit.
    try:
        if _local(root, knowledge):
            for path in knowledge.glob("*.md"):
                try:
                    if not _local(root, path) or not path.is_file():
                        continue
                    rel = path.relative_to(root).as_posix()
                    if not _utf8_encodable(rel):
                        if warnings is not None:
                            warnings.append(f"{_display_rel(rel)}: skipped knowledge card "
                                            "with non-UTF-8 file name")
                        continue
                    files.add(path)
                except (OSError, ValueError, RuntimeError):
                    continue
    except (OSError, ValueError, RuntimeError):
        pass
    cases = root / ".ckb" / "rule-cases"
    # Governance fixtures are content-addressed but not searchable source.
    try:
        if _local(root, cases):
            for path in sorted(cases.glob("*.json")):
                if not _local(root, path) or not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                if not is_rule_cases_path(rel) or not _utf8_encodable(rel):
                    continue
                if path.stat().st_size <= MAX_RULE_CASE_BYTES:
                    files.add(path)
                elif warnings is not None:
                    warnings.append(f"{rel}: rule case suite exceeds size limit")
    except (OSError, ValueError, RuntimeError) as exc:
        if warnings is not None:
            warnings.append(f".ckb/rule-cases: cannot discover fixtures ({exc})")
    return sorted(files)


def chunks(text: str, rel: str, config: dict) -> list[Entry]:
    lines = physical_lines(text, universal_newlines=Path(rel).suffix.lower() in {".py", ".md"})
    if not lines:
        return []
    size = config["chunk_lines"]
    stride = size - config["overlap_lines"]
    entries = []
    for start in range(0, len(lines), stride):
        part = lines[start:start + size]
        entries.append(Entry(rel, "code" if Path(rel).suffix.lower() != ".md" else "note", "active",
                             f"{rel}:{start + 1}", "", rel, "\n".join(part), start + 1, start + len(part)))
        if start + size >= len(lines):
            break
    return entries


def entries_for_source(text: str, rel: str, config: dict) -> list[Entry]:
    if is_rule_cases_path(rel):
        return []
    if not is_card_path(rel):
        return chunks(text, rel, config)
    meta = parse_card(text, rel)
    # A metadata-only card is valid knowledge. Cite the real front matter
    # rather than emitting an empty body that adaptive retrieval discards.
    content = meta["body"] or "\n".join(physical_lines(text)[:meta["end_line"]])
    return [Entry(rel, meta["kind"], meta["status"], meta["title"], meta["summary"], meta["scope"],
                  content, meta["start_line"], meta["end_line"],
                  pinned=meta.get("pinned") == "true")]
