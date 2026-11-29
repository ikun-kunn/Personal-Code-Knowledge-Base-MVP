"""Extract lexical Java declarations and explicit imports from Tree-sitter.

The parser has already checked the syntax tree. These records are source
evidence, not a Java compiler's symbol table or a runtime dependency graph.
Only top-level and member types are extracted; local and anonymous classes
are deliberately excluded from importable type-name candidates.
"""

from __future__ import annotations

from .structure import DECLARATION_FINGERPRINT, ImportRef, Symbol, declaration_fingerprint


_TYPE_KINDS = {
    "class_declaration": "class",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
    "annotation_type_declaration": "annotation",
}
_MEMBER_KINDS = {
    "method_declaration": "method",
    "annotation_type_element_declaration": "method",
    "constructor_declaration": "constructor",
    "compact_constructor_declaration": "constructor",
    "enum_constant": "field",
}


def _text(raw: bytes, node) -> str:
    return raw[node.start_byte:node.end_byte].decode("utf-8")


def _qualified_identifier(raw: bytes, node) -> str:
    """Read identifier grammar fields rather than whitespace/comment text."""
    parts = []
    while node is not None and node.type == "scoped_identifier":
        name = node.child_by_field_name("name")
        if name is None or name.type != "identifier":
            return ""
        parts.append(_text(raw, name))
        node = node.child_by_field_name("scope")
    if node is None or node.type != "identifier":
        return ""
    parts.append(_text(raw, node))
    return ".".join(reversed(parts))


def _declaration_name(raw: bytes, node) -> str:
    name = node.child_by_field_name("name")
    if name is None or name.type != "identifier":
        return ""
    return _text(raw, name)


def _lines(node) -> tuple[int, int]:
    start = node.start_point.row + 1
    # Tree-sitter's end point is exclusive. An end at the beginning of the
    # following line must not cite that line as part of the declaration.
    end = node.end_point.row + int(node.end_point.column > 0)
    return start, max(start, end)


def _symbol(path: str, raw: bytes, node, kind: str, parents: tuple[str, ...]) -> Symbol | None:
    name = _declaration_name(raw, node)
    if not name:
        return None
    first, last = _lines(node)
    # Field declarators omit the shared type and access modifiers; hash the
    # enclosing field declaration rather than accidentally ignoring them.
    fingerprint = declaration_fingerprint(raw, node, wrappers={"field_declaration", "constant_declaration"})
    return Symbol(path, name, ".".join((*parents, name)), kind, first, last, "java",
                  fingerprint, DECLARATION_FINGERPRINT)


def _identifier_child(node):
    return next((child for child in node.named_children
                 if child.type in {"identifier", "scoped_identifier"}), None)


def _import(path: str, raw: bytes, node) -> ImportRef | None:
    name_node = _identifier_child(node)
    if name_node is None:
        return None
    qualified = _qualified_identifier(raw, name_node)
    if not qualified:
        return None
    is_static = any(child.type == "static" for child in node.children)
    is_wildcard = any(child.type == "asterisk" for child in node.named_children)
    if is_static:
        if is_wildcard:
            module, name, kind = qualified, "*", "java_static_wildcard_import"
        else:
            module, _, name = qualified.rpartition(".")
            kind = "java_static_import"
    elif is_wildcard:
        module, name, kind = qualified, "*", "java_wildcard_import"
    else:
        module, name, kind = qualified, qualified.rsplit(".", 1)[-1], "java_import"
    return ImportRef(path, node.start_point.row + 1, module, name, 0, "", kind, "java")


def _members(body):
    for member in body.named_children:
        # Enum bodies wrap member declarations after the constant list.
        if member.type == "enum_body_declarations":
            yield from member.named_children
        else:
            yield member


def _collect_type(path: str, raw: bytes, node, parents: tuple[str, ...], symbols: list[Symbol]) -> None:
    item = _symbol(path, raw, node, _TYPE_KINDS[node.type], parents)
    if item is None:
        return
    symbols.append(item)
    parents = (*parents, item.name)
    body = node.child_by_field_name("body")
    if body is None:
        return
    for member in _members(body):
        if member.type in _TYPE_KINDS:
            _collect_type(path, raw, member, parents, symbols)
        elif member.type in _MEMBER_KINDS:
            item = _symbol(path, raw, member, _MEMBER_KINDS[member.type], parents)
            if item is not None:
                symbols.append(item)
        elif member.type in {"field_declaration", "constant_declaration"}:
            for declarator in member.children_by_field_name("declarator"):
                item = _symbol(path, raw, declarator, "field", parents)
                if item is not None:
                    symbols.append(item)


def extract_java(root_node, raw: bytes, path: str) -> tuple[str, list[Symbol], list[ImportRef]]:
    """Return the package name, named declarations, and import references.

    Qualified names are lexical names such as ``Outer.Inner.run``; the
    package is returned separately. Imports include statement line number,
    exact imported qualified type (or static owner), and import kind.
    """
    package = ""
    symbols: list[Symbol] = []
    imports: list[ImportRef] = []
    for child in root_node.named_children:
        if child.type == "package_declaration":
            identifier = _identifier_child(child)
            if identifier is not None:
                package = _qualified_identifier(raw, identifier)
        elif child.type == "import_declaration":
            reference = _import(path, raw, child)
            if reference is not None:
                imports.append(reference)
        elif child.type in _TYPE_KINDS:
            _collect_type(path, raw, child, (), symbols)
    return package, symbols, imports
