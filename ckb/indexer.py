"""Incrementally build the derived index from project files."""

from __future__ import annotations

import hashlib
import json
import sys
from os.path import normcase
from pathlib import Path

from .language_structure import analyze_foreign, parser_signature
from .model import is_card_path
from .project import card_evidence_specs, config_for, parse_card
from .sources import entries_for_source, source_files
from .storage import IndexStore
from .structure import analyze_python, decode_python_text


# Change when the policy for producing index entries changes. Keeping the
# policy alongside configuration in the digest forces a safe rebuild of old
# entries even when source contents themselves have not changed.
_INDEX_POLICY_VERSION = 12


def _build_fingerprint(config: dict, src_is_package: bool) -> str:
    material = json.dumps({"policy": _INDEX_POLICY_VERSION, "config": config,
                           "src_is_package": src_is_package,
                           "python_parser": list(sys.version_info[:2]),
                           "foreign_parsers": parser_signature()},
                          ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def index(root: Path) -> dict:
    root = root.resolve()
    # Validate the project before opening or creating its derived index.
    config_for(root)
    seen: set[str] = set()
    warnings: list[str] = []
    changed = 0
    removed = 0
    anchor_specs: dict[str, list[tuple[str, str]]] = {}

    with IndexStore(root) as store:
        with store.transaction():
            # Discover inside the write transaction so overlapping refreshes
            # cannot publish an older discovery list after a newer refresh.
            config = config_for(root)
            files = source_files(root, config, warnings)
            src_is_package = any(path.relative_to(root).as_posix() == "src/__init__.py" for path in files)
            fingerprint = _build_fingerprint(config, src_is_package)
            rebuild = store.fingerprint() != fingerprint
            for path in files:
                rel = path.relative_to(root).as_posix()
                seen.add(rel)
                try:
                    if normcase(str(path.resolve(strict=True))) != normcase(str(path)):
                        raise ValueError("Source path redirects through a symlink")
                    raw = path.read_bytes()
                except (OSError, ValueError) as exc:
                    warnings.append(f"{rel}: cannot read source ({exc})")
                    removed += int(store.delete_file(rel))
                    continue

                digest = hashlib.sha256(raw).hexdigest()
                if not rebuild and store.file_digest(rel) == digest:
                    continue

                try:
                    # Ordinary source snippets historically decode replacement
                    # characters. Cards must remain valid UTF-8 and metadata.
                    text = (decode_python_text(raw) if path.suffix.lower() == ".py" else
                            raw.decode("utf-8", errors="strict" if is_card_path(rel) else "replace"))
                    records = entries_for_source(text, rel, config)
                except (UnicodeError, ValueError) as exc:
                    if not is_card_path(rel):
                        raise
                    message = str(exc)
                    warnings.append(message if message.startswith(f"{rel}:") else f"{rel}: {message}")
                    # Never serve stale instructions from an invalid card.
                    removed += int(store.delete_file(rel))
                    continue

                # Database errors are deliberately not caught: all preceding
                # replacements and the build fingerprint must roll back.
                structure = analyze_python(raw, rel, src_is_package=src_is_package)
                foreign_structure = analyze_foreign(raw, rel) if structure is None else None
                store.replace_file(rel, digest, records)
                if structure is not None:
                    store.replace_structure(rel, structure)
                if foreign_structure is not None:
                    store.replace_foreign_structure(rel, foreign_structure)
                if is_card_path(rel):
                    # Cards are small; re-parsing keeps entries_for_source's
                    # signature stable while collecting anchor declarations.
                    meta = parse_card(text, rel)
                    specs = card_evidence_specs(meta, rel)
                    store.replace_card_evidence(rel, specs)
                    anchor_specs[rel] = [(target, symbol) for relation, target, symbol, _, _ in specs
                                         if relation != "rule_check"]
                changed += 1

            for rel in sorted(store.indexed_paths() - seen):
                removed += int(store.delete_file(rel))
            warnings.extend(store.refresh_card_anchors(anchor_specs))
            if changed or removed:
                store.optimize_fts()
            if rebuild:
                store.set_fingerprint(fingerprint)
            entries = store.count_entries()
            # Include persistent syntax parse failures even when the source hash
            # did not change during this incremental refresh. Text retrieval
            # remains available for these files.
            for module in store.python_modules():
                if module.parse_error:
                    error = module.parse_error
                    warnings.append(error if error.startswith(f"{module.path}:") else
                                    f"{module.path}: Python AST unavailable ({error})")
            unavailable: dict[str, int] = {}
            for module in store.foreign_modules():
                if not module.parser_available:
                    unavailable[module.language] = unavailable.get(module.language, 0) + 1
                elif module.parse_error:
                    warnings.append(f"{module.path}: {module.language} AST unavailable ({module.parse_error})")
            for language, count in sorted(unavailable.items()):
                warnings.append(f"{language} parser unavailable for {count} indexed file(s); "
                                "text remains searchable. Install or repair the 'languages' extra "
                                "and rerun ckb index.")
            graph_counts = store.graph_counts()

    return {"scanned": len(files), "changed": changed, "removed": removed,
            "entries": entries, "warnings": warnings, **graph_counts}
