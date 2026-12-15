"""Code-aware chunking.

Python files are split with the stdlib `ast` module; other languages use tree-sitter
(via tree-sitter-language-pack) when available. Every chunk is a whole function,
method or class header with exact line numbers. Code between definitions (imports,
module-level statements) becomes "module" chunks. Unparseable files fall back to
overlapping line windows.
"""
from __future__ import annotations

import ast
import hashlib
import logging
import re
from dataclasses import asdict, dataclass

log = logging.getLogger(__name__)

MAX_CHUNK_LINES = 120
WINDOW_OVERLAP = 15


@dataclass
class Chunk:
    id: str
    path: str
    language: str
    kind: str            # function | method | class | module | section | text
    symbol: str | None   # e.g. "UserService.create_user"
    start_line: int      # 1-based, inclusive
    end_line: int        # inclusive
    text: str

    def to_dict(self) -> dict:
        return asdict(self)

    def embedding_text(self) -> str:
        header = f"File: {self.path}\nLanguage: {self.language}\n"
        if self.symbol:
            header += f"{self.kind.capitalize()}: {self.symbol}\n"
        header += f"Lines: {self.start_line}-{self.end_line}\n\n"
        return (header + self.text)[:6000]


# (start_line, end_line, symbol, kind)
Def = tuple[int, int, str, str]


# ---------------------------------------------------------------- Python (ast)
def _python_defs(source: str) -> list[Def] | None:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    defs: list[Def] = []
    func_types = (ast.FunctionDef, ast.AsyncFunctionDef)

    def visit(body: list[ast.stmt], prefix: str) -> None:
        for node in body:
            if not isinstance(node, (*func_types, ast.ClassDef)):
                continue
            start = min([d.lineno for d in node.decorator_list] + [node.lineno])
            end = node.end_lineno or node.lineno
            name = prefix + node.name
            if isinstance(node, ast.ClassDef):
                before = len(defs)
                visit(node.body, name + ".")
                children = defs[before:]
                header_end = min(c[0] for c in children) - 1 if children else end
                defs.insert(before, (start, max(start, header_end), name, "class"))
            else:
                defs.append((start, end, name, "method" if prefix else "function"))

    visit(tree.body, "")
    return defs


# ---------------------------------------------------------- tree-sitter (others)
TS_LANGUAGES = {
    "javascript": "javascript", "typescript": "typescript", "tsx": "tsx", "java": "java",
    "go": "go", "rust": "rust", "c": "c", "cpp": "cpp", "csharp": "csharp",
    "ruby": "ruby", "php": "php", "kotlin": "kotlin", "swift": "swift", "scala": "scala",
}
CLASS_TYPES = {
    "class_declaration", "class_definition", "class_specifier", "struct_specifier",
    "interface_declaration", "enum_declaration", "struct_item", "enum_item", "impl_item",
    "trait_item", "class", "module", "object_declaration", "trait_definition",
    "object_definition", "record_declaration", "abstract_class_declaration",
    "struct_declaration", "protocol_declaration",
}
FUNC_TYPES = {
    "function_declaration", "function_definition", "method_definition",
    "method_declaration", "function_item", "constructor_declaration", "method",
    "singleton_method", "generator_function_declaration", "arrow_function_declaration",
}
CONTAINER_TYPES = {
    "program", "source_file", "translation_unit", "compilation_unit", "export_statement",
    "class_body", "declaration_list", "field_declaration_list", "body_statement",
    "namespace_definition", "namespace_declaration", "template_declaration",
    "enum_body", "interface_body", "object_body", "class_member_declarations",
    "file_scoped_namespace_declaration", "package_declaration", "type_declaration",
    "decorated_definition", "statement_block", "template_body", "companion_object",
    # C/C++: header guards (#ifndef ... #endif) and extern "C" { } wrap whole files
    "preproc_ifdef", "preproc_if", "preproc_else", "preproc_elif", "linkage_specification",
}
VAR_DECL_TYPES = {"lexical_declaration", "variable_declaration"}
FUNC_VALUE_TYPES = {"arrow_function", "function_expression", "function", "generator_function"}

_parsers: dict[str, object] = {}


def _get_parser(language: str):
    if language not in _parsers:
        try:
            from tree_sitter_language_pack import get_parser

            _parsers[language] = get_parser(TS_LANGUAGES[language])
        except Exception as e:  # missing grammar / package
            log.warning("tree-sitter unavailable for %s: %s", language, e)
            _parsers[language] = None
    return _parsers[language]


# The node that holds the bare name at the end of a C/C++ declarator.
DECLARED_NAME_TYPES = {"identifier", "field_identifier", "type_identifier", "qualified_identifier",
                       "destructor_name", "operator_name", "template_function", "operator_cast"}


def _node_name(node) -> str | None:
    """The name a definition node declares. Grammars store it in three different ways."""
    name = node.child_by_field_name("name")             # most languages label it
    if name is not None:
        return _clean_name(name)
    decl = node.child_by_field_name("declarator")       # C/C++: `int *total(int a)`, the name is
    while decl is not None:                             # wrapped in pointer/reference/function parts
        if decl.type in DECLARED_NAME_TYPES:
            return _clean_name(decl)
        inner = decl.child_by_field_name("declarator")
        if inner is None:                               # references and brackets don't label the inside
            inner = next((c for c in decl.named_children
                          if c.type in DECLARED_NAME_TYPES or c.type.endswith("declarator")), None)
        decl = inner
    for child in node.named_children:                   # Kotlin labels nothing: its first plain name
        if child.type in ("simple_identifier", "type_identifier"):
            return _clean_name(child)
    # Last, because in C/C++ this is the return type ("int"). Rust's `impl Cart` needs it.
    owner = node.child_by_field_name("type")
    return _clean_name(owner) if owner is not None and node.child_by_field_name("declarator") is None else None


def _clean_name(node) -> str:
    """`Box<T>::get` -> `Box.get`, so C++ members look like methods in every other language."""
    text = " ".join(node.text.decode("utf-8", "replace").split())
    if node.type == "operator_cast":
        return text.split("(")[0].strip()
    if "::" in text:
        head, _, last = text.rpartition("::")
        head = re.sub(r"<.*>", "", head)
        text = f"{head}.{last}".replace("::", ".").lstrip(".")
    return text


def _treesitter_defs(source: str, language: str) -> list[Def] | None:
    parser = _get_parser(language) if language in TS_LANGUAGES else None
    if parser is None:
        return None
    try:
        tree = parser.parse(source.encode("utf-8"))
    except Exception:
        return None
    defs: list[Def] = []

    def lines(node) -> tuple[int, int]:
        return node.start_point[0] + 1, node.end_point[0] + 1

    def walk(node, prefix: str, depth: int) -> None:
        if depth > 12:
            return
        for child in node.named_children:
            t = child.type
            if t in CLASS_TYPES:
                name = prefix + (_node_name(child) or "<anonymous>")
                start, end = lines(child)
                before = len(defs)
                walk(child, name + ".", depth + 1)
                children = defs[before:]
                header_end = min(c[0] for c in children) - 1 if children else end
                defs.insert(before, (start, max(start, header_end), name, "class"))
            elif t in FUNC_TYPES:
                name = prefix + (_node_name(child) or "<anonymous>")
                start, end = lines(child)
                defs.append((start, end, name, "method" if "." in name else "function"))
            elif t in VAR_DECL_TYPES:
                # const handler = () => {...}
                for decl in child.named_children:
                    value = decl.child_by_field_name("value")
                    if value is not None and value.type in FUNC_VALUE_TYPES:
                        name = prefix + (_node_name(decl) or "<anonymous>")
                        start, end = lines(child)
                        defs.append((start, end, name, "function"))
            elif t in CONTAINER_TYPES or t.endswith("_body"):
                walk(child, prefix, depth + 1)

    walk(tree.root_node, "", 0)
    return defs


# ------------------------------------------------------------- assembly
def _make_id(path: str, start: int, end: int, n: int) -> str:
    return hashlib.sha1(f"{path}:{start}:{end}:{n}".encode()).hexdigest()[:20]


def _windows(start: int, end: int) -> list[tuple[int, int]]:
    """Split [start, end] into windows of MAX_CHUNK_LINES with overlap."""
    if end - start + 1 <= MAX_CHUNK_LINES:
        return [(start, end)]
    out, s = [], start
    while s <= end:
        e = min(end, s + MAX_CHUNK_LINES - 1)
        out.append((s, e))
        if e == end:
            break
        s = e - WINDOW_OVERLAP + 1
    return out


def _markdown_defs(lines: list[str]) -> list[Def]:
    heads = [i + 1 for i, l in enumerate(lines) if re.match(r"^#{1,4}\s", l)]
    defs = []
    for n, h in enumerate(heads):
        end = heads[n + 1] - 1 if n + 1 < len(heads) else len(lines)
        defs.append((h, end, lines[h - 1].lstrip("#").strip()[:80], "section"))
    return defs


def chunk_file(path: str, source: str, language: str) -> list[Chunk]:
    lines = source.splitlines()
    total = len(lines)
    if total == 0 or not source.strip():
        return []

    defs: list[Def] | None = None
    if language == "python":
        defs = _python_defs(source)
    elif language in TS_LANGUAGES:
        defs = _treesitter_defs(source, language)
    elif language == "markdown":
        defs = _markdown_defs(lines)
    defs = sorted(defs or [], key=lambda d: (d[0], d[1]))

    # Find uncovered lines and turn them into module-level chunks.
    covered = [False] * (total + 2)
    for s, e, _, _ in defs:
        for i in range(max(1, s), min(total, e) + 1):
            covered[i] = True
    gap_kind = "text" if language in ("markdown", "text", "json", "yaml") else "module"
    gaps: list[Def] = []
    i = 1
    while i <= total:
        if covered[i]:
            i += 1
            continue
        j = i
        while j + 1 <= total and not covered[j + 1]:
            j += 1
        if any(lines[k - 1].strip() for k in range(i, j + 1)):
            gaps.append((i, j, None, gap_kind))  # type: ignore[arg-type]
        i = j + 1

    chunks: list[Chunk] = []
    for s, e, symbol, kind in sorted(defs + gaps, key=lambda d: d[0]):
        windows = _windows(s, min(e, total))
        for part, (ws, we) in enumerate(windows):
            text = "\n".join(lines[ws - 1 : we])
            if not text.strip():
                continue
            sym = symbol
            if symbol and len(windows) > 1:
                sym = f"{symbol} (part {part + 1}/{len(windows)})"
            chunks.append(
                Chunk(
                    id=_make_id(path, ws, we, len(chunks)), path=path, language=language,
                    kind=kind, symbol=sym, start_line=ws, end_line=we, text=text,
                )
            )
    return chunks
