"""Source-linked ranking and bounded context assembly, independent of transports."""

from __future__ import annotations

import heapq
import re
from dataclasses import replace
from pathlib import Path, PurePosixPath

from .compiler import Candidate, plan_candidates
from .model import Entry, KINDS, card_applies, is_card_path, normalize_scope
from .storage import IndexStore
from .symbolretrieval import plan_suggestions, plan_symbols, symbol_coverage, visible_source_lines

CONTEXT_STRATEGIES = ("symbolic", "adaptive", "governed", "search_only")
DEFAULT_CONTEXT_STRATEGY = CONTEXT_STRATEGIES[0]


def terms_for(query: str) -> list[str]:
    chunks = re.findall(r"[A-Za-z0-9_]+|[\u3400-\u9fff]+", query.lower())
    terms = []
    for chunk in chunks:
        if re.match(r"[\u3400-\u9fff]", chunk):
            terms.extend(chunk[i:i + 3] for i in range(max(1, len(chunk) - 2)))
        else:
            terms.append(chunk)
    return [term for term in dict.fromkeys(terms) if len(term) >= 3]


def short_terms_for(query: str) -> list[str]:
    """Sub-trigram tokens the FTS path cannot match; used for literal scoring.

    They boost ranking only and never add recall, keeping the trigram MATCH
    expression unchanged. A query made solely of short tokens still falls back
    to the literal substring path in storage.candidates().
    """
    chunks = re.findall(r"[A-Za-z0-9_]+|[\u3400-\u9fff]+", query.lower())
    return list(dict.fromkeys(chunk for chunk in chunks if len(chunk) < 3))


def _short_patterns(query: str) -> list[tuple[str, re.Pattern | None]]:
    patterns = []
    for term in short_terms_for(query):
        # Word boundaries keep short ASCII tokens ("ai") from boosting
        # incidental substrings ("said"); CJK has no boundaries.
        pattern = re.compile(r"\b" + re.escape(term) + r"\b") if term.isascii() else None
        patterns.append((term, pattern))
    return patterns


def _short_hit(term: str, pattern: re.Pattern | None, text: str) -> bool:
    return pattern.search(text) is not None if pattern is not None else term in text


def _validate_query(query: str, kind: str = "") -> None:
    if not query.strip():
        raise ValueError("Query cannot be empty")
    if kind and kind not in KINDS | {"code"}:
        raise ValueError("Invalid kind")


def _score(entry: Entry, rank: float, query: str, scope: str,
           short_patterns: list[tuple[str, re.Pattern | None]] = ()) -> float:
    query = query.lower()
    score = -rank
    for value, weight in ((entry.title, 5), (entry.summary, 3),
                          (entry.path, 3), (entry.content, 1)):
        if query in value.lower():
            score += weight
    for term, pattern in short_patterns:
        if _short_hit(term, pattern, entry.title.lower()):
            score += 2
        elif _short_hit(term, pattern, entry.summary.lower()):
            score += 1
        elif _short_hit(term, pattern, entry.content.lower()):
            score += 1
    if scope:
        parent = PurePosixPath(scope).parent.as_posix()
        path = entry.path.lower()
        if path == scope.lower() or (parent != "." and path.startswith(parent.lower() + "/")):
            score += 2
    return score


def _ranked_matches(store: IndexStore, query: str, scope: str, kind: str,
                    limit: int, include_drafts: bool, *, for_context: bool = False,
                    include_context_rules: bool = False) -> list[Entry]:
    if limit <= 0:
        return []
    short_patterns = _short_patterns(query)

    def eligible():
        for entry, rank in store.candidates(terms_for(query), query.lower(),
                                            kind=kind, include_drafts=include_drafts):
            # Scoped governance applies only to authored knowledge cards. Ordinary
            # documentation is source material, not a rule scoped to itself.
            if is_card_path(entry.path) and (scope or for_context) and not card_applies(scope, entry.scope):
                continue
            if for_context and entry.kind == "rule" and not include_context_rules:
                continue
            yield replace(entry, score=_score(entry, rank, query, scope, short_patterns))

    # Evaluate every eligible candidate, but retain only the bounded top-N.
    return heapq.nsmallest(limit, eligible(), key=lambda entry: (-entry.score, entry.path, entry.start_line))


def search(root: Path, query: str, *, scope: str = "", kind: str = "", limit: int = 8,
           include_drafts: bool = False) -> list[Entry]:
    _validate_query(query, kind)
    scope = normalize_scope(scope)
    with IndexStore(root.resolve()) as store, store.snapshot():
        return _ranked_matches(store, query, scope, kind, limit, include_drafts)


def _line_relevance(line: str, query: str, terms: list[str]) -> tuple[int, int]:
    lowered = line.lower()
    return int(query.lower() in lowered), sum(term in lowered for term in terms)


def _clip_line(line: str, capacity: int, query: str, terms: list[str]) -> str:
    """Clip a long source line around its matching text, not just its prefix."""
    if len(line) <= capacity:
        return line
    if capacity < 8:
        return ""
    lowered = line.lower()
    needle = next((value for value in (query.lower(), *terms) if value in lowered), "")
    position = lowered.find(needle) if needle else 0
    usable = capacity - 2
    start = min(max(0, position - usable // 3), len(line) - usable)
    end = start + usable
    return ("…" if start else "") + line[start:end] + ("…" if end < len(line) else "")


def _section(entry: Entry, query: str, terms: list[str], capacity: int, *,
             focus_line: int | None = None, forced_excerpt: bool = False,
             review_required: bool = False) -> tuple[str, dict]:
    """Return a section that fits, with a citation to exactly the displayed lines."""
    if capacity < 60:
        return "", {}
    lines = entry.content.split("\n") if entry.content else []

    def render(first: int, last: int, body: str, *, excerpt: bool,
               compact: bool = False, clipped: bool = False) -> tuple[str, dict]:
        title = entry.title if not compact else entry.title[:120]
        start = entry.start_line + first
        end = entry.start_line + last
        summary = "" if compact else f"Summary: {entry.summary}\n"
        review = "Review: indexed knowledge evidence requires review.\n" if review_required else ""
        prefix = (f"## {title} [{entry.kind}]\n"
                f"Source: {entry.path}:{start}-{end}\n"
                f"Status: {entry.status}\n{review}{summary}\n")
        text = prefix + body + ("\n[excerpt]" if excerpt else "") + "\n\n"
        return text, {"start_line": start, "end_line": end, "excerpt": excerpt,
                      "character_clipped": clipped, "body_start": len(prefix), "body_end": len(prefix) + len(body)}

    if not lines:
        section = render(0, max(0, entry.end_line - entry.start_line), "", excerpt=False)
        return section if len(section[0]) <= capacity else ("", {})
    complete = render(0, len(lines) - 1, "\n".join(lines), excerpt=forced_excerpt)
    if len(complete[0]) <= capacity:
        return complete

    # Prefer the actual query-hit line, regardless of its position in the
    # original chunk. Ties retain the earlier location for reproducible packs.
    focus = (focus_line - entry.start_line if focus_line is not None and 0 <= focus_line - entry.start_line < len(lines)
             else max(range(len(lines)), key=lambda index: (_line_relevance(lines[index], query, terms), -index)))
    if is_card_path(entry.path) and entry.start_line == 1 and lines[0].strip() == "---":
        # A clipped metadata-only card must still carry its actual guidance,
        # not just an unrelated front-matter delimiter or status field.
        focus = next((i for i, line in enumerate(lines) if line.partition(":")[0].strip() == "summary"), focus)
    compact = False
    first = last = focus
    body = lines[focus]
    section = render(first, last, body, excerpt=True)
    if len(section[0]) > capacity:
        compact = True
        section = render(first, last, body, excerpt=True, compact=True)
    if len(section[0]) > capacity:
        room = capacity - len(render(first, last, "", excerpt=True, compact=compact)[0])
        body = _clip_line(body, room, query, terms)
        if not body:
            return "", {}
        section = render(first, last, body, excerpt=True, compact=compact, clipped=True)
        return section if len(section[0]) <= capacity else ("", {})

    # Expand around the hit while retaining a contiguous, truthful line range.
    # Try both directions; one unusually long adjacent line must not hide the
    # context on the other side of the match.
    while first > 0 or last + 1 < len(lines):
        candidates = []
        if first > 0:
            candidates.append((first - 1, last))
        if last + 1 < len(lines):
            candidates.append((first, last + 1))
        expanded = False
        for new_first, new_last in candidates:
            clipped = render(new_first, new_last, "\n".join(lines[new_first:new_last + 1]),
                             excerpt=True, compact=compact)
            if len(clipped[0]) <= capacity:
                first, last, section = new_first, new_last, clipped
                expanded = True
                break
        if not expanded:
            break
    return section


def _unseen(candidate: Candidate, covered: list[tuple[int, int]], query: str,
            terms: list[str]) -> tuple[Entry | None, bool]:
    """Choose a contiguous unseen range; never pretend overlapping lines are new evidence."""
    entry = candidate.entry
    lines = entry.content.split("\n") if entry.content else []
    if not covered or not lines:
        return entry, False
    first, last = entry.start_line, entry.start_line + len(lines) - 1
    ranges = [(first, last)]
    for used_first, used_last in covered:
        remaining = []
        for a, b in ranges:
            if used_last < a or used_first > b:
                remaining.append((a, b))
            else:
                if a < used_first:
                    remaining.append((a, used_first - 1))
                if used_last < b:
                    remaining.append((used_last + 1, b))
        ranges = remaining
    if not ranges:
        return None, True
    a, b = max(ranges, key=lambda span: (
        candidate.focus_line is not None and span[0] <= candidate.focus_line <= span[1],
        max(_line_relevance(line, query, terms) for line in lines[span[0] - first:span[1] - first + 1]),
        span[1] - span[0], -span[0]))
    if (a, b) == (first, last):
        return entry, False
    return replace(entry, start_line=a, end_line=b, content="\n".join(lines[a - first:b - first + 1])), True


def _assemble_adaptive(store: IndexStore, query: str, scope: str, budget: int, limit: int,
                       trace: bool, usage_out: list[str] | None, *, strategy: str = "adaptive") -> dict:
    terms = terms_for(query)
    rules, target, cards, sources = plan_candidates(store, query, scope, terms + short_terms_for(query), terms, limit)
    focused, requests, requested_symbols = plan_symbols(store, query, scope) if strategy == "symbolic" else ([], [], [])
    strong = [item for item in focused if "lexical_name_match" not in item.reasons]
    weak = [item for item in focused if "lexical_name_match" in item.reasons]
    suggested, suggestions, suggested_symbols = (plan_suggestions(store, query, scope, target + sources, cards, requested_symbols,
                                                                  [item.symbol for item in strong])
                                                 if strategy == "symbolic" else ([], [], []))
    focused = strong + suggested + weak
    pinned = [item for item in rules if item.entry.pinned]
    # Plain-text task_context must disclose omitted fixed bindings too. Keep
    # room even if the task heading itself consumes the entire pack.
    notice = "Warning: omitted pinned rules: {}.\n"
    notice_capacity = len(notice.format(len(pinned))) + 1 if pinned else 0
    render_budget = budget - notice_capacity
    heading = f"# Relevant project context\nTask: {query}\nScope: {scope or 'project'}\n\n"
    output = heading[:render_budget]
    capacity = max(0, render_budget - len(output))
    slots = min(max(0, limit), max(1, capacity // 240))
    # One strong chunk per path precedes follow-up chunks. Keep rule order, but
    # reserve room for requested code when the budget can fit multiple sections.
    unique = []
    extras = list(target[1:])
    seen = set()
    for item in sources:
        if item.entry.path in seen:
            extras.append(item)
        else:
            unique.append(item)
            seen.add(item.entry.path)
    nonrules = list(target[:1])
    if focused:
        # Give separately requested declarations independent slots, even when
        # they share a file. Do not confuse a nearby chunk with a definition.
        explicit = strong
        preferred = next((item for item in focused if item.entry.path == scope), None)
        if preferred is not None:
            extras = list(target) + [item for item in extras if item not in target]
            nonrules = [preferred]
        elif not nonrules:
            preferred = focused[0]
            nonrules = [preferred]
        remaining_focus = [item for item in explicit if item is not preferred]
        primary_paths = {item.entry.path for item in nonrules + remaining_focus}
        suggestions_by_path: dict[str, Candidate] = {}
        for item in suggested + weak:
            if item is not preferred:
                suggestions_by_path.setdefault(item.entry.path, item)
        distinct = []
        used_suggestions = set()
        for item in unique:
            path = item.entry.path
            if path in primary_paths:
                extras.append(item)
                continue
            # Replace a path's generic chunk with its likely declaration, but
            # retain the adaptive path order. Weak suggestions must not push an
            # unrelated set of useful files out of the diversity pass.
            alternative = suggestions_by_path.get(path)
            if alternative is not None:
                distinct.append(alternative)
                used_suggestions.add(id(alternative))
                extras.append(item)
            else:
                distinct.append(item)
            primary_paths.add(path)
        for item in suggested + weak:
            if item.entry.path not in primary_paths:
                distinct.append(item)
                used_suggestions.add(id(item))
                primary_paths.add(item.entry.path)
        # A declared anchor with a genuinely new lexical cue may precede a
        # generic path. Only one such promotion is needed to preserve diversity.
        anchored = next((item for item in distinct if "novel_identifier_match" in item.reasons), None)
        if anchored is not None:
            distinct.remove(anchored)
            distinct.insert(0, anchored)
        secondary = [item for item in suggested + weak if item is not preferred and id(item) not in used_suggestions]
        for index in range(max(len(remaining_focus), len(cards), len(distinct), 2)):
            for group in (remaining_focus, cards):
                if index < len(group):
                    nonrules.append(group[index])
            # A secondary suggested declaration receives a slot only after
            # the first diverse source and up to two knowledge candidates.
            if index == 1 and secondary:
                nonrules.append(secondary[0])
                extras.extend(secondary[1:])
            if index < len(distinct):
                nonrules.append(distinct[index])
    else:
        source_first = not target and unique and (not cards or unique[0].score >= cards[0].score)
        for index in range(max(len(cards), len(unique))):
            for group in ((unique, cards) if source_first else (cards, unique)):
                if index < len(group):
                    nonrules.append(group[index])
    ordinary = [item for item in rules if not item.entry.pinned]
    reserve = min(len(nonrules), max(1, slots // 2)) if slots > 1 and nonrules else 0
    selected_rules = pinned[:slots] + ordinary[:max(0, slots - len(pinned) - reserve)]
    ordered = selected_rules + nonrules + extras
    planned = ordered[:slots]
    # Alternatives can use space left by short sections or unrenderable ones;
    # unselected ordinary rules do not return later and crowd out source code.
    alternatives = ordered[slots:]
    weights = {"governance": 0.85, "target": 1.4, "knowledge": 1.05, "retrieved": 1.0}

    def weight(item: Candidate) -> float:
        return 1.8 if item.symbol is not None else weights[item.role]

    section_count = 0
    sections: list[dict] = []
    covered: dict[str, list[tuple[int, int]]] = {}
    omitted_pins = {item.entry.path for item in pinned}
    review_cards = {row["card_path"] for row in store.anchor_rows()
                    if row["state"] != "ok" or row["review_pending"]}

    def emit(item: Candidate, cap: int) -> None:
        nonlocal output, section_count
        entry, trimmed = _unseen(item, covered.get(item.entry.path, []), query, terms)
        if entry is None or not entry.content.strip():
            return
        review = entry.path in review_cards
        bounded_symbol = item.symbol is not None and (not item.symbol.declaration_start_line
                                                       or entry.start_line > item.symbol.declaration_start_line
                                                       or entry.end_line < item.symbol.end_line)
        section, detail = _section(entry, query, terms, cap, focus_line=item.focus_line, forced_excerpt=trimmed or bounded_symbol,
                                   review_required=review)
        if not section or detail["body_start"] == detail["body_end"]:
            return
        offset = len(output)
        output += section
        section_count += 1
        covered.setdefault(entry.path, []).append((detail["start_line"], detail["end_line"]))
        omitted_pins.discard(entry.path)
        if trace:
            sections.append({**detail, "path": entry.path, "kind": entry.kind, "status": entry.status,
                             "role": item.role, "selection_reasons": list(item.reasons),
                             "review_required": review,
                             "rank": section_count, "source_sha256": store.file_digest(entry.path),
                             "text_start": offset, "text_end": len(output),
                             "body_start": offset + detail["body_start"], "body_end": offset + detail["body_end"]})
            if item.symbol is not None:
                sections[-1]["focused_symbol"] = {"qualified_name": item.symbol.qualified_name,
                                                   "start_line": item.symbol.start_line, "end_line": item.symbol.end_line,
                                                   "declaration_start_line": item.symbol.declaration_start_line}
        if usage_out is not None and is_card_path(entry.path):
            usage_out.append(entry.path)

    for index, item in enumerate(planned):
        remaining = render_budget - len(output)
        weight_left = sum(weight(x) for x in planned[index:])
        share = int(remaining * weight(item) / weight_left)
        emit(item, min(remaining, max(120, share)))
    for item in alternatives:
        if section_count >= limit or render_budget - len(output) < 120:
            break
        emit(item, render_budget - len(output))
    text = (output[:-1] if output.endswith("\n\n") else output)[:render_budget]
    for item in sections:
        for key in ("text_end", "body_start", "body_end"):
            item[key] = min(item[key], len(text))
    if omitted_pins:
        # If the heading filled the budget, retain a separator without
        # exceeding the hard limit.
        text += ("" if text.endswith("\n") else "\n") + notice.format(len(omitted_pins))
        text = text[:budget]
    result = {"text": text, "sections": sections, "budget": budget, "limit": limit, "strategy": strategy}
    if trace:
        result["compiler"] = {"version": 3 if strategy == "symbolic" else 2,
                              "unique_candidate_paths": len({item.entry.path for item in rules + target + cards + sources + focused}),
                              "emitted_paths": len(covered), "omitted_pinned_rules": sorted(omitted_pins),
                              "selected_target": bool(target and target[0].entry.path in covered),
                              "planned_slots": slots}
        if strategy == "symbolic":
            full, partial = visible_source_lines(store, text, sections)
            result["symbol_requests"] = requests
            result["symbol_suggestions"] = suggestions
            result["symbol_evidence"] = [{**symbol_coverage(symbol, full, partial), "nomination": nomination}
                                         for nomination, group in (("query_mention", requested_symbols),
                                                                    ("lexical_suggestion", suggested_symbols))
                                         for symbol in group]
    return result


def assemble_context(store: IndexStore, query: str, *, scope: str = "", budget: int = 6000, limit: int = 8,
                     strategy: str = DEFAULT_CONTEXT_STRATEGY, trace: bool = True,
                     usage_out: list[str] | None = None) -> dict:
    """Render from a caller-owned read snapshot; capture only emitted sections."""
    _validate_query(query)
    if budget < 200:
        raise ValueError("budget must be at least 200 characters")
    scope = normalize_scope(scope)
    terms = terms_for(query)
    if strategy not in CONTEXT_STRATEGIES:
        raise ValueError("Unknown context strategy")
    if strategy in {"adaptive", "symbolic"}:
        return _assemble_adaptive(store, query, scope, budget, limit, trace, usage_out, strategy=strategy)
    rules = ([entry for entry in store.active_rules() if card_applies(scope, entry.scope)]
             if strategy == "governed" else [])
    matches = _ranked_matches(store, query, scope, "", max(0, limit) * 3, False, for_context=True,
                              include_context_rules=strategy == "search_only")
    rules.sort(key=lambda entry: (
        not entry.pinned,
        -sum(term in (entry.title + " " + entry.summary + " " + entry.content).lower() for term in terms),
        -len(entry.scope.replace("*", "")), entry.path,
    ))
    rule_cap = min(3, max(1, limit // 2)) if limit > 0 else 0
    # Pinned rules are fixed bindings: they lead the pack and bypass the
    # ordinary rule cap, while the total limit and budget still apply.
    pinned = [entry for entry in rules if entry.pinned]
    rules = pinned + [entry for entry in rules if not entry.pinned][:rule_cap]
    heading = f"# Relevant project context\nTask: {query}\nScope: {scope or 'project'}\n\n"
    output = heading[:budget]
    rule_end = len(output) + int((budget - len(output)) * 0.45) if rules and matches else budget
    count = 0
    sections = []
    for entry in rules + matches:
        if count >= limit:
            break
        cap = rule_end if strategy == "governed" and entry.kind == "rule" and matches else budget
        section, detail = _section(entry, query, terms, cap - len(output))
        if not section:
            continue
        offset = len(output)
        output += section
        count += 1
        if trace:
            sections.append({**detail, "path": entry.path, "kind": entry.kind, "status": entry.status,
                             "role": "governance" if strategy == "governed" and entry.kind == "rule" else "retrieved",
                             "rank": count, "source_sha256": store.file_digest(entry.path),
                             "text_start": offset, "text_end": len(output),
                             "body_start": offset + detail["body_start"], "body_end": offset + detail["body_end"]})
        if usage_out is not None and is_card_path(entry.path):
            usage_out.append(entry.path)
    text = (output[:-1] if output.endswith("\n\n") else output)[:budget]
    for item in sections:
        item["text_end"] = min(item["text_end"], len(text))
        item["body_start"] = min(item["body_start"], len(text))
        item["body_end"] = min(item["body_end"], len(text))
    return {"text": text, "sections": sections, "budget": budget, "limit": limit, "strategy": strategy}


def context_details(root: Path, query: str, *, scope: str = "", budget: int = 6000, limit: int = 8,
                    strategy: str = DEFAULT_CONTEXT_STRATEGY) -> dict:
    with IndexStore(root.resolve()) as store, store.snapshot():
        result = assemble_context(store, query, scope=scope, budget=budget, limit=limit, strategy=strategy)
        result["index_revision"] = store.source_revision()
        return result


def context(root: Path, query: str, *, scope: str = "", budget: int = 6000, limit: int = 8,
            usage_out: list[str] | None = None, strategy: str = DEFAULT_CONTEXT_STRATEGY) -> str:
    with IndexStore(root.resolve()) as store, store.snapshot():
        return assemble_context(store, query, scope=scope, budget=budget, limit=limit, trace=False,
                                usage_out=usage_out, strategy=strategy)["text"]
