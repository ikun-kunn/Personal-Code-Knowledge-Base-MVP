"""Optional Tree-sitter adapters layered on the local source index.

The base package still works without third-party parsers. Missing grammars
or invalid source produce explicit unavailable/error records, not guessed
symbols or dependency edges. The source is only parsed, never executed.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import import_module, metadata
from pathlib import PurePosixPath

from .structure import ForeignModule, ForeignStructure


_EXTENSIONS = {
    ".js": ("javascript", "javascript"), ".jsx": ("javascript", "javascript"),
    ".mjs": ("javascript", "javascript"), ".cjs": ("javascript", "javascript"),
    ".ts": ("typescript", "typescript"), ".mts": ("typescript", "typescript"),
    ".cts": ("typescript", "typescript"), ".tsx": ("typescript", "tsx"),
    ".java": ("java", "java"),
    ".vue": ("vue", "html"),
}
_GRAMMARS = {
    "javascript": ("tree_sitter_javascript", "tree-sitter-javascript", "language"),
    "typescript": ("tree_sitter_typescript", "tree-sitter-typescript", "language_typescript"),
    "tsx": ("tree_sitter_typescript", "tree-sitter-typescript", "language_tsx"),
    "java": ("tree_sitter_java", "tree-sitter-java", "language"),
    "html": ("tree_sitter_html", "tree-sitter-html", "language"),
}


def structural_language(path: str) -> str | None:
    suffix = PurePosixPath(path.replace("\\", "/")).suffix.lower()
    if suffix == ".py":
        return "python"
    entry = _EXTENSIONS.get(suffix)
    return entry[0] if entry else None


def _version(package: str) -> str:
    try:
        return metadata.version(package)
    except metadata.PackageNotFoundError:
        return "unavailable"


@lru_cache(maxsize=None)
def _grammar(variant: str):
    module_name, package, factory = _GRAMMARS[variant]
    try:
        bindings = import_module("tree_sitter")
        grammar = import_module(module_name)
        language = bindings.Language(getattr(grammar, factory)())
        # Validate the grammar ABI now, not in the middle of a refresh.
        bindings.Parser(language)
    except (ImportError, AttributeError, TypeError, ValueError, RuntimeError, OSError) as exc:
        return None, None, f"optional parser unavailable ({type(exc).__name__}); install `.[languages]`"
    return bindings.Parser, language, ""


def parser_signature() -> dict[str, str]:
    """Fingerprint installed parser versions and actual grammar availability."""
    result = {"tree-sitter": _version("tree-sitter")}
    for variant, (_, package, _) in _GRAMMARS.items():
        parser, _, error = _grammar(variant)
        result[variant] = f"{_version(package)}:{'available' if parser and not error else 'unavailable'}"
    return result


def _parse_error(root_node) -> str:
    stack = [root_node]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            return f"syntax error at line {node.start_point.row + 1}"
        if node.has_error:
            stack.extend(reversed(node.children))
    return "syntax tree contains an error"


def analyze_foreign(raw: bytes, rel: str) -> ForeignStructure | None:
    """Parse an eligible JS/TS/Java/Vue source, using the exact source bytes."""
    extension = PurePosixPath(rel.replace("\\", "/")).suffix.lower()
    entry = _EXTENSIONS.get(extension)
    if entry is None:
        return None
    language, variant = entry
    parser_type, grammar, error = _grammar(variant)
    module = rel if language != "java" else ""
    if error:
        return ForeignStructure(ForeignModule(rel, language, module, error, False), [], [])
    try:
        # The supported non-Python grammars use UTF-8. Removing a BOM does
        # not alter line numbers; all offsets refer to the same parsed bytes.
        raw.decode("utf-8-sig")
        source = raw.removeprefix(b"\xef\xbb\xbf")
    except UnicodeError:
        return ForeignStructure(ForeignModule(rel, language, module, "source is not valid UTF-8"), [], [])
    try:
        if language == "vue":
            from .lang_vue import analyze_vue
            return analyze_vue(source, rel, parser_type, grammar, _grammar)
        try:
            tree = parser_type(grammar).parse(source)
        except (ValueError, RuntimeError, RecursionError) as exc:
            return ForeignStructure(ForeignModule(rel, language, module, f"parse failed: {exc}"), [], [])
        root_node = tree.root_node
        if root_node.has_error:
            return ForeignStructure(ForeignModule(rel, language, module, _parse_error(root_node)), [], [])
        if language == "java":
            from .lang_java import extract_java
            module, symbols, imports = extract_java(root_node, source, rel)
        else:
            from .lang_ecmascript import extract_ecmascript
            symbols, imports = extract_ecmascript(root_node, source, rel, language)
    except RecursionError as exc:
        # Deeply nested valid syntax can exceed Python's recursion limit in a
        # grammar extractor. Keep text searchable, but use a distinct label so
        # a tool-side recursion defect is not reported as a source syntax error.
        return ForeignStructure(ForeignModule(rel, language, module,
                                              f"extractor recursion limit: {exc}"), [], [])
    return ForeignStructure(ForeignModule(rel, language, module), symbols, imports)
