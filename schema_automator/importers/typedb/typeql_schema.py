"""Parse TypeDB 3.x ``define`` queries into a small type model; functions are kept by name only."""

import re
from dataclasses import dataclass, field
from typing import Optional, Union

KINDS = ("entity", "relation", "attribute")


class TypeQLParseError(ValueError):
    """Raised when the input is not a TypeQL schema definition this parser understands."""


@dataclass
class Annotations:
    """Annotations on a type or constraint; ``None`` marks an open bound in ``card`` and ``range``."""

    abstract: bool = False
    key: bool = False
    unique: bool = False
    card: Optional[tuple[int, Optional[int]]] = None
    regex: Optional[str] = None
    range: Optional[tuple[Optional[str], Optional[str]]] = None
    values: Optional[list[Union[str, int, float, bool]]] = None
    doc: Optional[str] = None
    other: list[str] = field(default_factory=list)

    def merge(self, more: "Annotations") -> None:
        for name in ("abstract", "key", "unique"):
            if getattr(more, name):
                setattr(self, name, True)
        for name in ("card", "regex", "range", "values", "doc"):
            if getattr(more, name) is not None:
                setattr(self, name, getattr(more, name))
        self.other.extend(o for o in more.other if o not in self.other)


@dataclass
class Owns:
    attribute: str
    annotations: Annotations = field(default_factory=Annotations)
    ordered: bool = False


@dataclass
class Plays:
    relation: str
    role: str
    annotations: Annotations = field(default_factory=Annotations)


@dataclass
class Relates:
    role: str
    specializes: Optional[str] = None
    annotations: Annotations = field(default_factory=Annotations)
    ordered: bool = False


@dataclass
class TypeDef:
    """One entity, relation or attribute type, merged across every statement that mentions it."""

    label: str
    kind: Optional[str] = None
    sup: Optional[str] = None
    annotations: Annotations = field(default_factory=Annotations)
    value_type: Optional[str] = None
    value_annotations: Annotations = field(default_factory=Annotations)
    owns: list[Owns] = field(default_factory=list)
    plays: list[Plays] = field(default_factory=list)
    relates: list[Relates] = field(default_factory=list)


@dataclass
class StructField:
    name: str
    value_type: str
    optional: bool = False


@dataclass
class StructDef:
    name: str
    fields: list[StructField] = field(default_factory=list)


@dataclass
class TypeQLSchema:
    types: dict[str, TypeDef] = field(default_factory=dict)
    structs: dict[str, StructDef] = field(default_factory=dict)
    functions: list[str] = field(default_factory=list)

    def of_kind(self, kind: str) -> list[TypeDef]:
        return [t for t in self.types.values() if t.kind == kind]


_TOKEN = re.compile(
    r"""
    (?P<ws>\s+|\#[^\n]*)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<var>\$[^\W\d][\w-]*|\$_)
  | (?P<ident>[^\W\d][\w-]*!?)
  | (?P<number>\d[\w:+-]*(?:\.(?!\.)[\w:+-]*)*)
  | (?P<range>\.\.)
  | (?P<arrow>->)
  | (?P<punct>[^\s\w])
    """,
    re.VERBOSE,
)


@dataclass
class _Token:
    kind: str
    text: str
    pos: int


def _tokenize(text: str) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if m is None:
            raise TypeQLParseError(f"Unexpected character {text[pos]!r} at {_where(text, pos)}")
        if m.lastgroup != "ws":
            tokens.append(_Token(m.lastgroup, m.group(), pos))
        pos = m.end()
    return tokens


def _where(text: str, pos: int) -> str:
    line = text.count("\n", 0, pos) + 1
    col = pos - (text.rfind("\n", 0, pos) + 1) + 1
    return f"line {line}, column {col}"


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "'": "'", "\\": "\\"}


def unescape_string(literal: str) -> str:
    """Decode a quoted TypeQL string literal."""
    body = literal[1:-1]
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), "\\" + m.group(1)), body)


def _regex_literal(literal: str) -> str:
    """Decode a ``@regex`` literal: TypeDB compiles it as written, so only the quote escape is undone."""
    return literal[1:-1].replace('\\"', '"')


def _scalar_literal(text: str) -> Union[str, int, float, bool]:
    if text[0] in "\"'":
        return unescape_string(text)
    if text in ("true", "false"):
        return text == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        return text


class _Parser:
    def __init__(self, text: str):
        self.text = text
        self.tokens = _tokenize(text)
        self.i = 0
        self.schema = TypeQLSchema()

    # -- token helpers

    def peek(self, offset: int = 0) -> Optional[_Token]:
        j = self.i + offset
        return self.tokens[j] if j < len(self.tokens) else None

    def at(self, *texts: str) -> bool:
        tok = self.peek()
        return tok is not None and tok.text in texts

    def next(self) -> _Token:
        tok = self.peek()
        if tok is None:
            raise TypeQLParseError("Unexpected end of input")
        self.i += 1
        return tok

    def expect(self, text: str) -> _Token:
        tok = self.next()
        if tok.text != text:
            raise self.error(f"expected {text!r}, found {tok.text!r}", tok)
        return tok

    def label(self) -> str:
        tok = self.next()
        if tok.kind != "ident":
            raise self.error(f"expected a type label, found {tok.text!r}", tok)
        return tok.text

    def error(self, message: str, tok: Optional[_Token] = None) -> TypeQLParseError:
        tok = tok or self.peek()
        where = _where(self.text, tok.pos) if tok else "end of input"
        return TypeQLParseError(f"{message} at {where}")

    # -- grammar

    def parse(self) -> TypeQLSchema:
        while self.peek() is not None:
            tok = self.peek()
            if tok.text == "define":
                self.next()
            elif tok.text in ("undefine", "redefine", "match", "insert", "delete", "update", "put", "fetch"):
                raise self.error(f"only define queries can be imported, found {tok.text!r}")
            elif tok.text == "fun":
                self.function()
            elif tok.text == "struct":
                self.struct()
            else:
                self.type_statement()
        for t in self.schema.types.values():
            if t.kind is None:
                raise TypeQLParseError(
                    f"Type {t.label!r} is constrained but never declared as entity, relation or attribute"
                )
        return self.schema

    def type_def(self, label: str) -> TypeDef:
        if label not in self.schema.types:
            self.schema.types[label] = TypeDef(label)
        return self.schema.types[label]

    def type_statement(self) -> None:
        kind = None
        if self.at(*KINDS):
            kind = self.next().text
        tok = self.peek()
        t = self.type_def(self.label())
        if kind:
            if t.kind and t.kind != kind:
                raise self.error(f"{t.label!r} is declared as both {t.kind} and {kind}", tok)
            t.kind = kind
        t.annotations.merge(self.annotations())
        first = True
        while not self.at(";"):
            if self.at(","):
                self.next()
            elif not first:
                raise self.error(f"expected ',' or ';', found {self.peek().text!r}")
            first = False
            self.constraint(t)
        self.expect(";")

    def constraint(self, t: TypeDef) -> None:
        tok = self.next()
        word = tok.text
        if word == "sub":
            t.sup = self.label()
            t.annotations.merge(self.annotations())
        elif word == "owns":
            attr = self.label()
            ordered = self.list_marker()
            t.owns.append(Owns(attr, self.annotations(), ordered))
        elif word == "plays":
            rel = self.label()
            self.expect(":")
            role = self.label()
            t.plays.append(Plays(rel, role, self.annotations()))
        elif word == "relates":
            role = self.label()
            ordered = self.list_marker()
            specializes = None
            if self.at("as"):
                self.next()
                specializes = self.label()
            t.relates.append(Relates(role, specializes, self.annotations(), ordered))
        elif word == "value":
            t.value_type = self.label()
            t.value_annotations.merge(self.annotations())
        elif word == "alias":
            self.label()
        elif word == "@":
            self.i -= 1
            t.annotations.merge(self.annotations())
        else:
            raise self.error(f"unexpected {word!r} in a definition of {t.label!r}", tok)

    def list_marker(self) -> bool:
        if self.at("[") and self.peek(1) is not None and self.peek(1).text == "]":
            self.i += 2
            return True
        return False

    def annotations(self) -> Annotations:
        ann = Annotations()
        while self.at("@"):
            self.next()
            name_tok = self.next()
            name = name_tok.text
            args: list[list[_Token]] = []
            if self.at("("):
                args = self.annotation_args()
            self.apply_annotation(ann, name, args, name_tok)
        return ann

    def annotation_args(self) -> list[list[_Token]]:
        self.expect("(")
        args: list[list[_Token]] = [[]]
        depth = 0
        while True:
            tok = self.next()
            if tok.text == "(":
                depth += 1
            elif tok.text == ")":
                if depth == 0:
                    break
                depth -= 1
            if tok.text == "," and depth == 0:
                args.append([])
            else:
                args[-1].append(tok)
        return [a for a in args if a]

    def apply_annotation(self, ann: Annotations, name: str, args: list[list[_Token]], tok: _Token) -> None:
        if name == "abstract":
            ann.abstract = True
        elif name == "key":
            ann.key = True
        elif name == "unique":
            ann.unique = True
        elif name == "card":
            ann.card = self.card_bounds(args, tok)
        elif name == "range":
            lo, hi = self.range_bounds(args)
            ann.range = (lo, hi)
        elif name == "regex":
            ann.regex = _regex_literal(self.single_string(args, tok))
        elif name == "doc":
            ann.doc = unescape_string(self.single_string(args, tok))
        elif name == "values":
            ann.values = [_scalar_literal("".join(self.raw(a))) for a in args]
        else:
            ann.other.append(name)

    def raw(self, toks: list[_Token]) -> list[str]:
        return [t.text for t in toks]

    def single_string(self, args: list[list[_Token]], tok: _Token) -> str:
        if len(args) != 1 or len(args[0]) != 1 or args[0][0].kind != "string":
            raise self.error(f"@{tok.text} takes one string argument", tok)
        return args[0][0].text

    def card_bounds(self, args: list[list[_Token]], tok: _Token) -> tuple[int, Optional[int]]:
        lo, hi = self.range_bounds(args)
        exact = not any(t.kind == "range" for t in args[0])
        try:
            if exact:
                return int(lo), int(lo)
            return int(lo or 0), (int(hi) if hi is not None else None)
        except (TypeError, ValueError):
            raise self.error("@card bounds must be integers", tok) from None

    def range_bounds(self, args: list[list[_Token]]) -> tuple[Optional[str], Optional[str]]:
        if len(args) != 1:
            raise self.error("expected one range argument")
        toks = args[0]
        split = next((k for k, t in enumerate(toks) if t.kind == "range"), None)
        if split is None:
            text = self.text[toks[0].pos : toks[-1].pos + len(toks[-1].text)]
            return text, None
        lo, hi = toks[:split], toks[split + 1 :]

        def span(part: list[_Token]) -> Optional[str]:
            if not part:
                return None
            return self.text[part[0].pos : part[-1].pos + len(part[-1].text)]

        return span(lo), span(hi)

    def struct(self) -> None:
        self.expect("struct")
        s = StructDef(self.label())
        self.expect(":")
        while True:
            name = self.label()
            self.expect("value")
            value_type = self.label()
            optional = False
            if self.at("?"):
                self.next()
                optional = True
            s.fields.append(StructField(name, value_type, optional))
            if self.at(";"):
                break
            self.expect(",")
            if self.at(";"):
                break  # the server writes a trailing comma
        self.expect(";")
        self.schema.structs[s.name] = s

    def function(self) -> None:
        self.expect("fun")
        self.schema.functions.append(self.label())
        depth = 0
        while True:
            tok = self.next()
            if tok.text in "({[" and tok.kind == "punct":
                depth += 1
            elif tok.text in ")}]" and tok.kind == "punct":
                depth -= 1
            elif tok.text == "return" and depth == 0:
                break
        while True:
            tok = self.next()
            if tok.text in "({[" and tok.kind == "punct":
                depth += 1
            elif tok.text in ")}]" and tok.kind == "punct":
                depth -= 1
            elif tok.text == ";" and depth == 0:
                return


def parse_typeql_schema(text: str) -> TypeQLSchema:
    """Parse TypeQL ``define`` queries; raises :class:`TypeQLParseError` on anything else."""
    return _Parser(text).parse()
