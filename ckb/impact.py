"""Bounded reverse traversal of the static, project-local import graph.

Every reported chain carries its original import references. Even an
``indexed_chain`` identifies a static module relationship, not runtime calls
or a guarantee that a particular edit changes an importer's behaviour.
"""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path

from .graph import (
    Dependency,
    DependencyView,
    GraphTargetNotFound,
    POSSIBLE_RESOLUTIONS,
    normalize_graph_path,
    validate_graph_limit,
)
from .storage import IndexStore
from .structure import Symbol


@dataclass(frozen=True)
class ImpactItem:
    path: str
    depth: int
    minimum_depth: int
    confidence: str
    root_reference: str
    chain: tuple[Dependency, ...]


@dataclass(frozen=True)
class ImpactReport:
    target_path: str
    symbol: str
    symbol_definitions: tuple[Symbol, ...]
    max_depth: int
    include_candidates: bool
    indexed_python_files: int
    parse_errors: int
    unresolved_references: int
    reachable_files: int
    depth_limited: bool
    result_limited: bool
    results: tuple[ImpactItem, ...]
    target_parse_error: str
    target_language: str = "python"
    indexed_source_files: int = 0
    unavailable_parser_files: int = 0


def _root_reference(edge: Dependency, symbol: str) -> str:
    """Label evidence at the final hop, not a symbol usage/call assertion."""
    if edge.resolution in POSSIBLE_RESOLUTIONS:
        return edge.resolution
    if (symbol and edge.kind in {"from", "import_named", "export_named", "import_type_named",
                                 "export_type_named", "java_import"}
            and edge.name == symbol.split(".", 1)[0]):
        return "enclosing_name_import" if "." in symbol else "named_import"
    return "module_reference"


_REFERENCE_RANK = {
    "named_import": 0,
    "enclosing_name_import": 1,
    "module_reference": 2,
    "possible_submodule": 3,
    "possible_module": 3,
    "possible_component_use": 3,
}


def _edge_key(edge: Dependency) -> tuple:
    return (edge.source_path, edge.line, edge.kind, edge.module, edge.name,
            edge.level, edge.alias, edge.resolved_module, edge.target_path or "",
            edge.resolution)


def _chain_key(chain: tuple[Dependency, ...], symbol: str) -> tuple:
    # At equal depth prefer a path whose final statement names the requested
    # symbol or its enclosing symbol. Next prefer fewer candidate hops, then
    # choose consistently by the original source evidence.
    return (_REFERENCE_RANK[_root_reference(chain[-1], symbol)],
            sum(edge.resolution in POSSIBLE_RESOLUTIONS for edge in chain),
            tuple(_edge_key(edge) for edge in chain))


def _shortest_chains(target: str, reverse: dict[str, list[Dependency]], *,
                     symbol: str, max_depth: int, include_candidates: bool
                     ) -> tuple[dict[str, tuple[Dependency, ...]], bool]:
    """One deterministic shortest non-cyclic chain per reached file."""
    reached: dict[str, tuple[Dependency, ...]] = {target: ()}
    frontier: dict[str, tuple[Dependency, ...]] = {target: ()}

    def eligible(endpoint: str):
        return (edge for edge in reverse.get(endpoint, ())
                if include_candidates or edge.resolution == "indexed_module")

    for _ in range(max_depth):
        following: dict[str, tuple[Dependency, ...]] = {}
        for endpoint, tail in frontier.items():
            for edge in eligible(endpoint):
                source = edge.source_path
                if source in reached:
                    continue
                chain = (edge, *tail)
                previous = following.get(source)
                if previous is None or _chain_key(chain, symbol) < _chain_key(previous, symbol):
                    following[source] = chain
        if not following:
            return reached, False
        reached.update(following)
        frontier = following

    # A cycle or edge to an already reached node does not make the traversal
    # incomplete. Only an unseen predecessor beyond the boundary does.
    depth_limited = any(edge.source_path not in reached for endpoint in frontier
                        for edge in eligible(endpoint))
    return reached, depth_limited


def analyze_impact(root: Path, path: str, *, symbol: str = "", max_depth: int = 3,
                   limit: int = 50, include_candidates: bool = True,
                   _store: IndexStore | None = None) -> ImpactReport:
    """Find direct and transitive importers in the saved structure index.

    Exact indexed-module chains win over possible-submodule chains, even if
    the latter are shorter. ``minimum_depth`` is the shortest path within the
    selected graph. With a symbol specified, the final import statement's
    lexical name is evidence for prioritization; any module importer remains
    a candidate for review.
    """
    path = normalize_graph_path(path)
    if not path:
        raise ValueError("Provide a project-relative source file")
    if type(max_depth) is not int or not 1 <= max_depth <= 8:
        raise ValueError("Impact query depth must be between 1 and 8")
    validate_graph_limit(limit)
    if type(include_candidates) is not bool:
        raise ValueError("include_candidates must be a boolean")
    symbol = symbol.strip()

    with (nullcontext(_store) if _store is not None else IndexStore(root.resolve())) as store, \
            (nullcontext() if _store is not None else store.snapshot()):
        view = DependencyView(store)
        target = view.require_module(path)
        definitions: tuple[Symbol, ...] = ()
        if symbol:
            if target.parse_error:
                prefix = "Python AST" if target.language == "python" else f"{target.language} structure"
                raise ValueError(f"{prefix} unavailable for {path}: {target.parse_error}")
            definitions = tuple(sorted(
                (item for item in view.symbols()
                 if item.path == path and item.qualified_name == symbol),
                key=lambda item: (item.start_line, item.end_line, item.kind, item.name),
            ))
            if not definitions:
                raise ValueError(f"No indexed symbol {symbol!r} in {path!r}")

        reverse: dict[str, list[Dependency]] = {}
        unresolved = 0
        for edge in view.edges():
            if edge.target_path is None:
                unresolved += 1
            elif edge.resolution == "indexed_module" or edge.resolution in POSSIBLE_RESOLUTIONS:
                reverse.setdefault(edge.target_path, []).append(edge)

        exact, exact_limited = _shortest_chains(
            path, reverse, symbol=symbol, max_depth=max_depth, include_candidates=False,
        )
        if include_candidates:
            full, depth_limited = _shortest_chains(
                path, reverse, symbol=symbol, max_depth=max_depth, include_candidates=True,
            )
        else:
            full, depth_limited = exact, exact_limited

        results = []
        for source, shortest in full.items():
            if source == path:
                continue
            chain = exact.get(source, shortest)
            results.append(ImpactItem(
                source, len(chain), len(shortest),
                "indexed_chain" if source in exact else "possible_chain",
                _root_reference(chain[-1], symbol), chain,
            ))
        results.sort(key=lambda item: (
            item.minimum_depth, item.confidence != "indexed_chain",
            _REFERENCE_RANK[item.root_reference], item.depth, item.path,
        ))
        return ImpactReport(
            target_path=path,
            symbol=symbol,
            symbol_definitions=definitions,
            max_depth=max_depth,
            include_candidates=include_candidates,
            indexed_python_files=sum(module.language == "python" for module in view.by_path.values()),
            parse_errors=sum(bool(module.parse_error) and getattr(module, "parser_available", True)
                             for module in view.by_path.values()),
            unresolved_references=unresolved,
            reachable_files=len(results),
            depth_limited=depth_limited,
            result_limited=len(results) > limit,
            results=tuple(results[:limit]),
            target_parse_error=target.parse_error,
            target_language=target.language,
            indexed_source_files=len(view.by_path),
            unavailable_parser_files=sum(not getattr(module, "parser_available", True)
                                         for module in view.by_path.values()),
        )


def impact_context(root: Path, path: str, budget: int, *, _store: IndexStore | None = None,
                   evidence_out: list[dict] | None = None) -> str:
    """Compact optional preview for an already indexed task target."""
    if budget <= 0:
        return ""
    if evidence_out is not None and _store is None:
        with IndexStore(root.resolve()) as store, store.snapshot():
            return impact_context(root, path, budget, _store=store, evidence_out=evidence_out)
    try:
        report = analyze_impact(root, path, max_depth=2, limit=5, include_candidates=True, _store=_store)
    except GraphTargetNotFound:
        # An existing source may be absent from the index, or it may be a new
        # file the task intends to create. Storage errors are not swallowed.
        return ""
    if not report.results:
        return ""

    def render(lines: list[str]) -> str:
        suffix = "; more beyond depth bound" if report.depth_limited else ""
        return ("## Static impact preview (review suggestions, not runtime calls)\n\n"
                f"Target: {report.target_path}; showing {len(lines)}/{report.reachable_files} "
                f"files within {report.max_depth} hops{suffix}.\n\n"
                + "\n".join(lines) + "\n\n")

    lines: list[str] = []
    shown = []
    for item in report.results:
        citation = " -> ".join([*(f"{edge.source_path}:{edge.line}" for edge in item.chain),
                                report.target_path])
        line = f"- [{item.confidence}, depth {item.depth}] {citation}"
        if len(render([*lines, line])) <= budget:
            lines.append(line)
            shown.append(item)
    # Never cut a path/line citation or emit a heading with no evidence.
    if not lines:
        return ""
    result = render(lines)
    if evidence_out is not None:
        offset = len(result) - len("\n".join(lines)) - 2
        for item, line in zip(shown, lines):
            paths = {report.target_path, *(edge.source_path for edge in item.chain)}
            evidence_out.append({"path": item.path, "target_path": report.target_path,
                                 "confidence": item.confidence, "depth": item.depth,
                                 "chain": [{**asdict(edge), "candidates": list(edge.candidates)} for edge in item.chain],
                                 "source_digests": {path: _store.file_digest(path) for path in sorted(paths)},
                                 "text_start": offset, "text_end": offset + len(line)})
            offset += len(line) + 1
    return result
