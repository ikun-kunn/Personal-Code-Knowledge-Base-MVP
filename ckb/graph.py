"""Read-only queries over source-linked symbols and static import references.

This is a static, project-local import graph. It is not a runtime call graph:
module identity is inferred from indexed paths, and a `from` member may be
an attribute rather than an imported submodule.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from itertools import chain
from pathlib import Path, PurePosixPath
from typing import Iterator

from .model import normalize_scope
from .language_graph import ForeignResolver
from .storage import IndexStore
from .structure import ForeignModule, ImportRef, PythonModule, Symbol, SYMBOL_KINDS, STRUCTURE_LANGUAGES


POSSIBLE_RESOLUTIONS = {"possible_submodule", "possible_module", "possible_component_use"}


@dataclass(frozen=True)
class Dependency:
    source_path: str
    line: int
    kind: str
    module: str
    name: str
    level: int
    alias: str
    resolved_module: str
    target_path: str | None
    resolution: str
    candidates: tuple[str, ...] = ()
    language: str = "python"


def validate_graph_limit(limit: int) -> None:
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("Graph query limit must be between 1 and 200")


def _path_matches(path: str, prefix: str) -> bool:
    return not prefix or path == prefix or path.startswith(prefix + "/")


def normalize_graph_path(path: str) -> str:
    result = normalize_scope(path)
    if any(character in result for character in "*?[]"):
        raise ValueError("Use a project-relative source file or directory, not a glob")
    return result


def find_symbols(root: Path, query: str = "", *, path: str = "", kind: str = "",
                 limit: int = 20, language: str = "") -> list[Symbol]:
    """Find symbol definitions by name or qualified name and source path."""
    validate_graph_limit(limit)
    path = normalize_graph_path(path)
    needle = query.strip().casefold()
    if not needle and not path and not language:
        raise ValueError("Provide a symbol query, project-relative path or language")
    if kind and kind not in SYMBOL_KINDS:
        raise ValueError("Invalid symbol kind")
    if language and language not in STRUCTURE_LANGUAGES:
        raise ValueError("Invalid symbol language")

    def priority(symbol: Symbol) -> tuple[int, str, int, str]:
        qualified = symbol.qualified_name.casefold()
        name = symbol.name.casefold()
        rank = (0 if needle == qualified else 1 if needle == name else
                2 if name.startswith(needle) or qualified.startswith(needle) else 3)
        return rank, symbol.path, symbol.start_line, symbol.qualified_name

    with IndexStore(root.resolve()) as store, store.snapshot():
        eligible = (symbol for symbol in chain(store.python_symbols(), store.foreign_symbols())
                    if _path_matches(symbol.path, path)
                    and (not kind or symbol.kind == kind)
                    and (not language or symbol.language == language)
                    and (not needle or needle in symbol.name.casefold()
                         or needle in symbol.qualified_name.casefold()))
        return heapq.nsmallest(limit, eligible, key=priority)


def _base_module(reference: ImportRef, source: PythonModule) -> str | None:
    if reference.level == 0:
        return reference.module or None
    package = source.module if source.is_package else source.module.rpartition(".")[0]
    parts = package.split(".") if package else []
    # One dot means the containing package; each extra dot ascends a level.
    if not parts or reference.level > len(parts):
        return None
    prefix = parts[:len(parts) - reference.level + 1]
    return ".".join(prefix + ([reference.module] if reference.module else []))


def _dependency(reference: ImportRef, module: str, resolution: str,
                target: str | None = None, candidates: tuple[str, ...] = ()) -> Dependency:
    return Dependency(reference.path, reference.line, reference.kind, reference.module,
                      reference.name, reference.level, reference.alias, module, target,
                      resolution, candidates, reference.language)


def _local_module(reference: ImportRef, name: str, modules: dict[str, list[PythonModule]],
                  *, submodule: bool = False) -> Dependency:
    matches = modules.get(name, [])
    if not matches:
        return _dependency(reference, name, "external_or_unindexed")
    if len(matches) > 1:
        return _dependency(reference, name, "ambiguous_submodule" if submodule else "ambiguous_module",
                           candidates=tuple(item.path for item in matches))
    target = matches[0]
    target_file = PurePosixPath(target.path)
    parts = name.split(".")
    for end in range(1, len(parts)):
        parents = modules.get(".".join(parts[:end]), [])
        if len(parents) > 1:
            candidates = tuple(sorted({target.path, *(parent.path for parent in parents)}))
            return _dependency(reference, name, "ambiguous_parent", candidates=candidates)
        if parents:
            parent = parents[0]
            if not parent.is_package or PurePosixPath(parent.path).parent not in target_file.parents:
                # Known shadowing or a physical package from another root.
                # Never imply that this lexical child is actually importable.
                return _dependency(reference, name, "incompatible_parent",
                                   candidates=tuple(sorted({parent.path, target.path})))
    return _dependency(reference, name, "possible_submodule" if submodule else "indexed_module",
                       target.path)


def _edges(reference: ImportRef, source: PythonModule,
           modules: dict[str, list[PythonModule]]) -> list[Dependency]:
    base = _base_module(reference, source)
    if base is None:
        return [_dependency(reference, "", "invalid_relative")]

    matches = modules.get(base, [])
    base_edge = _local_module(reference, base, modules)
    result = [base_edge]

    # `from pkg import item` explicitly names pkg; item can be a re-exported
    # attribute or a submodule. Report an indexed child only as a candidate,
    # never as a proven symbol/call target. A known non-package cannot have
    # an ordinary child module. A missing base may be a namespace package.
    if (base_edge.resolution in {"indexed_module", "external_or_unindexed"}
            and reference.kind == "from" and reference.name not in {"", "*"}
            and (not matches or matches[0].is_package)):
        child = base + "." + reference.name
        if child in modules:
            result.append(_local_module(reference, child, modules, submodule=True))
    return result


class GraphTargetNotFound(ValueError):
    """The requested source file is not present in the saved structure index."""


class DependencyView:
    """Resolve imports consistently against one caller-owned index snapshot."""

    def __init__(self, store: IndexStore):
        self.store = store
        indexed = store.python_modules()
        foreign = store.foreign_modules()
        self.by_path: dict[str, PythonModule | ForeignModule] = {item.path: item for item in [*indexed, *foreign]}
        self.by_module: dict[str, list[PythonModule]] = {}
        for item in sorted(indexed, key=lambda module: module.path):
            if item.module:
                self.by_module.setdefault(item.module, []).append(item)
        self.foreign_resolver = ForeignResolver(foreign, store.foreign_symbols())

    def require_module(self, path: str) -> PythonModule | ForeignModule:
        if path not in self.by_path:
            label = "Python file" if path.lower().endswith(".py") else "source file"
            raise GraphTargetNotFound(f"No indexed {label} {path!r}; run `ckb index` first")
        return self.by_path[path]

    def symbols(self) -> Iterator[Symbol]:
        yield from self.store.python_symbols()
        yield from self.store.foreign_symbols()

    def edges(self, source_path: str | None = None) -> Iterator[Dependency]:
        for reference in chain(self.store.python_imports(source_path), self.store.foreign_imports(source_path)):
            source = self.by_path.get(reference.path)
            if source is None or source.parse_error:
                continue
            if isinstance(source, PythonModule):
                yield from _edges(reference, source, self.by_module)
            else:
                target = self.foreign_resolver.resolve(reference)
                yield _dependency(reference, target.module, target.resolution, target.path, target.candidates)


def find_dependencies(root: Path, path: str, *, direction: str = "outgoing",
                      include_unresolved: bool = True, limit: int = 50) -> list[Dependency]:
    """Inspect direct import references to/from an indexed source file.

    An incoming result has an indexed source, a source line, and a unique
    indexed target (possibly labelled as a submodule candidate). External or
    ambiguous outgoing references are explicit records, not invented edges.
    """
    validate_graph_limit(limit)
    path = normalize_graph_path(path)
    if not path or direction not in {"outgoing", "incoming"}:
        raise ValueError("Provide a source file and direction outgoing or incoming")

    with IndexStore(root.resolve()) as store, store.snapshot():
        view = DependencyView(store)
        selected = view.require_module(path)
        if direction == "outgoing" and selected.parse_error:
            prefix = "Python AST" if selected.language == "python" else f"{selected.language} structure"
            raise ValueError(f"{prefix} unavailable for {path}: {selected.parse_error}")

        def eligible():
            for edge in view.edges(path if direction == "outgoing" else None):
                if direction == "incoming" and edge.target_path != path:
                    continue
                if not include_unresolved and edge.target_path is None:
                    continue
                yield edge

        return heapq.nsmallest(limit, eligible(), key=lambda edge: (
            edge.source_path, edge.line, edge.resolved_module, edge.resolution,
            edge.name, edge.alias, edge.target_path or "",
        ))
