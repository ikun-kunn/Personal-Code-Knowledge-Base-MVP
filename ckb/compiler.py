"""Deterministic context candidate planning using indexed lexical evidence."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from itertools import islice
from pathlib import PurePosixPath

from .graph import DependencyView
from .model import Entry, card_applies, is_card_path, is_test_path
from .storage import IndexStore
from .structure import Symbol


_CHUNKS_PER_PATH = 4
_SEED_PATH_LIMIT = 24
_ANCHOR_CARDS_LIMIT = 4
_TERM_LIMIT = 64
_LEXICAL_WINDOW = 5000


@dataclass(frozen=True)
class Candidate:
    entry: Entry
    role: str
    reasons: tuple[str, ...]
    score: float
    focus_line: int | None = None
    symbol: Symbol | None = None


def _matches(text: str, terms: list[str]) -> int:
    lowered = text.lower()
    return sum((re.search(r"\b" + re.escape(term) + r"\b", lowered) is not None)
               if term.isascii() and len(term) < 3 else term in lowered for term in terms)


def _lexical(entry: Entry, query: str, terms: list[str]) -> float:
    return (5 * _matches(entry.title + " " + entry.summary, terms)
            + 5 * _matches(entry.path, terms) + 2 * _matches(entry.content, terms)
            + 4 * int(query.lower() in entry.content.lower()))


def _key(candidate: Candidate) -> tuple:
    return (-candidate.score, candidate.entry.path, candidate.entry.start_line, candidate.entry.end_line)


def _rule_candidates(store: IndexStore, scope: str, terms: list[str], limit: int) -> list[Candidate]:
    rules = [entry for entry in store.active_rules() if card_applies(scope, entry.scope)]
    rules.sort(key=lambda entry: (not entry.pinned,
                                 -_matches(entry.title + " " + entry.summary + " " + entry.content, terms),
                                 -len(entry.scope.replace("*", "")), entry.path))
    pinned = [entry for entry in rules if entry.pinned]
    ordinary = [entry for entry in rules if not entry.pinned][:min(3, max(1, limit // 2))]
    return [Candidate(entry, "governance", ("pinned_rule" if entry.pinned else "applicable_rule",), 0)
            for entry in pinned + ordinary]


def _card_candidates(store: IndexStore, query: str, scope: str, terms: list[str],
                     symbols: dict[str, list[dict]], links: list[dict]) -> list[Candidate]:
    cards = {entry.path: entry for entry in store.card_entries()
             if entry.status == "active" and entry.kind != "rule" and card_applies(scope, entry.scope)}
    anchors: dict[str, list[dict]] = defaultdict(list)
    for link in links:
        if link["relation"] == "anchor" and link["card_path"] in cards:
            anchors[link["card_path"]].append(link)
    result = []
    for path, entry in cards.items():
        lexical = _lexical(entry, query, terms)
        reasons = ["lexical_match"] if lexical else []
        direct = any(scope and row["target_path"] == scope for row in anchors[path])
        named = any(any(point["qualified_name"] == row["symbol"] for point in symbols.get(row["target_path"], []))
                    for row in anchors[path] if row["symbol"])
        if direct:
            reasons.append("target_anchor")
        if named:
            reasons.append("query_symbol_anchor")
        if reasons:
            result.append(Candidate(entry, "knowledge", tuple(reasons), lexical + 16 * direct + 22 * named))
    return sorted(result, key=_key)


def plan_candidates(store: IndexStore, query: str, scope: str, terms: list[str],
                    fts_terms: list[str], limit: int) -> tuple[list[Candidate], list[Candidate], list[Candidate], list[Candidate]]:
    """Return rules, target chunks, cards and diverse source chunks.

    The independent exact-path and symbol lookups avoid FTS-window starvation.
    Other seeds are limited to indexed imports and declared anchors; neither is
    a runtime-call claim. No benchmark labels or mutable usage data are used.
    """
    terms = list(dict.fromkeys(terms))[:_TERM_LIMIT]
    rules = _rule_candidates(store, scope, terms, limit)
    exact_target = bool(scope and not any(ch in scope for ch in "*?[]")
                        and not is_card_path(scope) and store.file_digest(scope) is not None)
    symbols: dict[str, list[dict]] = defaultdict(list)
    for point in store.symbol_locations(terms):
        symbols[point["path"]].append(point)
    links = store.card_evidence_rows()
    cards = _card_candidates(store, query, scope, terms, symbols, links)
    related: dict[str, set[str]] = defaultdict(set)
    if exact_target:
        # Only exact indexed module edges are promoted to candidate seeds.
        view = DependencyView(store)
        if scope in view.by_path:
            for edge in view.edges(scope):
                if edge.resolution == "indexed_module" and edge.target_path and edge.target_path != scope:
                    related[edge.target_path].add("direct_import")
    chosen_card_paths = {item.entry.path for item in cards[:_ANCHOR_CARDS_LIMIT]}
    selected_anchors = [(row["target_path"], row["symbol"]) for row in links
                        if row["card_path"] in chosen_card_paths and row["relation"] == "anchor"
                        and not is_card_path(row["target_path"])]
    for path, _ in selected_anchors:
        related[path].add("declared_anchor")
    anchor_names = [symbol.rsplit(".", 1)[-1] for _, symbol in selected_anchors if symbol]
    anchor_set = set(selected_anchors)
    anchor_points: dict[str, list[dict]] = defaultdict(list)
    for point in store.symbol_locations(anchor_names):
        if (point["path"], point["qualified_name"]) in anchor_set:
            anchor_points[point["path"]].append(point)
    paths: dict[str, list[Candidate]] = defaultdict(list)
    scope_parent = PurePosixPath(scope).parent.as_posix()
    test_task = is_test_path(scope) or bool(set(terms) & {"test", "tests", "pytest", "unittest"})

    def consider(entry: Entry, rank: float = 0.0) -> None:
        if is_card_path(entry.path) or entry.kind == "rule" or not entry.content.strip():
            return
        path = entry.path
        lexical = _lexical(entry, query, terms)
        points = [point for point in symbols.get(path, []) if entry.start_line <= point["start_line"] <= entry.end_line]
        anchored = [point for point in anchor_points.get(path, [])
                    if entry.start_line <= point["start_line"] <= entry.end_line]
        target = exact_target and path == scope
        reasons = (["target_path"] if target else []) + (["symbol_definition"] if points else [])
        if lexical:
            reasons.append("lexical_match")
        reasons.extend(sorted(related.get(path, ())))
        focus = min((point["start_line"] for point in (points or (anchored if not lexical else []))), default=None)
        score = lexical + min(4.0, max(0.0, -rank)) + 24 * bool(points)
        score += 6 * ("declared_anchor" in reasons) + 4 * ("direct_import" in reasons)
        score += 3 * bool(anchored) + 2 * (scope_parent != "." and path.startswith(scope_parent + "/"))
        if scope and not exact_target and (card_applies(path, scope) or path.startswith(scope + "/")):
            score += 5
        if not target and not test_task and is_test_path(path):
            score -= 5
        candidate = Candidate(entry, "target" if target else "retrieved", tuple(reasons), score, focus)
        retained = paths[path]
        previous = next((item for item in retained if (item.entry.start_line, item.entry.end_line)
                         == (entry.start_line, entry.end_line)), None)
        if previous is not None:
            if _key(previous) <= _key(candidate):
                return
            retained.remove(previous)
        retained.append(candidate)
        retained.sort(key=_key)
        del retained[_CHUNKS_PER_PATH:]

    for entry, rank in islice(store.candidates(fts_terms[:_TERM_LIMIT], query.lower(), window=_LEXICAL_WINDOW), _LEXICAL_WINDOW):
        consider(entry, rank)
    seeds = sorted(set(symbols) | set(related), key=lambda path: (
        not bool(symbols.get(path)), -_matches(path, terms),
        -len(related.get(path, ())), path))[:_SEED_PATH_LIMIT]
    if exact_target:
        seeds = [scope, *(path for path in seeds if path != scope)]
    for path in seeds:
        for entry in store.active_entries_for_path(path):
            consider(entry)
    target_chunks = paths.pop(scope, []) if exact_target else []
    # Return each path's strongest chunk before any second chunk. A later
    # pass in the renderer also clips overlaps against emitted line ranges.
    others = sorted((item[0] for item in paths.values() if item), key=_key)
    extras = sorted((item for items in paths.values() for item in items[1:]), key=_key)
    return rules, target_chunks, cards, others + extras
