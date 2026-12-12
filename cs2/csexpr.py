#!/usr/bin/env python3
"""csexpr.py - evaluator ekspresi ChoiceScript (port dari mesin asli).

Semantik diambil langsung dari sumber mesin ChoiceScript yang tertanam di HTML
game (Scene.prototype.evaluateExpr, Scene.operators, num(), bool(), functions),
bukan dari dokumentasi atau dugaan. Yang mengejutkan dan wajib dipertahankan:

  - TIDAK ada presedensi operator: `2*3+4` adalah error, bukan 10.
    Beberapa operator hanya sah bila diberi tanda kurung.
  - TIDAK ada operator unary: `-3`, `-x`, `!x` semuanya error.
  - Pembagian memakai pecahan: 7/2 = 3.5 (bukan 3 seperti integer division).
  - `%+`/`%-` adalah fairmath: hasil di-floor (naik) atau di-ceil (turun), dibatasi 1..99.
  - `=` membandingkan longgar (5 = "5" benar), `!=` juga longgar.
  - `<`, `>`, `<=`, `>=` memaksa angka dan gagal untuk teks ("x" < "y" error).
  - bool() ketat: hanya boolean atau "true"/"false"; angka 0/1 bukan boolean.
  - num() memakai parseFloat: "5abc" bernilai 5.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any


class ExprError(Exception):
    pass


@dataclass
class Tok:
    name: str
    value: Any


# Angka tanpa tanda: mesin asli tidak punya operator unary, jadi "-3" adalah error.
NUM_RE = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
FUNC_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?=\()")
VAR_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OPS = ["%+", "%-", "!=", "<=", ">=", "=", "<", ">", "+", "-", "*", "/", "^", "&", "#"]
WORD_OPS = {"and": "and", "or": "or", "modulo": "modulo"}


def parse_float(x: Any) -> float:
    """Tiruan parseFloat(): mengambil awalan numerik, bukan menolak seluruh teks."""
    s = str(x).strip() if not isinstance(x, bool) else ("1" if x else "0")
    m = re.match(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", s)
    if not m:
        raise ExprError(f"Not a number: {x}")
    v = float(m.group(0))
    if math.isinf(v):
        raise ExprError(f"Not finite {x}")
    return v


def js_num(x: Any) -> float:
    if isinstance(x, bool):
        raise ExprError(f"Not a number: {'true' if x else 'false'}")
    try:
        return parse_float(x)
    except ExprError:
        raise


def js_str(x: Any) -> str:
    """Tiruan String(x) JavaScript untuk angka/boolean/teks."""
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, float):
        if x.is_integer() and abs(x) < 1e21:
            return str(int(x))
        return repr(x)
    if x is None:
        return "undefined"
    return str(x)


def js_bool(x: Any) -> bool:
    if isinstance(x, bool):
        return x
    if isinstance(x, str):
        if x == "true":
            return True
        if x == "false":
            return False
    raise ExprError(f"Neither true nor false: {js_str(x)}")


def tokenize(s: str) -> list[Tok]:
    out: list[Tok] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == '"':
            j = i + 1
            buf = []
            while j < n:
                if s[j] == "\\" and j + 1 < n:
                    buf.append(s[j + 1])
                    j += 2
                    continue
                if s[j] == '"':
                    break
                buf.append(s[j])
                j += 1
            if j >= n:
                raise ExprError(f"Unterminated string in: {s}")
            out.append(Tok("STRING", "".join(buf)))
            i = j + 1
            continue
        if ch == "(":
            out.append(Tok("OPEN_PARENTHESIS", ch))
            i += 1
            continue
        if ch == ")":
            out.append(Tok("CLOSE_PARENTHESIS", ch))
            i += 1
            continue
        if ch == ",":
            out.append(Tok("COMMA", ch))
            i += 1
            continue
        if ch == "[":
            out.append(Tok("OPEN_BRACKET", ch))
            i += 1
            continue
        if ch == "]":
            out.append(Tok("CLOSE_BRACKET", ch))
            i += 1
            continue
        if ch == "{":
            out.append(Tok("OPEN_CURLY", ch))
            i += 1
            continue
        if ch == "}":
            out.append(Tok("CLOSE_CURLY", ch))
            i += 1
            continue
        m = FUNC_RE.match(s, i)
        if m and m.group(1).lower() not in WORD_OPS:
            out.append(Tok("FUNCTION", m.group(1).lower()))
            i = m.end()
            continue
        m = NUM_RE.match(s, i)
        if m and (ch.isdigit() or ch in "+-." ):
            # angka hanya boleh diawali tanda bila di posisi awal ekspresi
            if ch not in "+-" or not out:
                # Literal angka disimpan sebagai TEKS, sama seperti mesin asli:
                # ekspresi "100" menghasilkan string "100", bukan angka. Operator
                # yang mengubahnya jadi angka lewat num()/parseFloat.
                out.append(Tok("NUMBER", m.group(0)))
                i = m.end()
                continue
        for op in OPS:
            if s.startswith(op, i):
                out.append(Tok("OPERATOR", op))
                i += len(op)
                break
        else:
            m = VAR_RE.match(s, i)
            if not m:
                raise ExprError(f"Invalid expression at char {i}, unexpected: {ch}")
            word = m.group(0).lower()
            if word in WORD_OPS:
                out.append(Tok("OPERATOR", WORD_OPS[word]))
            else:
                out.append(Tok("VAR", word))
            i = m.end()
    return out


def js_loose_eq(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        if isinstance(a, bool) and isinstance(b, bool):
            return a == b
        num = a if not isinstance(a, bool) else (1 if a else 0)
        other = b if not isinstance(b, bool) else (1 if b else 0)
        try:
            return float(num) == float(other)
        except (TypeError, ValueError):
            return js_str(a) == js_str(b)
    if isinstance(a, (int, float)) and isinstance(b, str):
        try:
            return float(a) == float(b)
        except ValueError:
            return False
    if isinstance(b, (int, float)) and isinstance(a, str):
        try:
            return float(b) == float(a)
        except ValueError:
            return False
    return a == b


def js_mod(a: float, b: float) -> float:
    if b == 0:
        return float("nan")
    return math.fmod(a, b)


class Evaluator:
    def __init__(self, vars: dict[str, Any] | None = None):
        self.vars = {str(k).lower(): v for k, v in (vars or {}).items()}

    # --- nilai ---------------------------------------------------------------
    def get_var(self, name: str) -> Any:
        key = str(name).lower()
        if key == "true":
            return True
        if key == "false":
            return False
        if key in self.vars:
            return self.vars[key]
        raise ExprError(f"Non-existent variable '{key}'")

    def num(self, v: Any) -> float:
        if isinstance(v, bool):
            raise ExprError(f"Not a number: {'true' if v else 'false'}")
        return parse_float(v)

    # --- operator ------------------------------------------------------------
    def apply(self, op: str, a: Any, b: Any) -> Any:
        if op == "+":
            return self.num(a) + self.num(b)
        if op == "-":
            return self.num(a) - self.num(b)
        if op == "*":
            return self.num(a) * self.num(b)
        if op == "/":
            d = self.num(b)
            if d == 0:
                raise ExprError("can't divide by zero")
            return self.num(a) / d
        if op == "^":
            return math.pow(self.num(a), self.num(b))
        if op == "&":
            return js_str(a) + js_str(b)
        if op == "#":
            s = js_str(a)
            idx = int(self.num(b))
            if idx < 1:
                raise ExprError(f"There is no character at position {idx}")
            if idx > len(s):
                raise ExprError(f"There is no character at position {idx}")
            return s[idx - 1]
        if op in ("%+", "%-"):
            v1 = self.num(a)
            v2 = self.num(b)
            if op == "%-":
                v2 = 0 - v2
            if not (0 <= v1 <= 100):
                raise ExprError(f"Can't fairAdd to non-percentile value: {v1}")
            if v2 > 0:
                value = math.floor(v1 + v2 * ((100 - v1) / 100))
                return float(min(99, value))
            value = math.ceil(v1 - (0 - v2) * (v1 / 100))
            return float(max(1, value))
        if op == "=":
            return js_loose_eq(a, b) or js_str(a) == js_str(b)
        if op == "!=":
            return not (js_loose_eq(a, b) or js_str(a) == js_str(b))
        if op == "<":
            return self.num(a) < self.num(b)
        if op == ">":
            return self.num(a) > self.num(b)
        if op == "<=":
            return self.num(a) <= self.num(b)
        if op == ">=":
            return self.num(a) >= self.num(b)
        if op == "and":
            return js_bool(a) and js_bool(b)
        if op == "or":
            return js_bool(a) or js_bool(b)
        if op == "modulo":
            return js_mod(self.num(a), self.num(b))
        raise ExprError(f"Unknown operator {op}")

    # --- tata bahasa ---------------------------------------------------------
    def eval_expr(self, stack: list[Tok], close: str | None = None) -> Any:
        if not stack:
            raise ExprError("no expression specified")
        value = self.value_token(stack)
        if not stack:
            if close:
                raise ExprError(f"Invalid expression, expected {close}")
            return value
        tok = stack.pop(0)
        if close and tok.name == close:
            return value
        if tok.name != "OPERATOR":
            raise ExprError(f"Invalid expression, expected OPERATOR, was: {tok.name}")
        if not stack:
            raise ExprError(f"Invalid expression, expected something after a {tok.value}")
        rhs = self.value_token(stack)
        result = self.apply(tok.value, value, rhs)
        if close:
            if not stack:
                raise ExprError(f"Invalid expression, expected {close}")
            t2 = stack.pop(0)
            if t2.name != close:
                raise ExprError(f"Invalid expression, expected {close}, was: {t2.name}")
            return result
        if stack:
            t2 = stack.pop(0)
            raise ExprError(f"Invalid expression, expected no more tokens, found: {t2.name}")
        return result

    def interpolate(self, text: str) -> Any:
        """Teks dengan ${...} -> nilai. Mesin asli mengisi ${} di dalam string juga."""
        if "${" not in text:
            return text
        out = []
        i = 0
        while i < len(text):
            j = text.find("${", i)
            if j < 0:
                out.append(text[i:])
                break
            out.append(text[i:j])
            depth = 0
            k = j + 2
            while k < len(text):
                if text[k] == "{":
                    depth += 1
                elif text[k] == "}":
                    if depth == 0:
                        break
                    depth -= 1
                k += 1
            if k >= len(text):
                raise ExprError(f"Unterminated ${{...}} in string: {text}")
            toks = tokenize(text[j + 2:k])
            out.append(js_str(self.eval_expr(toks)))
            i = k + 1
        return "".join(out)

    def var_by_name(self, value: Any) -> Any:
        return self.get_var(js_str(value))

    def path_value(self, base: str, stack: list[Tok]) -> Any:
        """`base[s1][s2]` -> variabel bernama base_s1_s2 (pemisah garis bawah)."""
        name = base
        while stack and stack[0].name in ("OPEN_BRACKET", "OPEN_CURLY"):
            close = "CLOSE_BRACKET" if stack[0].name == "OPEN_BRACKET" else "CLOSE_CURLY"
            stack.pop(0)
            seg = self.eval_expr(stack, close)
            name += "_" + js_str(seg)
        return self.get_var(name)

    def value_token(self, stack: list[Tok]) -> Any:
        tok = stack.pop(0)
        if tok.name == "OPEN_PARENTHESIS":
            return self.eval_expr(stack, "CLOSE_PARENTHESIS")
        if tok.name == "OPEN_CURLY":
            name = self.eval_expr(stack, "CLOSE_CURLY")
            return self.get_var(js_str(name))
        if tok.name == "FUNCTION":
            if not stack or stack[0].name != "OPEN_PARENTHESIS":
                raise ExprError(f"Invalid expression, expected OPEN_PARENTHESIS after {tok.value}")
            stack.pop(0)
            arg = self.eval_expr(stack, "CLOSE_PARENTHESIS")
            return self.call(tok.value, arg)
        if tok.name == "NUMBER":
            return tok.value
        if tok.name == "STRING":
            return self.interpolate(tok.value)
        if tok.name == "VAR":
            if stack and stack[0].name in ("OPEN_BRACKET", "OPEN_CURLY"):
                return self.path_value(tok.value, stack)
            return self.get_var(tok.value)
        raise ExprError(f"Invalid expression, unexpected token {tok.name} [{tok.value}]")

    def call(self, name: str, arg: Any) -> Any:
        if name == "not":
            return not js_bool(arg)
        if name == "round":
            # JS Math.round(x) === Math.floor(x + 0.5) untuk semua x:
            # round(-0.5) = 0, round(-2.5) = -2 (bukan -3).
            return float(math.floor(self.num(arg) + 0.5))
        if name == "length":
            return float(len(js_str(arg)))
        if name == "log":
            return math.log10(self.num(arg))
        if name == "timestamp":
            raise ExprError("timestamp() tidak didukung di perangkat")
        raise ExprError(f"Unknown function {name}")

    # --- API -----------------------------------------------------------------
    def value(self, expr: str) -> Any:
        return self.eval_expr(tokenize(expr))

    def condition(self, expr: str) -> bool:
        return js_bool(self.value(expr))


def main() -> int:
    import argparse
    import json

    ap = argparse.ArgumentParser(description="Evaluasi ekspresi ChoiceScript")
    ap.add_argument("expr")
    ap.add_argument("--vars", default="{}")
    ap.add_argument("--cond", action="store_true")
    args = ap.parse_args()
    ev = Evaluator(json.loads(args.vars))
    try:
        out = ev.condition(args.expr) if args.cond else ev.value(args.expr)
        print(json.dumps({"ok": True, "value": out}))
        return 0
    except ExprError as e:
        print(json.dumps({"ok": False, "error": str(e)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
