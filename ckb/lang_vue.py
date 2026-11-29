"""Conservative Vue SFC block extraction with original-file citations.

HTML locates top-level language blocks; the existing JS/TS grammars parse
their script bodies. Vue interpolation is masked only in HTML text, keeping
every byte offset and newline. This is not a Vue compiler or runtime resolver.
"""

from __future__ import annotations

import html
import re
import hashlib
from bisect import bisect_left
from dataclasses import replace
from pathlib import PurePosixPath

from .lang_ecmascript import extract_ecmascript
from .structure import ForeignModule, ForeignStructure, ImportRef, Symbol, VUE_SCRIPT_FINGERPRINT


_TAG_START = re.compile(rb"<(/?)([A-Za-z][A-Za-z0-9_.:-]*)")
_TEMPLATE_END = re.compile(rb"</template\s*>", re.IGNORECASE)
_SCRIPT_VARIANTS = {"": "javascript", "js": "javascript", "javascript": "javascript",
                    "jsx": "javascript", "ts": "typescript", "typescript": "typescript", "tsx": "tsx"}


def _tag_end(source: bytes, start: int) -> int | None:
    quote = 0
    for position in range(start, len(source)):
        value = source[position]
        if quote:
            if value == quote:
                quote = 0
        elif value in (34, 39):
            quote = value
        elif value == 62:  # >
            return position + 1
    # An unterminated tag consumes the rest of the file; callers must not
    # rescan the same suffix from every following byte.
    return None


def _simple_interpolation(expression: bytes) -> bool:
    """Check that the first delimiter is not in an obviously ambiguous expression.

    This is not a JS lexer: quoted strings are tracked to avoid mistaking a
    delimiter in a string for a reliable boundary. Template strings, comments
    and slash syntax outside strings are deliberately not interpreted.
    """
    quote = 0
    escaped = False
    delimiters: list[int] = []
    for value in expression:
        if quote:
            if escaped:
                escaped = False
            elif value == 92:  # backslash
                escaped = True
            elif value == quote:
                quote = 0
        elif value in (34, 39):
            quote = value
        elif value in (47, 96):  # slash or template literal
            return False
        elif value in (40, 91, 123):  # (, [, {
            delimiters.append({40: 41, 91: 93, 123: 125}[value])
        elif value in (41, 93, 125):
            if not delimiters or delimiters.pop() != value:
                return False
    return not quote and not delimiters


def _mask_interpolations(source: bytes) -> tuple[bytes, bool]:
    """Return byte-preserving masked HTML and template-evidence reliability."""
    masked = bytearray(source)
    reliable = True
    # Delimiter positions are collected once (lazily, on the first opener) so
    # no opener ever re-scans the remaining suffix. A per-opener find/search
    # is quadratic both when no "}}" exists and when every "}}" sits behind a
    # "</template>"; binary search over the sorted positions keeps any input
    # O(n log n) overall.
    closings: list[int] | None = None
    template_ends: list[int] = []
    i = 0
    while i < len(source):
        if source.startswith(b"<!--", i):
            end = source.find(b"-->", i + 4)
            i = len(source) if end < 0 else end + 3
            continue
        if source.startswith(b"{{", i):
            if closings is None:
                closings = []
                position = source.find(b"}}")
                while position >= 0:
                    closings.append(position)
                    position = source.find(b"}}", position + 1)
                template_ends = [match.start() for match in _TEMPLATE_END.finditer(source)]
            closing_at = bisect_left(closings, i + 2)
            end = closings[closing_at] if closing_at < len(closings) else -1
            block_at = bisect_left(template_ends, i + 2)
            # A "</template>" match never contains "}", so it cannot span the
            # closing delimiter: comparing start positions is equivalent to
            # searching the bounded range [i + 2, end).
            if end >= 0 and (block_at == len(template_ends) or template_ends[block_at] >= end):
                reliable &= _simple_interpolation(source[i + 2:end])
                end += 2
                for position in range(i, end):
                    if masked[position] not in (10, 13):
                        masked[position] = 32
                i = end
            else:
                # No closing delimiter remains, or an apparent closing block
                # precedes it. Do not run the mask across a closing block;
                # keep the original text but mark tag evidence unreliable.
                reliable = False
                i += 2
            continue
        match = _TAG_START.match(source, i)
        if match:
            name = match.group(2).lower()
            end = _tag_end(source, match.end())
            if end is None:
                # An unterminated tag consumes the remaining source. The HTML
                # is malformed, so any unmasked interpolation cannot be used
                # as reliable template evidence.
                reliable = False
                i = len(source)
                continue
            if not match.group(1) and name in {b"script", b"style"} and not source[i:end].rstrip().endswith(b"/>"):
                closing = re.compile(rb"</" + name + rb"\s*>", re.IGNORECASE).search(source, end)
                i = closing.end() if closing else len(source)
            else:
                i = end
            continue
        i += 1
    return bytes(masked), reliable


def mask_interpolations(source: bytes) -> bytes:
    """Replace complete `{{ ... }}` in HTML text, not script/style or tags."""
    return _mask_interpolations(source)[0]


def _text(source: bytes, node) -> str:
    return source[node.start_byte:node.end_byte].decode("utf-8")


def _tag_name(source: bytes, node) -> str:
    tag = next((child for child in node.named_children if child.type == "tag_name"), None)
    return _text(source, tag) if tag is not None else ""


def _attrs(source: bytes, node, *, strict: bool = True) -> dict[str, str | None]:
    values = {}
    for attr in node.named_children:
        if attr.type != "attribute":
            continue
        name_node = next((child for child in attr.named_children if child.type == "attribute_name"), None)
        if name_node is None:
            continue
        name = _text(source, name_node).lower()
        if strict and name in values:
            raise ValueError(f"duplicate block attribute {name!r} at line {attr.start_point.row + 1}")
        value_node = next((child for child in attr.named_children
                           if child.type in {"attribute_value", "quoted_attribute_value"}), None)
        value = _text(source, value_node) if value_node is not None else None
        if value is not None:
            if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                value = value[1:-1]
            value = html.unescape(value)
        values[name] = value
    return values


def _framing(source: bytes, node):
    """Verify explicit direct block boundaries before trusting its contents."""
    start = next((child for child in node.named_children
                  if child.type in {"start_tag", "self_closing_tag"}), None)
    if start is None or start.has_error or start.is_missing:
        raise ValueError(f"unreliable Vue block start at line {node.start_point.row + 1}")
    name = _tag_name(source, start).lower()
    if not name:
        raise ValueError(f"unnamed Vue block at line {node.start_point.row + 1}")
    end = next((child for child in reversed(node.named_children) if child.type == "end_tag"), None)
    if start.type == "self_closing_tag":
        if name in {"script", "style"} or node.has_error:
            raise ValueError(f"invalid self-closing {name} block at line {node.start_point.row + 1}")
        return name, start, None
    if (end is None or end.has_error or end.is_missing
            or _tag_name(source, end).lower() != name or end.start_byte < start.end_byte):
        raise ValueError(f"unreliable Vue {name} block end at line {node.start_point.row + 1}")
    return name, start, end


def _syntax_error(root_node, offset: int) -> ValueError:
    stack = [root_node]
    while stack:
        node = stack.pop()
        if node.is_error or node.is_missing:
            return ValueError(f"script syntax error at line {node.start_point.row + offset + 1}")
        if node.has_error:
            stack.extend(reversed(node.children))
    return ValueError(f"script syntax tree contains an error near line {offset + 1}")


def _template_references(source: bytes, template, setup_imports: list[ImportRef], path: str) -> list[ImportRef]:
    # Only direct, relative .vue imports in script setup provide a candidate
    # binding. A matching tag is additional evidence, not a runtime call.
    bindings: dict[str, set[ImportRef]] = {}
    for ref in setup_imports:
        binding = ref.alias or ref.name
        if (ref.kind not in {"import_default", "import_named"} or not binding or not binding[0].isupper()
                or not ref.module.startswith(("./", "../")) or not ref.module.lower().endswith(".vue")):
            continue
        kebab = re.sub(r"\B([A-Z])", r"-\1", binding).lower()
        for name in {binding, kebab}:
            bindings.setdefault(name, set()).add(ref)
    if not bindings or template.has_error:
        return []
    references = []
    stack = [template]
    while stack:
        node = stack.pop()
        if node.type != "element":
            continue
        start = next((child for child in node.named_children if child.type in {"start_tag", "self_closing_tag"}), None)
        if start is None or start.has_error:
            continue
        if "v-pre" in _attrs(source, start, strict=False):
            continue
        tag = _tag_name(source, start)
        matches = bindings.get(tag, ())
        if len(matches) == 1:
            ref = next(iter(matches))
            references.append(ImportRef(path, start.start_point.row + 1, ref.module, ref.name,
                                        0, tag, "vue_template_component", "vue"))
        stack.extend(reversed(node.named_children))
    return references


def analyze_vue(source: bytes, path: str, parser_type, grammar, load_grammar) -> ForeignStructure:
    """Analyze top-level SFC scripts and unambiguous template tag candidates."""
    def failed(message: str, available: bool = True) -> ForeignStructure:
        return ForeignStructure(ForeignModule(path, "vue", path, message, available), [], [])

    try:
        masked, reliable_interpolation = _mask_interpolations(source)
        root = parser_type(grammar).parse(masked).root_node
    except (ValueError, RuntimeError, RecursionError) as exc:
        return failed(f"Vue block parse failed: {exc}")
    symbols: list[Symbol] = []
    imports: list[ImportRef] = []
    setup_imports: list[ImportRef] = []
    template = None
    template_usable = False
    scripts: dict[bool, str] = {}
    external_script = False
    blocks = []
    try:
        for node in root.named_children:
            if node.type == "comment" or (node.type == "text" and not _text(source, node).strip()):
                continue
            if node.type not in {"element", "script_element", "style_element"}:
                raise ValueError(f"unreliable Vue top-level framing at line {node.start_point.row + 1}")
            name, start, end = _framing(source, node)
            attrs = _attrs(source, start)
            if name == "template":
                if template is not None:
                    raise ValueError("duplicate top-level template block")
                template = node
                template_usable = (attrs.get("lang") in {None, "", "html"} and "src" not in attrs
                                   and not node.has_error and reliable_interpolation)
                blocks.append(node)
                # Template internals are not JavaScript grammar evidence.
                continue
            if name != "script":
                # Style and custom language blocks remain text only.
                if name == "style" and node.has_error:
                    raise ValueError(f"unreliable style block at line {node.start_point.row + 1}")
                continue
            if node.has_error or end is None:
                raise ValueError(f"unreliable script block at line {node.start_point.row + 1}")
            setup = "setup" in attrs
            if setup in scripts:
                raise ValueError("duplicate top-level script setup block" if setup else "duplicate top-level script block")
            lang = (attrs.get("lang") or "").lower()
            variant = _SCRIPT_VARIANTS.get(lang)
            if variant is None:
                raise ValueError(f"unsupported Vue script language {lang!r} at line {start.start_point.row + 1}")
            scripts[setup] = variant
            blocks.append(node)
            body = source[start.end_byte:end.start_byte]
            if "src" in attrs:
                specifier = attrs["src"]
                if setup or not specifier or body.strip():
                    raise ValueError(f"invalid Vue script src block at line {start.start_point.row + 1}")
                external_script = True
                imports.append(ImportRef(path, start.start_point.row + 1, specifier, "", 0, "",
                                         "vue_script_src", "vue"))
                continue
            script_parser, script_grammar, error = load_grammar(variant)
            if error:
                return failed(f"Vue {variant} script: {error}", False)
            try:
                script_root = script_parser(script_grammar).parse(body).root_node
            except (ValueError, RuntimeError, RecursionError) as exc:
                raise ValueError(f"Vue script parse failed: {exc}") from exc
            offset = start.end_point.row
            if script_root.has_error:
                raise _syntax_error(script_root, offset)
            found_symbols, found_imports = extract_ecmascript(script_root, body, path, "vue")
            # Script-block attributes affect the lexical binding context even
            # when its JavaScript/TypeScript declaration bytes do not change.
            tag = source[start.start_byte:start.end_byte]
            symbols.extend(replace(item, start_line=item.start_line + offset, end_line=item.end_line + offset,
                                   declaration_start_line=item.declaration_start_line + offset,
                                   fingerprint=hashlib.sha256(tag + b"\0" + item.fingerprint.encode("ascii")).hexdigest(),
                                   fingerprint_kind=VUE_SCRIPT_FINGERPRINT)
                           for item in found_symbols)
            located = [replace(item, line=item.line + offset) for item in found_imports]
            imports.extend(located)
            if setup:
                setup_imports.extend(located)
        if not blocks:
            raise ValueError("Vue component has no indexed template or script block")
        if external_script and True in scripts:
            raise ValueError("Vue normal script src cannot be combined with a script setup block")
        if len(set(scripts.values())) > 1:
            raise ValueError("Vue normal and setup scripts use different grammar variants")
    except ValueError as exc:
        return failed(str(exc))

    # The file-stem marker is a navigation aid for an SFC, not a claim about
    # the component's declared/exported runtime name.
    first = min(node.start_point.row for node in blocks) + 1
    last = max(node.end_point.row + int(node.end_point.column != 0) for node in blocks)
    name = PurePosixPath(path).stem
    symbols.append(Symbol(path, name, name, "component", first, max(first, last), "vue"))
    if template is not None and template_usable:
        imports.extend(_template_references(source, template, setup_imports, path))
    return ForeignStructure(ForeignModule(path, "vue", path),
                            sorted(symbols, key=lambda item: (item.start_line, item.end_line, item.qualified_name)),
                            sorted(imports, key=lambda item: (item.line, item.module, item.kind, item.name, item.alias)))
