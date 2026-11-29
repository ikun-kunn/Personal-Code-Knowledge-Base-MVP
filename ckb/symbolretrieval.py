"""Lexical symbol resolution, indexed excerpt reconstruction and actual coverage."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict

from .compiler import Candidate
from .model import Entry, is_test_path
from .storage import IndexStore
from .structure import Symbol


_MENTION_LIMIT = 48
_MATCH_LIMIT = 16
_SYMBOL_LIMIT = 24
_SPAN_LIMIT = 256
_SUGGESTION_PATH_LIMIT = 12
_SUGGESTION_LIMIT = 4
_IDENTIFIER = r"(?:[^\W\d]|[$])[\w$]*"
_MENTION = re.compile(_IDENTIFIER + r"(?:(?:\.|::)" + _IDENTIFIER + r")*")


def _identity(symbol: Symbol) -> tuple:
    return (symbol.path, symbol.qualified_name, symbol.start_line, symbol.end_line, symbol.kind)


def indexed_lines(store: IndexStore, path: str, start: int, end: int) -> dict[int, str]:
    """Reconstruct only mutually consistent indexed lines, never read live files."""
    lines: dict[int, str] = {}
    conflicts: set[int] = set()
    for entry in store.active_entries_for_range(path, start, end):
        body = entry.content.split("\n")
        if len(body) != entry.end_line - entry.start_line + 1:
            continue
        first, last = max(start, entry.start_line), min(end, entry.end_line)
        for number in range(first, last + 1):
            value = body[number - entry.start_line]
            if number in lines and lines[number] != value:
                conflicts.add(number)
            else:
                lines[number] = value
    for number in conflicts:
        lines.pop(number, None)
    return lines


def _symbol_candidate(store: IndexStore, symbol: Symbol, scope: str, reason: str, score: float) -> Candidate | None:
    first = symbol.declaration_start_line or symbol.start_line
    last = min(symbol.end_line, max(first + _SPAN_LIMIT - 1, symbol.start_line))
    # Keep the reconstruction bounded even for very long decorator spans.
    if last - first + 1 > _SPAN_LIMIT:
        first = symbol.start_line
        last = min(symbol.end_line, first + _SPAN_LIMIT - 1)
    lines = indexed_lines(store, symbol.path, first, last)
    contiguous = []
    for number in range(first, last + 1):
        if number not in lines:
            break
        contiguous.append(lines[number])
    if not contiguous or not contiguous[0].strip():
        return None
    entry = Entry(symbol.path, "code", "active", f"Symbol {symbol.qualified_name} ({symbol.kind})", "", symbol.path,
                  "\n".join(contiguous), first, first + len(contiguous) - 1)
    target = scope == symbol.path
    return Candidate(entry, "target" if target else "retrieved",
                     (("target_path",) if target else ()) + ("symbol_definition", reason), score, symbol.start_line, symbol)


def plan_symbols(store: IndexStore, query: str, scope: str) -> tuple[list[Candidate], list[dict], list[Symbol]]:
    """Use exact qualified lexical mentions without falling back to other owners' leaves.

    Ambiguous names remain explicit candidates, not proven runtime resolutions.
    A concrete target path can prioritize matching declarations within that file.
    """
    tokens = list(dict.fromkeys(match.group().replace("::", ".") for match in _MENTION.finditer(query)))[:_MENTION_LIMIT]
    requested: list[dict] = []
    seeds: list[tuple[float, int, Symbol, str, dict]] = []
    for order, token in enumerate(tokens):
        if len(token) < 2 and query.strip() != token:
            continue
        qualified = "." in token
        explicit = (qualified or query.strip() == token or f"`{token}`" in query or "_" in token or "$" in token
                    or bool(re.search(r"[a-z0-9][A-Z]", token)))
        matches = store.lookup_symbols(token, qualified=qualified, preferred_path=scope, limit=_MATCH_LIMIT + 1)
        exact_case = bool(matches)
        if not matches and explicit:
            matches = store.lookup_symbols(token, qualified=qualified, preferred_path=scope,
                                           case_sensitive=False, limit=_MATCH_LIMIT + 1)
        if not matches:
            if qualified:
                requested.append({"mention": token, "status": "not_found", "matched_at_least": 0,
                                  "truncated": False, "selected": []})
            continue
        truncated = len(matches) > _MATCH_LIMIT
        matched_count = len(matches)
        matches = matches[:_MATCH_LIMIT]
        if not explicit and scope and not is_test_path(scope) and not re.search(r"\b(?:test|tests|pytest|unittest)\b", query.lower()):
            matches = [symbol for symbol in matches if not is_test_path(symbol.path)]
        if not matches:
            continue
        scoped = [symbol for symbol in matches if scope and symbol.path == scope]
        eligible = scoped or matches
        status = ("scope_preferred" if len(scoped) == 1 and matched_count > 1
                  else "ambiguous" if len(eligible) > 1 or matched_count > 1 else "unique_lexical")
        request = {"mention": token, "status": status, "matched_at_least": matched_count,
                   "truncated": truncated, "case_sensitive_match": exact_case,
                   "strength": "explicit_lexical" if explicit else "plain_word", "selected": []}
        requested.append(request)
        for symbol in eligible[:2]:
            score = 40 + 24 * qualified + 20 * (symbol.path == scope) + 12 * (status != "ambiguous") + 5 * exact_case
            if symbol.kind in {"variable", "field"} and not qualified:
                score -= 12
            reason = ("lexical_name_match" if not explicit else "qualified_symbol" if qualified else
                      "exact_name_symbol" if exact_case else "case_insensitive_symbol")
            seeds.append((score, order, symbol, reason, request))
    seeds.sort(key=lambda seed: (-seed[0], seed[1], _identity(seed[2])))
    candidates: list[Candidate] = []
    symbols: dict[tuple, Symbol] = {}
    for score, _, symbol, reason, request in seeds:
        key = _identity(symbol)
        if key not in symbols and len(symbols) >= _SYMBOL_LIMIT:
            continue
        if key not in symbols:
            symbols[key] = symbol
            candidate = _symbol_candidate(store, symbol, scope, reason, score)
            if candidate is not None:
                candidates.append(candidate)
        request["selected"].append({"path": symbol.path, "qualified_name": symbol.qualified_name,
                                    "start_line": symbol.start_line})
    return candidates, requested, list(symbols.values())


def _parts(value: str) -> set[str]:
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", value)
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", words)
    result = set()
    for word in re.findall(r"[A-Za-z0-9]+|[\u3400-\u9fff]+", words.lower()):
        if len(word) >= 3:
            # A deliberately small lexical plural equivalence, not semantic
            # or language-model inference.
            result.add(word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word)
    return result


def plan_suggestions(store: IndexStore, query: str, scope: str, sources: list[Candidate],
                     cards: list[Candidate], already: list[Symbol], explicit: list[Symbol]) -> tuple[list[Candidate], list[dict], list[Symbol]]:
    """Suggest bounded identifiers in relevant files, distinct from exact user mentions."""
    tokens = [match.group().replace("::", ".") for match in _MENTION.finditer(query)][:_MENTION_LIMIT]
    # Qualified requests never degrade into a search for unrelated owners' leaf
    # methods. Only independently written plain words seed suggestions.
    words = set().union(*(_parts(token) for token in tokens if "." not in token))
    if not words:
        return [], [], []
    used_words = set().union(*(_parts(symbol.name) for symbol in explicit))
    seen = {_identity(symbol) for symbol in already}
    anchor_cards = {candidate.entry.path for candidate in cards[:4]}
    anchors = {(row["target_path"], row["symbol"]) for row in store.card_evidence_rows()
               if row["card_path"] in anchor_cards and row["relation"] == "anchor" and row["symbol"]}
    target_paths = [scope] if scope and store.file_digest(scope) is not None else []
    paths = list(dict.fromkeys([*target_paths, *(path for path, _ in sorted(anchors)),
                               *(item.entry.path for item in sources)]))[:_SUGGESTION_PATH_LIMIT]
    test_intent = is_test_path(scope) or bool(words & {"test", "pytest", "unittest"})
    ranked = []
    for path in paths:
        if scope and not test_intent and is_test_path(path):
            continue
        for symbol in store.symbols_for_path(path):
            if _identity(symbol) in seen or symbol.kind in {"variable", "field"}:
                continue
            shared = _parts(symbol.name) & words
            new = shared - used_words
            anchored = (path, symbol.qualified_name) in anchors
            if not shared or (not new and not anchored):
                continue
            score = 10 * len(shared) + 5 * len(new) + 8 * (path == scope) + 6 * anchored
            if is_test_path(path) and not is_test_path(scope):
                score -= 5
            ranked.append((score, symbol, shared, new, anchored))
    ranked.sort(key=lambda item: (-item[0], _identity(item[1])))
    reranked = []
    for score, symbol, shared, new, anchored in ranked[:64]:
        preview = indexed_lines(store, symbol.path, symbol.start_line, min(symbol.end_line, symbol.start_line + 63))
        body_words = _parts("\n".join(preview[number] for number in sorted(preview)))
        score += 3 * len(words & body_words) + 2 * (not symbol.name.startswith("_"))
        reranked.append((score, symbol, shared, new, anchored))
    reranked.sort(key=lambda item: (-item[0], _identity(item[1])))
    candidates, suggestions, symbols = [], [], []
    per_path: dict[str, int] = defaultdict(int)
    for score, symbol, shared, new, anchored in reranked:
        if len(candidates) >= _SUGGESTION_LIMIT:
            break
        if per_path[symbol.path] >= 2 or _identity(symbol) in seen:
            continue
        candidate = _symbol_candidate(store, symbol, scope, "lexical_symbol_suggestion", score)
        if candidate is None:
            continue
        if anchored:
            reasons = candidate.reasons + ("declared_symbol_anchor",) + (("novel_identifier_match",) if new else ())
            candidate = Candidate(candidate.entry, candidate.role, reasons,
                                  candidate.score, candidate.focus_line, symbol)
        per_path[symbol.path] += 1
        seen.add(_identity(symbol))
        candidates.append(candidate)
        symbols.append(symbol)
        suggestions.append({"path": symbol.path, "qualified_name": symbol.qualified_name,
                            "start_line": symbol.start_line, "matched_identifier_parts": sorted(shared),
                            "new_identifier_parts": sorted(new),
                            "declared_anchor": anchored})
    return candidates, suggestions, symbols


def visible_source_lines(store: IndexStore, text: str, sections: list[dict]) -> tuple[dict, dict]:
    """Derive exact full/partial line visibility from rendered bodies, not candidate metadata."""
    full: dict[str, dict[int, int]] = defaultdict(dict)
    partial: dict[str, dict[int, int]] = defaultdict(dict)
    for item in sections:
        if item["kind"] != "code" or item["body_start"] >= item["body_end"]:
            continue
        path, rank = item["path"], item["rank"]
        start, end = item["start_line"], item["end_line"]
        body = text[item["body_start"]:item["body_end"]].split("\n")
        originals = indexed_lines(store, path, start, end)
        for index, line in enumerate(body):
            number = start + index
            if number > end:
                break
            # A clipped line is not a complete declaration even if its citation
            # covers the declaration line. Exact equality also catches final
            # rendering whitespace trimming and incomplete indexed chunks.
            if not item["character_clipped"] and number in originals and line == originals[number]:
                full[path][number] = min(rank, full[path].get(number, rank))
            elif line and number in originals:
                partial[path][number] = min(rank, partial[path].get(number, rank))
    return full, partial


def _ranges(numbers: list[int]) -> list[list[int]]:
    ranges: list[list[int]] = []
    for number in sorted(numbers):
        if ranges and number == ranges[-1][1] + 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return ranges


def symbol_coverage(symbol: Symbol, full: dict, partial: dict) -> dict:
    """Measure actual visible lines within one indexed lexical declaration span."""
    first = symbol.declaration_start_line or symbol.start_line
    span_available = bool(symbol.declaration_start_line)
    covered = {line: rank for line, rank in full.get(symbol.path, {}).items()
               if first <= line <= symbol.end_line}
    clipped = {line: rank for line, rank in partial.get(symbol.path, {}).items()
               if first <= line <= symbol.end_line and line not in covered}
    length = symbol.end_line - first + 1
    entry_hit = symbol.start_line in covered
    complete = span_available and len(covered) == length
    status = ("complete" if complete else "entry_line" if entry_hit else
              "declaration_prefix" if covered and max(covered) < symbol.start_line else
              "partial_declaration" if covered and min(covered) < symbol.start_line else
              "body_only" if covered else "partial_line" if clipped else "absent")
    return {**asdict(symbol), "status": status, "entry_line_hit": entry_hit, "complete": complete,
            "declaration_span_available": span_available,
            "covered_lines": len(covered), "total_lines": length if span_available else None,
            "line_coverage": len(covered) / length if span_available else None,
            "covered_ranges": _ranges(list(covered)), "partial_ranges": _ranges(list(clipped)),
            "entry_rank": covered.get(symbol.start_line), "section_ranks": sorted(set(covered.values()) | set(clipped.values()))}
