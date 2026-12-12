#!/usr/bin/env python3
"""rpyparse.py - turn Ren'Py .rpy source into a small statement tree.

Shared by the analyser (rpyreport.py) and the compiler (vncc.py) so the two never
disagree about what a statement is. Reads text only; never executes game code.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from rpyreport import (
    CHOICE_RE,
    CONFIG_PREFIXES,
    DEFAULT_IGNORE,
    PERSISTENT_RE,
    RENPY_API_RE,
    SAY_RE,
    SCREEN_CALL_RE,
    first_word,
    strip_comment,
)

CHARACTER_RE = re.compile(r'^(?P<var>[A-Za-z_]\w*)\s*=\s*Character\s*\((?P<args>.*)\)\s*$')
CHAR_NAME_RE = re.compile(r'^\s*_?\(\s*"([^"]*)"\s*\)|^\s*"([^"]*)"')

BLOCK_KINDS = {"label", "menu", "if", "elif", "else", "while", "for",
               "python", "init", "screen", "transform", "style", "image",
               "layeredimage", "translate"}


@dataclass
class Node:
    kind: str
    lineno: int
    source: str
    arg: str = ""          # payload: label name, image key, text, variable...
    cond: str = ""         # condition expression, for choice / if
    body: list = field(default_factory=list)
    branches: list = field(default_factory=list)   # if: [(cond, body), ..., (None, elsebody)]
    origin: str = ""       # file name


@dataclass
class Game:
    nodes: list
    characters: dict       # var -> display name
    defaults: dict         # var -> int
    files: list
    replaced: list
    dropped: list          # cosmetic statements we intentionally ignore
    refused: list          # (file, line, kind, text)


def _rows(path):
    """Yield (lineno, indent, text) for logical lines; skip docstrings."""
    in_doc = False
    with open(path, encoding="utf-8", errors="replace") as fh:
        for lineno, raw in enumerate(fh, 1):
            raw = raw.replace("\ufeff", "")
            line = strip_comment(raw)
            if not line.strip():
                continue
            indent = len(line) - len(line.lstrip(" "))
            text = line.strip()
            if text.count('"""') % 2 == 1:
                in_doc = not in_doc
                continue
            if in_doc:
                continue
            yield lineno, indent, text


def _classify(text: str):
    """Return (kind, arg, cond). Kinds mirror the compiler's opcodes."""
    if SCREEN_CALL_RE.match(text):
        return "unsupported", "call screen", ""

    kw = first_word(text)

    if kw in ("label",):
        return "label", text[len(kw):].strip().rstrip(":").strip(), ""
    if kw == "menu":
        return "menu", text[len(kw):].strip().rstrip(":").strip(), ""
    if kw in ("if", "elif", "while"):
        return kw, "", text[len(kw):].strip().rstrip(":").strip()
    if kw == "else":
        return "else", "", ""
    if kw in ("jump", "call"):
        return kw, text[len(kw):].strip().split()[0] if text[len(kw):].strip() else "", ""
    if kw == "return":
        return "return", "", ""
    if kw in ("scene", "show", "hide"):
        rest = text[len(kw):].strip()
        rest = re.sub(r"\s+with\s+[\w.]+$", "", rest)
        at = ""
        m = re.search(r"\s+at\s+(.+)$", rest)
        if m:
            at = m.group(1).strip().split(",")[0].strip()
            rest = rest[:m.start()]
        rest = re.sub(r"\s+as\s+[\w_]+$", "", rest)
        spec = rest.strip()
        if at:
            spec += "\x1f" + at
        return kw, spec, ""
    if kw == "with":
        return "with", text[len(kw):].strip(), ""
    if kw == "play" or kw == "queue":
        return "play", text, ""
    if kw == "stop":
        return "stop", text, ""
    if kw == "voice":
        return "voice", text, ""
    if kw == "pause":
        return "pause", text[len(kw):].strip(), ""
    if kw == "window":
        return "window", text[len(kw):].strip(), ""
    if kw == "pass":
        return "pass", "", ""
    if kw == "$":
        return "dollar", text[1:].strip(), ""
    if kw in ("define", "default"):
        rest = text[len(kw):].strip()
        if rest.split("=")[0].strip().startswith(CONFIG_PREFIXES):
            return "config", rest, ""
        if kw == "define":
            m = CHARACTER_RE.match(rest)
            if m:
                return "character", m.group("var") + "\0" + m.group("args"), ""
            return "define", rest, ""
        return "default", rest, ""
    if kw in ("python", "init", "screen", "transform", "style", "image",
              "layeredimage", "translate", "for", "while"):
        return "unsupported", kw, ""

    if RENPY_API_RE.search(text):
        return "unsupported", "renpy.*", ""

    m = CHOICE_RE.match(text)
    if m:
        return "choice", m.group("text"), (m.group("cond") or "").strip()

    m = SAY_RE.match(text)
    if m:
        who = (m.group("who") or "").strip()
        body = m.group("text")
        return ("say" if who else "narrate"), body, who

    return "unsupported", kw or "?", ""


def _build(path, fname, game: Game):
    """Parse one file into a node tree, appending diagnostics to `game`."""
    root: list = []
    stack = [(-1, root)]

    for lineno, indent, text in _rows(path):
        kind, arg, cond = _classify(text)

        if kind == "config":
            continue
        if kind == "character":
            var, args = arg.split("\0", 1)
            m = CHAR_NAME_RE.match(args.strip())
            name = (m.group(1) or m.group(2)) if m else var
            game.characters[var] = name
            continue
        if kind == "default":
            m = re.match(r'([A-Za-z_]\w*)\s*=\s*(.+)$', arg)
            if m:
                try:
                    game.defaults[m.group(1)] = int(eval(m.group(2), {"True": 1, "False": 0, "__builtins__": {}}))
                except Exception:
                    game.defaults[m.group(1)] = 0
            continue
        if kind in ("with", "pause", "window", "play", "stop", "voice"):
            game.dropped.append(f"{kind} ({fname}:{lineno})")
            continue
        if kind == "pass":
            continue

        while stack and indent <= stack[-1][0]:
            stack.pop()
        node = Node(kind=kind, lineno=lineno, source=text, arg=arg, cond=cond, origin=fname)

        if kind in ("unsupported",):
            game.refused.append((fname, lineno, arg, text))
        if kind == "dollar":
            if RENPY_API_RE.search(arg):
                game.refused.append((fname, lineno, "renpy.*", text))
                node.kind = "unsupported"
            elif PERSISTENT_RE.search(arg):
                node.kind = "unsupported"

        stack[-1][1].append(node)

        # block statements own the following more-indented lines
        is_block = text.endswith(":") or kind in ("python", "init")
        if is_block and kind in BLOCK_KINDS | {"unsupported"}:
            stack.append((indent, node.body))
        elif is_block and kind in ("label", "menu", "if", "elif", "else", "choice"):
            stack.append((indent, node.body))

    return root


def _merge_conditionals(body: list) -> list:
    """Fold consecutive if/elif/else siblings into a single `if` node."""
    out, i = [], 0
    while i < len(body):
        node = body[i]
        if node.kind == "if":
            branches = [(node.cond, _merge_conditionals(node.body))]
            i += 1
            while i < len(body) and body[i].kind in ("elif", "else"):
                sibling = body[i]
                if sibling.kind == "elif":
                    branches.append((sibling.cond, _merge_conditionals(sibling.body)))
                else:
                    branches.append((None, _merge_conditionals(sibling.body)))
                i += 1
            node.branches = branches
            node.body = []
            out.append(node)
            continue
        node.body = _merge_conditionals(node.body)
        out.append(node)
        i += 1
    return out


def load_game(game_dir: str, ignore=None) -> Game:
    ignore = list(DEFAULT_IGNORE if ignore is None else ignore)
    game_dir = os.path.abspath(game_dir)
    rpy = sorted(f for f in os.listdir(game_dir) if f.endswith(".rpy"))
    if not rpy:
        raise SystemExit(f"no .rpy files in {game_dir}; a .rpyc-only game needs unrpyc first")

    game = Game(nodes=[], characters={}, defaults={}, files=[], replaced=[],
                dropped=[], refused=[])
    for fname in rpy:
        if fname in ignore:
            game.replaced.append(fname)
            continue
        game.files.append(fname)
        game.nodes.extend(_build(os.path.join(game_dir, fname), fname, game))

    game.nodes = _merge_conditionals(game.nodes)
    return game


if __name__ == "__main__":
    import sys
    g = load_game(sys.argv[1] if len(sys.argv) > 1 else ".")
    print(f"files: {g.files}")
    print(f"characters: {g.characters}")
    print(f"defaults: {g.defaults}")
    print(f"dropped: {len(g.dropped)}  refused: {len(g.refused)}")
    for f, ln, kind, text in g.refused[:10]:
        print(f"  refused {f}:{ln} {kind}: {text[:60]}")
    kinds = {}
    def walk(nodes):
        for n in nodes:
            kinds[n.kind] = kinds.get(n.kind, 0) + 1
            walk(n.body)
            for _, b in n.branches:
                walk(b)
    walk(g.nodes)
    print(f"kinds: {sorted(kinds.items(), key=lambda kv: -kv[1])}")
