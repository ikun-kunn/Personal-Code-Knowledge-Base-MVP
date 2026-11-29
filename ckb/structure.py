"""Extract lexical Python symbols and explicit imports without executing code."""

from __future__ import annotations

import ast
import hashlib
import io
import keyword
import tokenize
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import PurePosixPath

from .model import physical_lines

SYMBOL_KINDS = ("class", "function", "async_function", "method", "async_method",
                "interface", "type_alias", "enum", "record", "annotation", "constructor",
                "variable", "field", "namespace", "component")
STRUCTURE_LANGUAGES = ("python", "javascript", "typescript", "java", "vue")
FILE_FINGERPRINT = "file_sha256"
PYTHON_FINGERPRINT = "python_ast_v1"
DECLARATION_FINGERPRINT = "declaration_bytes_v1"
VUE_SCRIPT_FINGERPRINT = "vue_script_bytes_v1"


@dataclass(frozen=True)
class PythonModule:
    path: str
    module: str
    is_package: bool
    parse_error: str = ""
    language: str = "python"


@dataclass(frozen=True)
class Symbol:
    path: str
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    language: str = "python"
    fingerprint: str = ""
    fingerprint_kind: str = ""
    # Keep the existing entry line stable for navigation and benchmark labels;
    # the declaration may start earlier (for example, at a Python decorator).
    # A zero database value means the old index has not been rebuilt yet.
    # New non-Python symbols default to their existing lexical start line.
    declaration_start_line: int = -1

    def __post_init__(self) -> None:
        if self.declaration_start_line == -1:
            object.__setattr__(self, "declaration_start_line", self.start_line)


@dataclass(frozen=True)
class ImportRef:
    """One explicitly imported name; line denotes the import statement."""

    path: str
    line: int
    module: str
    name: str
    level: int
    alias: str
    kind: str
    language: str = "python"


@dataclass(frozen=True)
class PythonStructure:
    module: PythonModule
    symbols: list[Symbol]
    imports: list[ImportRef]


@dataclass(frozen=True)
class ForeignModule:
    path: str
    language: str
    module: str
    parse_error: str = ""
    parser_available: bool = True


@dataclass(frozen=True)
class ForeignStructure:
    module: ForeignModule
    symbols: list[Symbol]
    imports: list[ImportRef]


def declaration_fingerprint(raw: bytes, node, *, wrappers: set[str] | frozenset[str] = frozenset()) -> str:
    """Hash the exact declared grammar span, including relevant wrappers.

    Unlike Python AST hashing, foreign grammar spans deliberately retain
    internal trivia and literal bytes. They are position-independent but do
    not claim semantic equivalence after formatting or compiler transforms.
    """
    while node.parent is not None and node.parent.type in wrappers:
        node = node.parent
    return hashlib.sha256(raw[node.start_byte:node.end_byte]).hexdigest()


def _module_name(path: PurePosixPath, src_is_package: bool) -> tuple[str, bool]:
    """Map a project-relative file to a lexical module candidate."""
    is_package = path.stem == "__init__"
    parts = path.parts[:-1] if is_package else (*path.parts[:-1], path.stem)
    # A conventional src layout exposes its children as top-level modules.
    # If src/__init__.py is indexed, treat src consistently as a real package.
    # A root __init__.py has no known package name.
    if not src_is_package and len(parts) > 1 and parts[0] == "src":
        parts = parts[1:]
    if not parts or not all(part.isidentifier() and not keyword.iskeyword(part) for part in parts):
        return "", is_package
    return ".".join(parts), is_package


def _decorator_lines(source: str) -> list[int]:
    """Locate actual @ introducers, including parenthesized multiline decorators."""
    logical_start = True
    lines = []
    normalized = "\n".join(physical_lines(source)) + "\n"
    for token in tokenize.generate_tokens(io.StringIO(normalized).readline):
        if token.type == tokenize.NEWLINE:
            logical_start = True
        elif token.type not in {tokenize.NL, tokenize.COMMENT, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}:
            if logical_start and token.type == tokenize.OP and token.string == "@":
                lines.append(token.start[0])
            logical_start = False
    return lines


class _StructureVisitor(ast.NodeVisitor):
    def __init__(self, path: str, source: str):
        self.path = path
        self.source = source
        self.decorator_lines: list[int] | None = None
        self.symbols: list[Symbol] = []
        self.imports: list[ImportRef] = []
        # Scope names are lexical dotted names, not runtime __qualname__ values.
        self.scopes: list[tuple[str, str]] = []

    def _definition(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
                    kind: str) -> None:
        qualified_name = ".".join([*(name for name, _ in self.scopes), node.name])
        # AST fields retain signatures, decorators, annotations, literals and
        # bodies; location attributes and ordinary comments are not included.
        digest = hashlib.sha256(ast.dump(node, include_attributes=False).encode("utf-8")).hexdigest()
        declaration_start = node.lineno
        if node.decorator_list:
            if self.decorator_lines is None:
                self.decorator_lines = _decorator_lines(self.source)
            first_expression = node.decorator_list[0].lineno
            position = bisect_right(self.decorator_lines, first_expression) - 1
            declaration_start = self.decorator_lines[position] if position >= 0 else first_expression
        self.symbols.append(Symbol(self.path, node.name, qualified_name, kind,
                                   node.lineno, node.end_lineno or node.lineno,
                                   fingerprint=digest, fingerprint_kind=PYTHON_FINGERPRINT,
                                   declaration_start_line=declaration_start))
        self.scopes.append((node.name, kind))
        try:
            self.generic_visit(node)
        finally:
            self.scopes.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._definition(node, "class")

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        kind = "method" if self.scopes and self.scopes[-1][1] == "class" else "function"
        self._definition(node, kind)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        kind = "async_method" if self.scopes and self.scopes[-1][1] == "class" else "async_function"
        self._definition(node, kind)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imports.append(ImportRef(self.path, node.lineno, alias.name, "", 0,
                                          alias.asname or "", "import"))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.imports.append(ImportRef(self.path, node.lineno, node.module or "", alias.name,
                                          node.level, alias.asname or "", "from"))


def decode_python_text(raw: bytes, *, strict: bool = False) -> str:
    """Read Python text using its source encoding when valid (PEP 263/BOM)."""
    try:
        encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
        return raw.decode(encoding)
    except (SyntaxError, UnicodeError, LookupError) as exc:
        if strict:
            raise ValueError("invalid Python source encoding") from exc
        return raw.decode("utf-8", errors="replace")


def analyze_python(text: str | bytes, rel: str, *, src_is_package: bool = False) -> PythonStructure | None:
    """Return a Python-only structure, or a module with a recorded parse error.

    No source is imported or executed. Conditional and nested imports remain
    explicit references, not proof of runtime reachability or call edges.
    """
    path = PurePosixPath(rel.replace("\\", "/"))
    if path.suffix.lower() != ".py":
        return None
    module, is_package = _module_name(path, src_is_package)
    try:
        # Parsing original bytes honors a Python encoding declaration/BOM.
        # Direct string callers may supply a decoded BOM; line numbers remain.
        source = text.removeprefix("\ufeff") if isinstance(text, str) else text
        tree = ast.parse(source, filename=rel)
        visitor = _StructureVisitor(rel, decode_python_text(source) if isinstance(source, bytes) else source)
        visitor.visit(tree)
    except (SyntaxError, ValueError, RecursionError, LookupError, tokenize.TokenError) as exc:
        if isinstance(exc, SyntaxError):
            error = f"line {exc.lineno}: {exc.msg}" if exc.lineno else exc.msg
        else:
            error = str(exc)
        return PythonStructure(PythonModule(rel, module, is_package, error), [], [])

    # Sort by source position; stable sorting preserves the order of aliases
    # and multiple statements sharing a line.
    return PythonStructure(PythonModule(rel, module, is_package),
                           sorted(visitor.symbols, key=lambda symbol: symbol.start_line),
                           sorted(visitor.imports, key=lambda reference: reference.line))
