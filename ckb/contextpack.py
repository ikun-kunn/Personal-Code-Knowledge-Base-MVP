"""Assemble the task pack and its evidence from one index read snapshot."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .impact import impact_context
from .indexer import index
from .language_structure import structural_language
from .model import normalize_scope
from .retrieval import DEFAULT_CONTEXT_STRATEGY, assemble_context
from .storage import IndexStore


def _format_warnings(warnings: list[str], capacity: int) -> str:
    if not warnings or capacity < 40:
        return ""
    result = f"## Index warnings ({len(warnings)})\n"
    for warning in warnings:
        line = "- " + warning.replace("\r", " ").replace("\n", " ") + "\n"
        if len(result) + len(line) > capacity - 2:
            remaining = capacity - len(result) - 3
            if remaining > 8:
                result += line[:remaining].rstrip() + "…\n"
            break
        result += line
    return result + "\n"


def assemble_task_context(root: Path, store: IndexStore, query: str, *, scope: str = "",
                          budget: int = 6000, limit: int = 8, include_impact: bool = True,
                          strategy: str = DEFAULT_CONTEXT_STRATEGY, warnings: list[str] | None = None,
                          trace: bool = True, revision: str | None = None,
                          usage_out: list[str] | None = None) -> dict:
    """Render a task pack without refreshing or writing inside the snapshot."""
    if not query.strip():
        raise ValueError("Query cannot be empty")
    if budget < 200:
        raise ValueError("budget must be at least 200 characters")
    scope = normalize_scope(scope)
    warning_text = _format_warnings(warnings or [], min(budget // 5, budget - 200))
    remaining = budget - len(warning_text)
    preview = ""
    impacts: list[dict] = []
    if (strategy in {"symbolic", "adaptive", "governed"} and include_impact and structural_language(scope) and remaining >= 1200
            and not any(character in scope for character in "*?[]")):
        hint = impact_context(root, scope, min(900, remaining // 5) - 1, _store=store,
                              evidence_out=impacts if trace else None)
        if hint:
            preview = "\n" + hint
    result = assemble_context(store, query, scope=scope, budget=remaining - len(preview), limit=limit,
                              strategy=strategy, trace=trace, usage_out=usage_out)
    pack = result["text"]
    text = warning_text + pack + preview
    result.update(text=text, budget=budget)
    if trace:
        digests = {}
        for section in result["sections"]:
            for key in ("text_start", "text_end", "body_start", "body_end"):
                section[key] += len(warning_text)
            digests[section["path"]] = section["source_sha256"]
        for item in impacts:
            for key in ("text_start", "text_end"):
                item[key] += len(warning_text) + len(pack) + 1
            digests.update(item["source_digests"])
        result.update(impact=impacts, warnings_text=warning_text, warning_count=len(warnings or []),
                      source_digests=digests, index_revision=revision or store.source_revision(),
                      text_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
    return result


def task_context_details(root: Path, query: str, *, scope: str = "", budget: int = 6000,
                         limit: int = 8, include_impact: bool = True, record_usage: bool = False,
                         trace: bool = True, strategy: str = DEFAULT_CONTEXT_STRATEGY) -> dict:
    """Refresh and assemble; only actual task retrievals update card usage."""
    if not query.strip() or budget < 200:
        raise ValueError("Provide a query and budget of at least 200 characters")
    root = root.resolve()
    scope = normalize_scope(scope)
    report = index(root)
    used: list[str] = []
    with IndexStore(root) as store, store.snapshot():
        result = assemble_task_context(root, store, query, scope=scope, budget=budget, limit=limit,
                                       include_impact=include_impact, warnings=report.get("warnings", []),
                                       trace=trace, strategy=strategy, usage_out=used if record_usage else None)
    if used:
        with IndexStore(root) as store, store.transaction():
            store.note_card_usage(used)
    return result
