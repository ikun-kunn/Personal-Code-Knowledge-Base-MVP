"""Conservative path/type matching for non-Python static import references."""

from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable

from .structure import ForeignModule, ImportRef, Symbol


_ECMASCRIPT = {"javascript", "typescript", "vue"}
_EXTENSIONS = (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts", ".vue")
_JAVA_TYPES = {"class", "interface", "enum", "record", "annotation"}


@dataclass(frozen=True)
class ReferenceTarget:
    module: str
    path: str | None
    resolution: str
    candidates: tuple[str, ...] = ()


class ForeignResolver:
    """Resolve against indexed source paths/declared Java type names only."""

    def __init__(self, modules: Iterable[ForeignModule], symbols: Iterable[Symbol]):
        self.modules = {module.path: module for module in modules}
        self.ecmascript_paths = {module.path for module in self.modules.values()
                                 if module.language in _ECMASCRIPT}
        self.java_types: dict[str, set[str]] = {}
        for symbol in symbols:
            owner = self.modules.get(symbol.path)
            if (owner is None or owner.language != "java" or owner.parse_error
                    or symbol.kind not in _JAVA_TYPES):
                continue
            name = f"{owner.module}.{symbol.qualified_name}" if owner.module else symbol.qualified_name
            self.java_types.setdefault(name, set()).add(symbol.path)

    def _resolve_js(self, reference: ImportRef) -> ReferenceTarget:
        specifier = reference.module
        if not (specifier in {".", ".."} or specifier.startswith(("./", "../"))):
            return ReferenceTarget(specifier, None, "external_or_unindexed")
        if any(character in specifier for character in "\\?#\0\r\n:"):
            return ReferenceTarget(specifier, None, "unsupported_specifier")
        name = posixpath.normpath(posixpath.join(posixpath.dirname(reference.path), specifier))
        if name == ".." or name.startswith("../") or name.startswith("/"):
            return ReferenceTarget(specifier, None, "invalid_relative")
        directory_only = specifier.endswith("/") or specifier in {".", ".."}
        if not directory_only and name in self.ecmascript_paths:
            resolution = "possible_component_use" if reference.kind == "vue_template_component" else "indexed_module"
            return ReferenceTarget(name, name, resolution)
        # Do not implement package exports, tsconfig aliases, transpilation
        # suffix substitutions, or a resolver-specific extension precedence.
        if not directory_only and PurePosixPath(name).suffix:
            return ReferenceTarget(name, None, "external_or_unindexed")
        candidates = {name + extension for extension in _EXTENSIONS if name != "." and not directory_only}
        candidates.update(posixpath.normpath(posixpath.join(name, "index" + extension))
                          for extension in _EXTENSIONS)
        matches = tuple(sorted(candidates & self.ecmascript_paths))
        if len(matches) == 1:
            return ReferenceTarget(name, matches[0], "possible_module")
        if matches:
            return ReferenceTarget(name, None, "ambiguous_module", matches)
        return ReferenceTarget(name, None, "external_or_unindexed")

    def _resolve_java(self, reference: ImportRef) -> ReferenceTarget:
        if reference.kind == "java_wildcard_import":
            return ReferenceTarget(reference.module, None, "wildcard_import")
        # A static wildcard still names its declaring type. Do not guess
        # which members are used, or resolve same-package implicit imports.
        matches = tuple(sorted(self.java_types.get(reference.module, ())))
        if len(matches) == 1:
            target = matches[0]
            # A nested type with a unique spelling is still not a unique
            # import target if a known enclosing type is duplicated or is
            # declared in an incompatible source file. Prefixes without a
            # declared type may simply be Java package segments.
            parts = reference.module.split(".")
            for end in range(1, len(parts)):
                parents = self.java_types.get(".".join(parts[:end]), set())
                if len(parents) > 1:
                    return ReferenceTarget(reference.module, None, "ambiguous_parent",
                                           tuple(sorted({target, *parents})))
                if parents and target not in parents:
                    return ReferenceTarget(reference.module, None, "incompatible_parent",
                                           tuple(sorted({target, *parents})))
            return ReferenceTarget(reference.module, target, "indexed_module")
        if matches:
            return ReferenceTarget(reference.module, None, "ambiguous_module", matches)
        return ReferenceTarget(reference.module, None, "external_or_unindexed")

    def resolve(self, reference: ImportRef) -> ReferenceTarget:
        if reference.language in _ECMASCRIPT:
            return self._resolve_js(reference)
        if reference.language == "java":
            return self._resolve_java(reference)
        return ReferenceTarget(reference.module, None, "external_or_unindexed")
