"""Extract JavaScript/TypeScript definitions and explicit ES module references.

The parsed tree is grammar evidence, not an evaluation of the source. Dynamic
imports, require calls, computed member names and destructuring bindings are
not guessed. The shared resolver handles only supported static path matches.
"""

from __future__ import annotations

from .structure import DECLARATION_FINGERPRINT, ImportRef, Symbol, declaration_fingerprint


_DECLARATIONS = {
    "function_declaration": "function", "generator_function_declaration": "function",
    "function_expression": "function", "generator_function": "function",
    "function_signature": "function",
    "class_declaration": "class", "abstract_class_declaration": "class", "class": "class",
    "interface_declaration": "interface", "type_alias_declaration": "type_alias",
    "enum_declaration": "enum", "internal_module": "namespace",
}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "generator_function"}
_MEMBERS = {"method_definition", "method_signature", "abstract_method_signature"}
_FIELDS = {"field_definition", "public_field_definition", "property_signature"}
_NAMED_TYPES = {"identifier", "type_identifier", "property_identifier", "private_property_identifier",
                "nested_identifier", "nested_type_identifier"}


def _text(raw: bytes, node) -> str:
    return raw[node.start_byte:node.end_byte].decode("utf-8")


def _literal(raw: bytes, node) -> str:
    if node is None or node.type != "string":
        return ""
    value = _text(raw, node)
    if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
        # Keep escape sequences literal: the resolver will not turn a string
        # requiring language evaluation into an invented project path.
        return value[1:-1]
    return ""


def _name(raw: bytes, node) -> str:
    if node is None:
        return ""
    if node.type in _NAMED_TYPES:
        return _text(raw, node)
    if node.type == "string":
        value = _literal(raw, node)
        return value if "\\" not in value else ""
    return ""


def _async(node) -> bool:
    return any(child.type == "async" for child in node.children)


def _function_kind(node, *, member: bool = False) -> str:
    return ("async_method" if member else "async_function") if _async(node) else (
        "method" if member else "function")


def _line_span(node) -> tuple[int, int]:
    first = node.start_point.row + 1
    # Tree-sitter end points are exclusive. A node ending at column zero
    # of the following line does not occupy that line.
    last = node.end_point.row + int(node.end_point.column != 0)
    return first, max(first, last)


def _references(node, raw: bytes, path: str, language: str) -> list[ImportRef]:
    specifier = _literal(raw, node.child_by_field_name("source"))
    if not specifier:
        return []
    line = node.start_point.row + 1
    results: list[ImportRef] = []

    def has_type_modifier(item) -> bool:
        # An anonymous keyword is a TS modifier, unlike an imported identifier
        # actually named `type` (e.g. `import {type as value}`).
        return any(child.type == "type" and not child.is_named for child in item.children)

    statement_type_only = has_type_modifier(node)

    def add(kind: str, name: str = "", alias: str = "", *, type_only: bool = False) -> None:
        if statement_type_only or type_only:
            prefix, _, suffix = kind.partition("_")
            kind = f"{prefix}_type_{suffix}"
        results.append(ImportRef(path, line, specifier, name, 0, alias, kind, language))

    if node.type == "import_statement":
        clause = next((child for child in node.named_children if child.type == "import_clause"), None)
        if clause is None:
            # TS import-equals uses a distinct grammar node; do not infer require.
            add("import_side_effect")
        else:
            for child in clause.named_children:
                if child.type == "identifier":
                    add("import_default", "default", _name(raw, child))
                elif child.type == "named_imports":
                    for item in child.named_children:
                        if item.type == "import_specifier":
                            name = _name(raw, item.child_by_field_name("name"))
                            if name:
                                add("import_named", name, _name(raw, item.child_by_field_name("alias")),
                                    type_only=has_type_modifier(item))
                elif child.type == "namespace_import":
                    alias = next((_name(raw, item) for item in child.named_children if _name(raw, item)), "")
                    add("import_namespace", "*", alias)
    else:
        clause = next((child for child in node.named_children if child.type == "export_clause"), None)
        namespace = next((child for child in node.named_children if child.type == "namespace_export"), None)
        if clause is not None:
            for item in clause.named_children:
                if item.type == "export_specifier":
                    name = _name(raw, item.child_by_field_name("name"))
                    if name:
                        add("export_named", name, _name(raw, item.child_by_field_name("alias")),
                            type_only=has_type_modifier(item))
        elif namespace is not None:
            alias = next((_name(raw, item) for item in namespace.named_children if _name(raw, item)), "")
            add("export_namespace", "*", alias)
        elif any(child.type == "*" for child in node.children):
            add("export_all", "*")
    if not results:
        # Empty named clauses still explicitly reference the source module.
        add("import_side_effect" if node.type == "import_statement" else "export_named")
    return results


def extract_ecmascript(root_node, raw: bytes, path: str,
                       language: str) -> tuple[list[Symbol], list[ImportRef]]:
    symbols: list[Symbol] = []
    imports: list[ImportRef] = []
    # A stack avoids Python recursion limits on deeply nested source trees.
    stack = [(root_node, (), False)]

    def emit(node, name: str, kind: str, scopes: tuple[tuple[str, str], ...]) -> None:
        first, last = _line_span(node)
        qualified = ".".join([*(part for part, _ in scopes), name])
        # Include declaration modifiers (const/let, export, declare) that
        # may be outside the lexical binding node. Multiple declarators in
        # one statement share a conservative declaration envelope.
        fingerprint = declaration_fingerprint(raw, node, wrappers={
            "lexical_declaration", "variable_declaration", "export_statement", "ambient_declaration",
        })
        symbols.append(Symbol(path, name, qualified, kind, first, last, language,
                              fingerprint, DECLARATION_FINGERPRINT))

    while stack:
        node, scopes, suppress_definition = stack.pop()
        node_type = node.type
        if node_type == "import_statement" or (node_type == "export_statement" and node.child_by_field_name("source") is not None):
            imports.extend(_references(node, raw, path, language))
            continue

        # Named variable bindings supply an identity for otherwise anonymous
        # arrows/function expressions/class expressions. Don't record the same
        # initializer twice under an invented name.
        if node_type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            name = _name(raw, name_node) if name_node is not None and name_node.type == "identifier" else ""
            if name:
                kind = (_function_kind(value) if value is not None and value.type in _FUNCTION_VALUES else
                        "class" if value is not None and value.type == "class" else "variable")
                emit(node, name, kind, scopes)
                if value is not None and kind != "variable":
                    stack.append((value, (*scopes, (name, kind)), True))
                    continue

        kind = None
        name = ""
        if not suppress_definition and node_type in _DECLARATIONS:
            kind = _DECLARATIONS[node_type]
            if kind == "function":
                kind = _function_kind(node)
            name = _name(raw, node.child_by_field_name("name"))
        elif (not suppress_definition and scopes and scopes[-1][1] in {"class", "interface"}
              and node.parent is not None and node.parent.type in {"class_body", "interface_body"}):
            if node_type in _MEMBERS:
                name = _name(raw, node.child_by_field_name("name"))
                kind = "constructor" if name == "constructor" and scopes[-1][1] == "class" else _function_kind(node, member=True)
            elif node_type in _FIELDS:
                name = _name(raw, node.child_by_field_name("name") or node.child_by_field_name("property"))
                value = node.child_by_field_name("value")
                kind = _function_kind(value, member=True) if value is not None and value.type in _FUNCTION_VALUES else "field"
        child_scopes = scopes
        if name and kind:
            emit(node, name, kind, scopes)
            if kind not in {"field", "variable", "type_alias"}:
                child_scopes = (*scopes, (name, kind))
        for child in reversed(node.named_children):
            stack.append((child, child_scopes, False))

    return (sorted(symbols, key=lambda item: (item.start_line, item.end_line, item.qualified_name)),
            sorted(imports, key=lambda item: (item.line, item.module, item.kind, item.name, item.alias)))
