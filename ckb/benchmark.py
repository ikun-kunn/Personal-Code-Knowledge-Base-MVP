"""Reproducible labelled retrieval evaluation, not model-answer evaluation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from statistics import mean

from .contextpack import assemble_task_context
from .indexer import index
from .model import is_card_path, normalize_scope
from .project import _local_path
from .replay import validate_context_inputs
from .storage import IndexStore
from .structure import Symbol
from .symbolretrieval import symbol_coverage, visible_source_lines


DEFAULT_DATASET = "benchmarks/tasks.json"
_MAX_DATASET = 256 * 1024
_STRATEGIES = ("symbolic", "adaptive", "governed", "search_only")


def _labels(value, *, cards: bool) -> list[str]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError("Expected at most 100 labelled paths per category")
    for path in value:
        if (not isinstance(path, str) or not path or normalize_scope(path) != path
                or any(ch in path for ch in "*?[]") or is_card_path(path) != cards):
            raise ValueError(f"Invalid {'card' if cards else 'source'} label: {path!r}")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate path label")
    return value


def _symbol_labels(value) -> list[dict]:
    if not isinstance(value, list) or len(value) > 100:
        raise ValueError("Expected at most 100 symbol labels per task")
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"path", "qualified_name", "start_line"}:
            raise ValueError("Invalid symbol label")
        path = _labels([item.get("path")], cards=False)[0]
        name = item.get("qualified_name")
        start = item.get("start_line")
        if not isinstance(name, str) or not name.strip() or len(name) > 256 or any(ch in name for ch in "\r\n\0"):
            raise ValueError("Invalid qualified symbol name")
        if start is not None and (type(start) is not int or start < 1):
            raise ValueError("Invalid symbol start line")
        key = (path, name, start)
        if key in seen:
            raise ValueError("Duplicate symbol label")
        seen.add(key)
        result.append({"path": path, "qualified_name": name, **({"start_line": start} if start is not None else {})})
    return result


def _dataset(root: Path, relative: str) -> tuple[list[dict], str, int]:
    if not relative or normalize_scope(relative) != relative:
        raise ValueError("Provide a project-relative dataset path")
    with _local_path(root, relative).open("rb") as stream:
        raw = stream.read(_MAX_DATASET + 1)
    if len(raw) > _MAX_DATASET:
        raise ValueError("Benchmark dataset exceeds size limit")
    data = json.loads(raw)
    if (not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] not in {1, 2}
            or not isinstance(data.get("tasks"), list)):
        raise ValueError("Invalid benchmark dataset version or tasks")
    tasks = data["tasks"]
    if not 1 <= len(tasks) <= 100:
        raise ValueError("Expected 1–100 benchmark tasks")
    ids = set()
    for task in tasks:
        if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task["id"].strip() or len(task["id"]) > 100:
            raise ValueError("Invalid benchmark task ID")
        if task["id"] in ids:
            raise ValueError("Duplicate benchmark task ID")
        ids.add(task["id"])
        task["scope"] = validate_context_inputs(task.get("query"), task.get("scope", ""), 6000, 8, True)
        task["required_sources"] = _labels(task.get("required_sources", []), cards=False)
        task["required_cards"] = _labels(task.get("required_cards", []), cards=True)
        if data["version"] == 1 and "required_symbols" in task:
            raise ValueError("Symbol labels require dataset version 2")
        task["required_symbols"] = _symbol_labels(task.get("required_symbols", []))
        if not any(task[key] for key in ("required_sources", "required_cards", "required_symbols")):
            raise ValueError("Every task needs at least one labelled path or symbol")
    return tasks, hashlib.sha256(raw).hexdigest(), data["version"]


def _resolve_labels(store: IndexStore, task: dict) -> list[Symbol]:
    result = []
    for label in task["required_symbols"]:
        matches = store.lookup_symbols(label["qualified_name"], qualified=True, path=label["path"],
                                       start_line=label.get("start_line"), limit=2)
        if len(matches) != 1:
            reason = "ambiguous" if matches else "unindexed"
            raise ValueError(f"Task {task['id']} has {reason} symbol label: {label['path']}:{label['qualified_name']}")
        if not matches[0].declaration_start_line:
            raise ValueError(f"Task {task['id']} has unavailable declaration range; refresh the index")
        if matches[0] in result:
            raise ValueError(f"Task {task['id']} has duplicate resolved symbol labels")
        result.append(matches[0])
    return result


def _recall(required: set[str], actual: set[str]) -> float | None:
    return len(required & actual) / len(required) if required else None


def _duplicate_source_lines(sections: list[dict]) -> float:
    """Fraction of cited source lines repeated across rendered excerpts."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    total = 0
    for item in sections:
        if is_card_path(item["path"]) or item["body_end"] <= item["body_start"]:
            continue
        start, end = item["start_line"], item["end_line"]
        ranges.setdefault(item["path"], []).append((start, end))
        total += end - start + 1
    distinct = 0
    for spans in ranges.values():
        previous_end = -1
        for start, end in sorted(spans):
            distinct += max(0, end - max(start, previous_end + 1) + 1)
            previous_end = max(previous_end, end)
    return (total - distinct) / total if total else 0.0


def _symbol_metrics(store: IndexStore, pack: dict, labels: list[Symbol]) -> dict:
    if not labels:
        return {"symbol_entry_recall": None, "symbol_complete_recall": None, "symbol_line_coverage": None,
                "symbol_entry_mrr": None, "labelled_line_precision": None, "required_symbol_evidence": []}
    full, partial = visible_source_lines(store, pack["text"], pack["sections"])
    evidence = [symbol_coverage(symbol, full, partial) for symbol in labels]
    labelled_lines = {(symbol.path, line) for symbol in labels for line in full.get(symbol.path, {})
                      if symbol.declaration_start_line <= line <= symbol.end_line}
    visible = sum(len(lines) for lines in full.values())
    ranks = [item["entry_rank"] for item in evidence if item["entry_rank"] is not None]
    return {"symbol_entry_recall": mean(item["entry_line_hit"] for item in evidence),
            "symbol_complete_recall": mean(item["complete"] for item in evidence),
            "symbol_line_coverage": mean(item["line_coverage"] for item in evidence),
            "symbol_entry_mrr": 1 / min(ranks) if ranks else 0.0,
            "labelled_line_precision": len(labelled_lines) / visible if visible else 0.0,
            "required_symbol_evidence": evidence}


def _measure(store: IndexStore, task: dict, pack: dict, labels: list[Symbol], *, target_available: bool) -> dict:
    # A path mentioned by an impact chain is not a code excerpt. Ignore empty
    # sections and count each distinct path only once for coverage and ranking.
    ordered = list(dict.fromkeys(section["path"] for section in pack["sections"]
                                 if section["body_end"] > section["body_start"]))
    actual = set(ordered)
    references = set(pack["source_digests"])
    required_sources, required_cards = set(task["required_sources"]), set(task["required_cards"])
    expected = required_sources | required_cards | {symbol.path for symbol in labels}
    rank = next((i for i, path in enumerate(ordered, 1) if path in expected), None)
    chars = len(pack["text"])
    return {"content_source_recall": _recall(required_sources, actual),
            "reference_source_recall": _recall(required_sources, references),
            "card_recall": _recall(required_cards, actual),
            "label_precision": len(expected & actual) / len(actual) if actual else 0.0,
            "reciprocal_rank": 1 / rank if rank else 0.0,
            "target_content_hit": float(task["scope"] in actual) if target_available else None,
            "duplicate_source_line_ratio": _duplicate_source_lines(pack["sections"]),
            "characters": chars, "budget_utilization": chars / pack["budget"],
            "distinct_content_paths": len(actual), "content_paths": ordered,
            "matched_sources": sorted(required_sources & actual), "missing_sources": sorted(required_sources - actual),
            "matched_cards": sorted(required_cards & actual), "missing_cards": sorted(required_cards - actual),
            "reference_only_sources": sorted((required_sources & references) - actual),
            **_symbol_metrics(store, pack, labels)}


def benchmark_context(root: Path, *, dataset: str = DEFAULT_DATASET,
                      budget: int = 6000, limit: int = 8) -> dict:
    """Evaluate all four strategies under identical source snapshots and budgets."""
    root = root.resolve()
    validate_context_inputs("benchmark", "", budget, limit, True)
    tasks, dataset_digest, version = _dataset(root, dataset)
    refresh = index(root)
    warnings = refresh.get("warnings", [])
    results = []
    with IndexStore(root) as store, store.snapshot():
        revision = store.source_revision()
        available = store.indexed_paths()
        if dataset in available:
            raise ValueError("Benchmark dataset must not be indexed as retrievable source (label leakage)")
        for task in tasks:
            missing = (set(task["required_sources"]) | set(task["required_cards"])) - available
            if missing:
                raise ValueError(f"Task {task['id']} labels unindexed paths: {', '.join(sorted(missing))}")
            labels = _resolve_labels(store, task)
            metrics = {}
            for strategy in _STRATEGIES:
                pack = assemble_task_context(root, store, task["query"], scope=task["scope"],
                                             budget=budget, limit=limit, strategy=strategy, warnings=warnings,
                                             revision=revision)
                metrics[strategy] = _measure(store, task, pack, labels, target_available=task["scope"] in available)
            results.append({"id": task["id"], "scope": task["scope"], "metrics": metrics})
    keys = ("content_source_recall", "reference_source_recall", "card_recall", "label_precision",
            "reciprocal_rank", "characters", "budget_utilization", "distinct_content_paths",
            "target_content_hit", "duplicate_source_line_ratio", "symbol_entry_recall", "symbol_complete_recall",
            "symbol_line_coverage", "symbol_entry_mrr", "labelled_line_precision")
    summary = {}
    for strategy in _STRATEGIES:
        summary[strategy] = {}
        for key in keys:
            values = [item["metrics"][strategy][key] for item in results if item["metrics"][strategy][key] is not None]
            summary[strategy][key] = mean(values) if values else None
    return {"dataset": dataset, "dataset_version": version, "dataset_sha256": dataset_digest, "index_revision": revision,
            "budget": budget, "limit": limit, "task_count": len(tasks), "summary": summary, "tasks": results,
            "index_warnings": warnings,
            "limitations": "Path and symbol labels are incomplete relevance judgments; symbol coverage counts only "
                           "fully visible indexed lines (entry line is not a full signature or runtime proof). Impact "
                           "references are advisory, characters are not tokens, and recall is not answer accuracy."}
