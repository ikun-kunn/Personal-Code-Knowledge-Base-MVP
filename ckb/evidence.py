"""Evidence-linked knowledge graph and bounded reverse knowledge impact.

Declared relationships, indexed lexical locations and static test candidates
are different evidence types. A declared test is not proof it was executed.
All graph data comes from one SQLite read snapshot after an optional refresh.
"""

from __future__ import annotations

import json
from collections import defaultdict, deque
from dataclasses import asdict
from pathlib import Path

from .graph import DependencyView, POSSIBLE_RESOLUTIONS
from .impact import _shortest_chains
from .indexer import index
from .model import card_applies, is_card_path, is_test_path, normalize_scope
from .storage import IndexStore


_EDGE_LIMIT = 500
_STATIC_TARGET_LIMIT = 5
_STATIC_DEPTH = 2


def _catalog(store: IndexStore, include_inactive: bool = False):
    cards = {entry.path: entry for entry in store.card_entries() if is_card_path(entry.path)}
    eligible = {path: card for path, card in cards.items() if include_inactive or card.status == "active"}
    links = [row for row in store.card_evidence_rows() if row["card_path"] in eligible]
    states = {(row["card_path"], row["anchor_path"], row["symbol"]): row
              for row in store.anchor_rows()}
    return cards, eligible, links, states


def _declared_edge(link: dict, states: dict) -> dict:
    key = (link["card_path"], link["target_path"], link["symbol"])
    state = states.get(key, {}) if link["relation"] != "rule_check" else {}
    test_kind = (json.loads(link["detail"]).get("test_kind", "regression_reference")
                 if link["relation"] == "test" and link["detail"] else "regression_reference")
    return {"card_path": link["card_path"], "target_path": link["target_path"], "symbol": link["symbol"],
            "relation": link["relation"], "source_line": link["source_line"], "confidence": "declared",
            "test_kind": test_kind if link["relation"] == "test" else "",
            "freshness": "not_applicable" if link["relation"] == "rule_check" else state.get("state", "unknown"),
            "reviewed_basis": state.get("basis", ""), "current_basis": state.get("current_basis", ""),
            "reviewed_fingerprint": state.get("sha256", ""),
            "current_fingerprint": state.get("current_sha256", ""),
            "review_pending": state.get("review_pending", False)}


def _affected(eligible: dict, links: list[dict], targets: list[tuple[str, str]], max_depth: int | None):
    """Follow only explicit reverse dependencies, not scope/similarity edges."""
    requested: dict[str, set[str]] = defaultdict(set)
    for path, symbol in targets:
        requested[path].add(symbol)
    reverse: dict[str, list[dict]] = defaultdict(list)
    reached: dict[str, tuple[int, list[dict]]] = {
        path: (0, []) for path, symbols in requested.items()
        if "" in symbols and is_card_path(path) and path in eligible
    }
    for link in links:
        relation, target, card = link["relation"], link["target_path"], link["card_path"]
        if relation == "depends_on":
            reverse[target].append(link)
        if relation not in {"anchor", "test", "depends_on"} or target not in requested:
            continue
        symbols = requested[target]
        if "" in symbols or not link["symbol"] or link["symbol"] in symbols:
            reached.setdefault(card, (1, [link]))
    queue = deque(sorted(reached, key=lambda path: (reached[path][0], path)))
    depth_limited = False
    while queue:
        target = queue.popleft()
        depth, chain = reached[target]
        for link in reverse.get(target, ()):
            card = link["card_path"]
            if card in reached:
                continue
            if max_depth is not None and depth >= max_depth:
                depth_limited = True
                continue
            reached[card] = (depth + 1, [*chain, link])
            queue.append(card)
    return reached, depth_limited


def _tests(links: list[dict], states: dict, selected: set[str]) -> list[dict]:
    return [{**_declared_edge(link, states), "verification": "declared_not_executed"}
            for link in links if link["card_path"] in selected and link["relation"] == "test"]


def knowledge_requirements(root: Path, paths: list[str]) -> dict:
    """Untruncated active evidence closure for a contract's observed paths.

    Scope applicability is additional context, not a declared dependency.
    Callers refresh the index first. Tests are declarations, never execution.
    """
    targets = sorted({normalize_scope(path) for path in paths} - {""})
    with IndexStore(root.resolve()) as store, store.snapshot():
        _, eligible, links, states = _catalog(store)
        reached, _ = _affected(eligible, links, [(path, "") for path in targets], None)
        applicable = {path for path, card in eligible.items()
                      if path in reached or any(card_applies(target, card.scope) for target in targets)}
        return {"affected_cards": sorted(reached), "applicable_cards": sorted(applicable),
                "declared_tests": _tests(links, states, applicable)}


def _cycles(links: list[dict], selected: set[str]) -> list[list[str]]:
    """Strongly connected declared dependencies in the bounded result."""
    adjacency = {path: [] for path in selected}
    reverse = {path: [] for path in selected}
    for link in links:
        a, b = link["card_path"], link["target_path"]
        if link["relation"] == "depends_on" and a in selected and b in selected:
            adjacency[a].append(b)
            reverse[b].append(a)
    visited: set[str] = set()
    order: list[str] = []

    def finish(path: str) -> None:
        if path in visited:
            return
        visited.add(path)
        for child in sorted(adjacency[path]):
            finish(child)
        order.append(path)

    for path in sorted(selected):
        finish(path)
    visited.clear()
    groups = []
    for path in reversed(order):
        if path in visited:
            continue
        group = []
        stack = [path]
        visited.add(path)
        while stack:
            node = stack.pop()
            group.append(node)
            for child in reverse[node]:
                if child not in visited:
                    visited.add(child)
                    stack.append(child)
        if len(group) > 1:
            groups.append(sorted(group))
    return sorted(groups)


def _candidate_tests(view: DependencyView, targets: list[tuple[str, str]], limit: int) -> dict:
    targets = sorted({(path, symbol) for path, symbol in targets if path in view.by_path})
    reverse: dict[str, list] = defaultdict(list)
    if targets:
        for edge in view.edges():
            if edge.target_path and (edge.resolution == "indexed_module" or edge.resolution in POSSIBLE_RESOLUTIONS):
                reverse[edge.target_path].append(edge)
    candidates = []
    depth_limited = False
    for path, symbol in targets[:_STATIC_TARGET_LIMIT]:
        exact, _ = _shortest_chains(path, reverse, symbol=symbol, max_depth=_STATIC_DEPTH, include_candidates=False)
        complete, limited = _shortest_chains(path, reverse, symbol=symbol, max_depth=_STATIC_DEPTH, include_candidates=True)
        depth_limited |= limited
        for test, chain in complete.items():
            if test == path or not is_test_path(test):
                continue
            trace = exact.get(test, chain)
            candidates.append({"path": test, "target_path": path, "target_symbol": symbol,
                               "confidence": "indexed_chain" if test in exact else "possible_chain",
                               "chain": [asdict(edge) for edge in trace],
                               "verification": "candidate_not_executed"})
    candidates.sort(key=lambda item: (len(item["chain"]), item["confidence"] != "indexed_chain",
                                      item["path"], item["target_path"], item["target_symbol"]))
    return {"items": candidates[:limit], "total": len(candidates), "target_count": len(targets),
            "target_limited": len(targets) > _STATIC_TARGET_LIMIT, "depth_limited": depth_limited,
            "result_limited": len(candidates) > limit, "advisory": True}


def knowledge_evidence(root: Path, path: str, *, symbol: str = "", depth: int = 3, limit: int = 40,
                       include_inactive: bool = False, include_static: bool = True,
                       refresh: bool = True) -> dict:
    """Explore declared knowledge dependencies for a file, symbol or card."""
    path = normalize_scope(path)
    if not path or any(ch in path for ch in "*?[]"):
        raise ValueError("Provide a concrete project-relative evidence target")
    if not isinstance(symbol, str) or len(symbol) > 200 or any(ch in symbol for ch in "\0\r\n:"):
        raise ValueError("Provide an exact lexical symbol name")
    symbol = symbol.strip()
    if symbol and is_card_path(path):
        raise ValueError("A knowledge card target cannot have a source symbol")
    if type(depth) is not int or not 1 <= depth <= 8 or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Evidence depth must be 1–8 and limit 1–200")
    if any(type(flag) is not bool for flag in (include_inactive, include_static, refresh)):
        raise ValueError("Evidence options must be boolean")
    root = root.resolve()
    refresh_report = index(root) if refresh else {"warnings": []}
    with IndexStore(root) as store, store.snapshot():
        cards, eligible, links, states = _catalog(store, include_inactive)
        reached, depth_limited = _affected(eligible, links, [(path, symbol)], depth)
        ordered = sorted(reached, key=lambda card: (reached[card][0], card))
        selected = set(ordered[:limit])
        view = DependencyView(store)
        indexed = store.indexed_paths()
        symbols: dict[tuple[str, str], list] = defaultdict(list)
        for definition in view.symbols():
            symbols[(definition.path, definition.qualified_name)].append(definition)
        affected = [{"path": card, "title": eligible[card].title, "kind": eligible[card].kind,
                     "status": eligible[card].status, "depth": reached[card][0],
                     "chain": [_declared_edge(link, states) for link in reached[card][1]]}
                    for card in ordered[:limit]]
        scoped = ([] if is_card_path(path) else [card for card in eligible.values() if card_applies(path, card.scope)])
        scoped.sort(key=lambda card: card.path)
        declared = _tests(links, states, selected)
        all_relevant_links = [link for link in links if link["card_path"] in selected]
        relevant_links = all_relevant_links[:_EDGE_LIMIT]
        static_targets = ([(path, symbol)] if not is_card_path(path) else
                          [(link["target_path"], link["symbol"]) for link in relevant_links if link["relation"] == "anchor"])
        candidate = (_candidate_tests(view, static_targets, limit) if include_static else
                     {"items": [], "total": 0, "advisory": True, "disabled": True})
        nodes: dict[str, dict] = {}
        edges: dict[tuple, dict] = {}
        edge_limited = len(all_relevant_links) > _EDGE_LIMIT

        def edge(source: str, target: str, relation: str, **data) -> None:
            nonlocal edge_limited
            key = (source, target, relation, data.get("source_line", 0), data.get("confidence", ""))
            if key in edges:
                return
            if len(edges) >= _EDGE_LIMIT:
                edge_limited = True
                return
            edges[key] = {"source": source, "target": target, "relation": relation, **data}

        def ref_node(file: str, name: str = "") -> str:
            kind = "symbol" if name else "card" if is_card_path(file) else "file"
            ident = f"{kind}:{file}" + (f":{name}" if name else "")
            if ident in nodes:
                return ident
            data = {"id": ident, "kind": kind, "path": file, "symbol": name}
            if kind == "card":
                card = cards.get(file)
                data.update({"state": "indexed" if card else "unindexed", "title": card.title if card else file,
                             "card_kind": card.kind if card else "", "status": card.status if card else "unknown"})
            elif kind == "symbol":
                definitions = symbols.get((file, name), [])
                module = view.by_path.get(file)
                state = ("resolved" if len(definitions) == 1 else "ambiguous" if len(definitions) > 1 else
                         "unindexed" if file not in indexed else "unavailable" if module is None or
                         module.parse_error or not getattr(module, "parser_available", True) else "missing_symbol")
                data.update({"state": state, "definitions": [asdict(item) for item in definitions]})
            else:
                module = view.by_path.get(file)
                data.update({"state": "indexed" if file in indexed else "unindexed",
                             "language": module.language if module else "", "test_candidate": is_test_path(file)})
            nodes[ident] = data
            if kind == "symbol":
                parent = ref_node(file)
                # Only a unique indexed definition earns indexed confidence.
                definition = data["definitions"][0] if data["state"] == "resolved" else None
                edge(parent, ident, "symbol_location", confidence="indexed" if definition else "unresolved",
                     source_path=file, source_line=definition["start_line"] if definition else None,
                     state=data["state"])
            return ident

        root_id = ref_node(path, symbol)
        for card in ordered[:limit]:
            ref_node(card)
        issues = []
        for link in relevant_links:
            fact = _declared_edge(link, states)
            source = ref_node(link["card_path"])
            if link["relation"] == "rule_check":
                target = "rule_check:" + link["card_path"]
                nodes[target] = {"id": target, "kind": "rule_check", "path": link["card_path"],
                                 "state": "declared", **json.loads(link["detail"]),
                                 "verification": "declared_not_executed"}
            else:
                target = ref_node(link["target_path"], link["symbol"])
            state = nodes[target]["state"]
            edge(source, target, link["relation"], confidence="declared", source_path=link["card_path"],
                 source_line=link["source_line"], freshness=fact["freshness"], target_state=state,
                 reviewed_basis=fact["reviewed_basis"], current_basis=fact["current_basis"],
                 review_pending=fact["review_pending"], test_kind=fact["test_kind"])
            if fact["freshness"] not in {"ok", "not_applicable"} or state in {"unindexed", "ambiguous", "missing_symbol", "unavailable"}:
                issues.append({**fact, "target_state": state})
        for item in candidate["items"]:
            for hop in item["chain"]:
                source, target = ref_node(hop["source_path"]), ref_node(hop["target_path"])
                edge(source, target, "static_import_candidate", confidence=hop["resolution"],
                     source_path=hop["source_path"], source_line=hop["line"], verification="candidate_not_executed")
        return {"target": nodes[root_id], "nodes": list(nodes.values()), "edges": list(edges.values()),
                "affected_cards": affected, "affected_total": len(ordered), "depth_limited": depth_limited,
                "result_limited": len(ordered) > limit, "edge_limited": edge_limited,
                "scope_matches": [{"path": card.path, "title": card.title, "kind": card.kind, "scope": card.scope,
                                   "status": card.status, "confidence": "scope_only"} for card in scoped[:limit]],
                "scope_total": len(scoped), "declared_tests": declared[:_EDGE_LIMIT],
                "declared_test_total": len(declared), "declared_tests_limited": len(declared) > _EDGE_LIMIT,
                "candidate_tests": candidate,
                "dependency_cycles": _cycles(links, selected), "issues": issues,
                "index_warnings": refresh_report["warnings"],
                "coverage": {"indexed_files": len(indexed), "indexed_cards": len(cards), "eligible_cards": len(eligible),
                             "declared_links": len(links), "inactive_included": include_inactive,
                             "anchor_freshness": "symbol_fingerprint_with_file_fallback", "test_execution_verified": False}}
