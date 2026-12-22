"""A safe expression language: own tokenizer, parser and evaluator.

Expressions appear in transform/condition nodes, e.g.::

    order.total > 100 and upper(customer.tier) == "GOLD"
    coalesce(nickname, first_name) + " <" + email + ">"

There is deliberately no ``eval()`` anywhere. The grammar only admits
literals, variable paths into the run context, arithmetic/comparison/
boolean operators, list literals, indexing, and a whitelist of pure
functions. Attribute access on Python objects, dunder names, imports,
lambdas and calls to anything outside the whitelist are rejected at
parse time, so a flow author cannot escape into the host process.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

MAX_EXPR_LEN = 2000
MAX_AST_NODES = 500


class ExpressionError(ValueError):
    """Raised for any parse or evaluation failure in an expression."""


# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------
_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<op>==|!=|<=|>=|[-+*/%<>()\[\],.?:])
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)


@dataclass(frozen=True)
class Token:
    kind: str
    text: str
    pos: int


def tokenize(source: str) -> list[Token]:
    if len(source) > MAX_EXPR_LEN:
        raise ExpressionError(f"expression too long (>{MAX_EXPR_LEN} chars)")
    tokens: list[Token] = []
    pos = 0
    while pos < len(source):
        m = _TOKEN_RE.match(source, pos)
        if not m:
            raise ExpressionError(f"unexpected character {source[pos]!r} at {pos}")
        pos = m.end()
        kind = m.lastgroup or ""
        if kind == "ws":
            continue
        tokens.append(Token(kind, m.group(), m.start()))
    tokens.append(Token("eof", "", len(source)))
    return tokens


# --------------------------------------------------------------------------
# AST
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Literal:
    value: Any


@dataclass(frozen=True)
class Name:
    name: str


@dataclass(frozen=True)
class Path:
    base: Any
    attr: str  # dict-key lookup only, never Python attribute access


@dataclass(frozen=True)
class Index:
    base: Any
    key: Any


@dataclass(frozen=True)
class Unary:
    op: str
    operand: Any


@dataclass(frozen=True)
class Binary:
    op: str
    left: Any
    right: Any


@dataclass(frozen=True)
class Ternary:
    cond: Any
    then: Any
    otherwise: Any


@dataclass(frozen=True)
class ListLiteral:
    items: tuple


@dataclass(frozen=True)
class Call:
    func: str
    args: tuple


FORBIDDEN_NAMES = {
    "import", "eval", "exec", "open", "compile", "__import__", "globals",
    "locals", "getattr", "setattr", "vars", "dir", "print",
    "lambda", "class", "def", "os", "sys", "subprocess",
}


def _check_name(name: str) -> None:
    if name.startswith("_") or "__" in name:
        raise ExpressionError(f"forbidden name: {name!r}")
    if name in FORBIDDEN_NAMES:
        raise ExpressionError(f"forbidden name: {name!r}")


# --------------------------------------------------------------------------
# Recursive-descent parser
#   ternary -> or ("?" ternary ":" ternary)?
#   or -> and ("or" and)* ; and -> not ("and" not)*
#   not -> "not" not | comparison
#   comparison -> additive (cmp additive)?
#   additive -> multiplicative (("+"|"-") multiplicative)*
#   multiplicative -> unary (("*"|"/"|"%") unary)*
#   unary -> "-" unary | postfix
#   postfix -> primary ("." name | "[" ternary "]")*
#   primary -> literal | name | name "(" args ")" | "(" ternary ")" | list
# --------------------------------------------------------------------------
class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0
        self.nodes = 0

    def peek(self) -> Token:
        return self.tokens[self.i]

    def advance(self) -> Token:
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def expect(self, text: str) -> Token:
        tok = self.advance()
        if tok.text != text:
            raise ExpressionError(f"expected {text!r}, got {tok.text!r} at {tok.pos}")
        return tok

    def _node(self, node: Any) -> Any:
        self.nodes += 1
        if self.nodes > MAX_AST_NODES:
            raise ExpressionError("expression too complex")
        return node

    def parse(self) -> Any:
        node = self.ternary()
        if self.peek().kind != "eof":
            raise ExpressionError(f"trailing input at {self.peek().pos}: {self.peek().text!r}")
        return node

    def ternary(self) -> Any:
        cond = self.or_expr()
        if self.peek().text == "?":
            self.advance()
            then = self.ternary()
            self.expect(":")
            otherwise = self.ternary()
            return self._node(Ternary(cond, then, otherwise))
        return cond

    def or_expr(self) -> Any:
        node = self.and_expr()
        while self.peek().text == "or":
            self.advance()
            node = self._node(Binary("or", node, self.and_expr()))
        return node

    def and_expr(self) -> Any:
        node = self.not_expr()
        while self.peek().text == "and":
            self.advance()
            node = self._node(Binary("and", node, self.not_expr()))
        return node

    def not_expr(self) -> Any:
        if self.peek().text == "not":
            self.advance()
            return self._node(Unary("not", self.not_expr()))
        return self.comparison()

    def comparison(self) -> Any:
        node = self.additive()
        if self.peek().text in ("==", "!=", "<", "<=", ">", ">="):
            op = self.advance().text
            node = self._node(Binary(op, node, self.additive()))
        return node

    def additive(self) -> Any:
        node = self.multiplicative()
        while self.peek().text in ("+", "-"):
            op = self.advance().text
            node = self._node(Binary(op, node, self.multiplicative()))
        return node

    def multiplicative(self) -> Any:
        node = self.unary()
        while self.peek().text in ("*", "/", "%"):
            op = self.advance().text
            node = self._node(Binary(op, node, self.unary()))
        return node

    def unary(self) -> Any:
        if self.peek().text == "-":
            self.advance()
            return self._node(Unary("-", self.unary()))
        return self.postfix()

    def postfix(self) -> Any:
        node = self.primary()
        while True:
            if self.peek().text == ".":
                self.advance()
                attr = self.advance()
                if attr.kind != "name":
                    raise ExpressionError(f"expected field name after '.' at {attr.pos}")
                _check_name(attr.text)
                node = self._node(Path(node, attr.text))
            elif self.peek().text == "[":
                self.advance()
                key = self.ternary()
                self.expect("]")
                node = self._node(Index(node, key))
            else:
                return node

    def primary(self) -> Any:
        tok = self.advance()
        if tok.kind == "number":
            value = float(tok.text) if "." in tok.text else int(tok.text)
            return self._node(Literal(value))
        if tok.kind == "string":
            body = tok.text[1:-1]
            body = body.replace("\\n", "\n").replace("\\t", "\t")
            body = body.replace('\\"', '"').replace("\\'", "'").replace("\\\\", "\\")
            return self._node(Literal(body))
        if tok.text == "(":
            node = self.ternary()
            self.expect(")")
            return node
        if tok.text == "[":
            items = []
            if self.peek().text != "]":
                items.append(self.ternary())
                while self.peek().text == ",":
                    self.advance()
                    items.append(self.ternary())
            self.expect("]")
            return self._node(ListLiteral(tuple(items)))
        if tok.kind == "name":
            if tok.text in ("true", "false"):
                return self._node(Literal(tok.text == "true"))
            if tok.text == "null":
                return self._node(Literal(None))
            _check_name(tok.text)
            if self.peek().text == "(":
                if tok.text not in FUNCTIONS:
                    raise ExpressionError(f"function not allowed: {tok.text!r}")
                self.advance()
                args = []
                if self.peek().text != ")":
                    args.append(self.ternary())
                    while self.peek().text == ",":
                        self.advance()
                        args.append(self.ternary())
                self.expect(")")
                return self._node(Call(tok.text, tuple(args)))
            return self._node(Name(tok.text))
        raise ExpressionError(f"unexpected token {tok.text!r} at {tok.pos}")


def parse(source: str) -> Any:
    return Parser(tokenize(source)).parse()


# --------------------------------------------------------------------------
# Whitelisted pure functions
# --------------------------------------------------------------------------
def _coalesce(*args: Any) -> Any:
    for a in args:
        if a is not None:
            return a
    return None


def _contains(haystack: Any, needle: Any) -> bool:
    if isinstance(haystack, (str, list, tuple)):
        return needle in haystack
    raise ExpressionError("contains() needs a string or list")


FUNCTIONS: dict[str, Any] = {
    "len": lambda x: len(x),
    "upper": lambda x: str(x).upper(),
    "lower": lambda x: str(x).lower(),
    "trim": lambda x: str(x).strip(),
    "abs": lambda x: abs(x),
    "min": lambda *a: min(a),
    "max": lambda *a: max(a),
    "round": lambda x, nd=0: round(x, int(nd)),
    "coalesce": _coalesce,
    "contains": _contains,
    "starts_with": lambda s, p: str(s).startswith(str(p)),
    "ends_with": lambda s, p: str(s).endswith(str(p)),
    "str": lambda x: "" if x is None else str(x),
    "number": lambda x: float(x),
}


# --------------------------------------------------------------------------
# Evaluator
# --------------------------------------------------------------------------
def evaluate(node: Any, context: dict[str, Any]) -> Any:
    if isinstance(node, Literal):
        return node.value
    if isinstance(node, Name):
        if node.name not in context:
            raise ExpressionError(f"unknown variable: {node.name!r}")
        return context[node.name]
    if isinstance(node, Path):
        base = evaluate(node.base, context)
        if base is None:
            return None
        if isinstance(base, dict):
            return base.get(node.attr)
        raise ExpressionError(
            f"field access .{node.attr} on {type(base).__name__} is not allowed; "
            "only object fields can be read"
        )
    if isinstance(node, Index):
        base = evaluate(node.base, context)
        key = evaluate(node.key, context)
        if isinstance(key, str):
            _check_name(key)
        try:
            if isinstance(base, dict):
                return base.get(key)
            if isinstance(base, (list, tuple)) and isinstance(key, int):
                return base[key]
        except IndexError as exc:
            raise ExpressionError(f"index out of range: {key}") from exc
        raise ExpressionError(f"cannot index {type(base).__name__}")
    if isinstance(node, ListLiteral):
        return [evaluate(i, context) for i in node.items]
    if isinstance(node, Unary):
        val = evaluate(node.operand, context)
        if node.op == "not":
            return not bool(val)
        return -val
    if isinstance(node, Ternary):
        branch = node.then if evaluate(node.cond, context) else node.otherwise
        return evaluate(branch, context)
    if isinstance(node, Call):
        fn = FUNCTIONS[node.func]
        args = [evaluate(a, context) for a in node.args]
        try:
            return fn(*args)
        except ExpressionError:
            raise
        except Exception as exc:  # wrong arity/type inside a whitelist fn
            raise ExpressionError(f"{node.func}(): {exc}") from exc
    if isinstance(node, Binary):
        if node.op == "and":
            return bool(evaluate(node.left, context)) and bool(evaluate(node.right, context))
        if node.op == "or":
            return bool(evaluate(node.left, context)) or bool(evaluate(node.right, context))
        left = evaluate(node.left, context)
        right = evaluate(node.right, context)
        try:
            if node.op == "+":
                if isinstance(left, str) or isinstance(right, str):
                    return str(left) + str(right)
                return left + right
            if node.op == "-":
                return left - right
            if node.op == "*":
                return left * right
            if node.op == "/":
                if right == 0:
                    raise ExpressionError("division by zero")
                return left / right
            if node.op == "%":
                if right == 0:
                    raise ExpressionError("modulo by zero")
                return left % right
            if node.op == "==":
                return left == right
            if node.op == "!=":
                return left != right
            if node.op == "<":
                return left < right
            if node.op == "<=":
                return left <= right
            if node.op == ">":
                return left > right
            if node.op == ">=":
                return left >= right
        except ExpressionError:
            raise
        except TypeError as exc:
            raise ExpressionError(f"bad operands for {node.op!r}: {exc}") from exc
    raise ExpressionError(f"unknown AST node: {node!r}")


def evaluate_source(source: str, context: dict[str, Any]) -> Any:
    """Parse and evaluate ``source`` against ``context`` (dicts/lists/scalars)."""
    return evaluate(parse(source), context)
