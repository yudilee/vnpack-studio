#!/usr/bin/env python3
"""vncc.py - compile a Ren'Py game directory into one .vnpack.

    python3 vncc.py path/to/game/ -o game.vnpack [--disasm out.txt]

Pipeline: rpyparse -> instruction emission -> frame enumeration -> asset baking
-> pack writing. Anything that would change what the player sees is either
compiled, reported as dropped (cosmetic), or refused with file:line.
"""

from __future__ import annotations

import argparse
import ast
import io
import json
import os
import re
import struct
import sys

from PIL import Image, ImageChops

from rpa import RpaArchive, RpaError
from rpyparse import Node, load_game

MAGIC = b"VNPK"
VERSION = 1
HEADER = 64
ASSET_ENTRY = 32
CHOICE_ENTRY = 16

OP_SAY, OP_FRAME, OP_SET, OP_ADD = 1, 2, 3, 4
OP_JUMP, OP_JZ, OP_JNZ, OP_MENU = 5, 6, 7, 8
OP_HALT, OP_NOP, OP_JEQ, OP_JNE = 9, 10, 11, 12
OP_CALL, OP_RET, OP_JLT, OP_JGE, OP_JGT, OP_JLE = 13, 14, 15, 16, 17, 18

# choice-entry condition operators
COND_NONE, COND_EQ, COND_NE, COND_LT, COND_GE, COND_GT, COND_LE = range(7)
COND_CODE = {"==": COND_EQ, "!=": COND_NE, "<": COND_LT, ">=": COND_GE,
             ">": COND_GT, "<=": COND_LE}
INVERT_CODE = {COND_EQ: COND_NE, COND_NE: COND_EQ, COND_LT: COND_GE,
               COND_GE: COND_LT, COND_GT: COND_LE, COND_LE: COND_GT}

SCREEN_W, SCREEN_H = 800, 480
BAND_Y, BAND_H = 340, 140

ASSET_STRUCT = "<IBHHBIIIIBBI"


def packbits(data: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        run = 1
        while i + run < n and data[i + run] == data[i] and run < 128:
            run += 1
        if run >= 3:
            out.append(257 - run)
            out.append(data[i])
            i += run
        else:
            start = i
            while i < n and i - start < 128:
                k = i + 1
                while k < n and data[k] == data[i] and k - i < 3:
                    k += 1
                if k - i >= 3:
                    break
                i = min(k, start + 128)
            out.append(i - start - 1)
            out.extend(data[start:i])
    return bytes(out)


def unpackbits(data: bytes, expected: int) -> bytes:
    out = bytearray()
    i = 0
    while i < len(data) and len(out) < expected:
        hdr = data[i]
        i += 1
        if hdr < 128:
            count = hdr + 1
            out.extend(data[i:i + count])
            i += count
        elif hdr > 128:
            count = 257 - hdr
            out.extend(bytes([data[i]]) * count)
            i += 1
    return bytes(out)


def image_to_gray4_planes(img: Image.Image) -> tuple[bytes, bytes, bytes]:
    """Quantize RGBA/L image to 4 e-ink tones and pack 3 differential MSB-first planes.

    Levels: 0=Black (0), 1=Dark Gray (85), 2=Light Gray (170), 3=White (255).
    Planes match CrossInk differential grayscale truth table:
      BW  (plane 0): bit 1 iff level == 3 (White)
      LSB (plane 1): bit 1 iff level == 1 (Dark Gray)
      MSB (plane 2): bit 1 iff level in (1, 2) (Dark or Light Gray)
    """
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        flat = Image.new("RGBA", img.size, (255, 255, 255, 255))
        flat.alpha_composite(img)
        img = flat
    gray = img.convert("L")
    pal = Image.new("P", (1, 1))
    palette = [0, 0, 0, 85, 85, 85, 170, 170, 170, 255, 255, 255] + [0, 0, 0] * 252
    pal.putpalette(palette)
    q = gray.convert("RGB").quantize(palette=pal, dither=Image.Dither.FLOYDSTEINBERG)
    w, h = q.size
    rb = (w + 7) // 8
    raw = q.tobytes()
    bw = bytearray(rb * h)
    lsb = bytearray(rb * h)
    msb = bytearray(rb * h)
    for y in range(h):
        row_off = y * w
        out_off = y * rb
        for xb in range(rb):
            b0 = b1 = b2 = 0
            x0 = xb * 8
            for bit in range(8):
                x = x0 + bit
                lv = raw[row_off + x] if x < w else 3
                m = 0x80 >> bit
                if lv == 3:
                    b0 |= m
                elif lv == 1:
                    b1 |= m
                    b2 |= m
                elif lv == 2:
                    b2 |= m
            bw[out_off + xb] = b0
            lsb[out_off + xb] = b1
            msb[out_off + xb] = b2
    return bytes(bw), bytes(lsb), bytes(msb)


def image_to_1bit(img: Image.Image) -> Image.Image:
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        flat = Image.new("RGBA", img.size, (255, 255, 255, 255))
        flat.alpha_composite(img)
        img = flat
    return img.convert("L").convert("1", dither=Image.Dither.FLOYDSTEINBERG)


def split_position(spec: str) -> tuple[str, str]:
    """Stage spec 'sylvie green normal\\x1fleft' -> ('sylvie green normal', 'left')."""
    if "\x1f" in spec:
        key, pos = spec.split("\x1f", 1)
        return key.strip(), pos.strip()
    return spec.strip(), ""


def _sprite_label(spec: str) -> str:
    key, pos = split_position(spec)
    return f"{key}@{pos}" if pos else key


class Assets:
    """Finds art in a loose images/ directory, declared .rpy transforms, or .rpa archives."""

    EXTS = (".png", ".jpg", ".jpeg", ".webp", ".PNG", ".JPG")
    IMG_DECL_RE = re.compile(r'^\s*image\s+([A-Za-z0-9_ ]+?)\s*=\s*(.+)$')
    QUOTED_PATH_RE = re.compile(r'["\'](images/[^"\']+)["\']')
    SOLID_RE = re.compile(r'Solid\(\s*["\'](#?[0-9A-Fa-f]{6,8})["\']')

    def __init__(self, game_dir: str):
        self.game_dir = game_dir
        self.img_dir = os.path.join(game_dir, "images")
        self.cache = {}
        self.missing = set()
        self.declared: dict[str, tuple[str, str]] = {}
        self.subfiles: dict[str, str] = {}
        frame_candidate = os.path.join(self.img_dir, "ui", "portrait_frame.png")
        self.portrait_frame_path = frame_candidate if os.path.isfile(frame_candidate) else None
        self.archives: list[RpaArchive] = []
        self.archive_errors: list[str] = []

        # Index declared `image <key> = ...` statements and nested files in images/.
        for root, _dirs, files in os.walk(game_dir):
            for fname in sorted(files):
                fpath = os.path.join(root, fname)
                if fname.lower().endswith(".rpy"):
                    try:
                        with open(fpath, encoding="utf-8", errors="replace") as fh:
                            for line in fh:
                                m = self.IMG_DECL_RE.match(line)
                                if not m:
                                    continue
                                key = " ".join(m.group(1).split())
                                expr = m.group(2).strip()
                                pm = self.QUOTED_PATH_RE.search(expr)
                                if pm:
                                    rel = pm.group(1)
                                    full = os.path.join(game_dir, rel)
                                    if "make_portrait_card" in expr:
                                        self.declared[key] = ("portrait", full)
                                    elif 'fit="cover"' in expr or "fit='cover'" in expr:
                                        self.declared[key] = ("cover", full)
                                    else:
                                        self.declared[key] = ("file", full)
                                else:
                                    sm = self.SOLID_RE.search(expr)
                                    if sm:
                                        self.declared[key] = ("solid", sm.group(1))
                    except OSError:
                        pass
                elif os.path.commonpath([self.img_dir, fpath]) == self.img_dir:
                    stem, ext = os.path.splitext(fname)
                    if ext in self.EXTS:
                        self.subfiles.setdefault(stem.lower(), fpath)

        for name in sorted(os.listdir(game_dir)):
            if not name.lower().endswith(".rpa"):
                continue
            try:
                self.archives.append(RpaArchive(os.path.join(game_dir, name)))
            except (RpaError, OSError) as exc:
                self.archive_errors.append(str(exc))

    def find(self, key: str):
        """Return ('file'|'cover'|'portrait', path), ('solid', hex), ('archive', ...), or None."""
        norm = " ".join(key.split())
        if norm in self.declared:
            kind, val = self.declared[norm]
            if kind == "solid" or os.path.exists(val):
                return (kind, val)
        for candidate in (key, key.replace(" ", "_"), key.replace(" ", "")):
            for ext in self.EXTS:
                path = os.path.join(self.img_dir, candidate + ext)
                if os.path.exists(path):
                    return ("file", path)
            low = candidate.lower()
            if low in self.subfiles:
                return ("file", self.subfiles[low])
        for archive in self.archives:
            for candidate in (key, key.replace(" ", "_"), key.replace(" ", "")):
                for ext in self.EXTS:
                    for prefix in ("images/", "game/images/", ""):
                        member = archive.find(prefix + candidate + ext)
                        if member:
                            return ("archive", (archive, member))
        return None

    def open_bytes(self, found) -> bytes:
        kind, target = found
        if kind in ("file", "cover", "portrait"):
            with open(target, "rb") as fh:
                return fh.read()
        archive, member = target
        return archive.read(member)

    @staticmethod
    def _fit_cover(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
        scale = max(target_w / im.width, target_h / im.height)
        rw = max(target_w, round(im.width * scale))
        rh = max(target_h, round(im.height * scale))
        im = im.resize((rw, rh), Image.LANCZOS)
        left = (rw - target_w) // 2
        top = (rh - target_h) // 2
        return im.crop((left, top, left + target_w, top + target_h))

    def load(self, key: str, role: str, grayscale: bool = False):
        cache_key = (key, role, grayscale)
        if cache_key in self.cache:
            return self.cache[cache_key]
        found = self.find(key)
        if not found:
            self.missing.add(key)
            self.cache[cache_key] = None
            return None

        kind, target = found
        if kind == "solid":
            hx = target.lstrip("#")
            r = int(hx[0:2], 16)
            g = int(hx[2:4], 16)
            b = int(hx[4:6], 16)
            im = Image.new("RGBA", (SCREEN_W, SCREEN_H), (r, g, b, 255))
        else:
            with Image.open(io.BytesIO(self.open_bytes(found))) as raw_im:
                im = raw_im.convert("RGBA")
                if kind == "portrait":
                    card_sz = 216
                    inner_sz = 200
                    art = self._fit_cover(im, inner_sz, inner_sz)
                    card = Image.new("RGBA", (card_sz, card_sz), (242, 240, 234, 255))
                    card.paste(art, ((card_sz - inner_sz) // 2, (card_sz - inner_sz) // 2))
                    if self.portrait_frame_path:
                        try:
                            with Image.open(self.portrait_frame_path) as fr:
                                frame = fr.convert("RGBA").resize((card_sz, card_sz), Image.LANCZOS)
                            card.alpha_composite(frame)
                        except OSError:
                            pass
                    else:
                        from PIL import ImageDraw
                        dr = ImageDraw.Draw(card)
                        dr.rectangle([0, 0, card_sz - 1, card_sz - 1], outline=(18, 18, 20, 255), width=3)
                        dr.rectangle([5, 5, card_sz - 6, card_sz - 6], outline=(90, 90, 90, 255), width=1)
                    im = card
                elif kind == "cover" or (role == "scene" and im.width >= SCREEN_W * 0.7):
                    im = self._fit_cover(im, SCREEN_W, SCREEN_H)
                elif role == "scene":
                    scale = min(SCREEN_W / im.width, SCREEN_H / im.height)
                    w, h = max(1, round(im.width * scale)), max(1, round(im.height * scale))
                    im = im.resize((w, h), Image.LANCZOS)
                else:
                    h = SCREEN_H
                    w = max(1, round(im.width * (SCREEN_H / im.height)))
                    im = im.resize((w, h), Image.LANCZOS)

        if grayscale:
            self.cache[cache_key] = (im, None)
        else:
            bits = image_to_1bit(im)
            mask = im.getchannel("A").point(lambda a: 255 if a >= 128 else 0).convert("1")
            self.cache[cache_key] = (bits, mask)
        return self.cache[cache_key]


ESH_CHAPTER_ORDER = [
    ("prologue", "Prologue — Blood in the Snow"),
    ("chapter01", "Origin Tale I — Blizzard"),
    ("chapter02", "Origin Tale II — Seven Freaks"),
    ("chapter03", "Ch. 1 — Winds of the Steppes"),
    ("chapter04", "Ch. 2 — Twin Killers"),
    ("chapter05", "Ch. 3 — Shooting Eagles"),
    ("chapter06", "Ch. 4 — Cliff Summit"),
    ("chapter07", "Ch. 5 — Joust for a Spouse"),
    ("chapter08", "Ch. 6 — Demonstrating Skill"),
    ("chapter09", "Ch. 7 — Iron Spear"),
    ("chapter10", "Ch. 8 — Enemies Meet"),
    ("chapter11", "Ch. 9 — Changchun"),
    ("chapter12", "Ch. 10 — Dragon Palms"),
]


def _load_esh_duels(game_dir: str) -> dict:
    duel_path = os.path.join(game_dir, "duel.rpy")
    if not os.path.isfile(duel_path):
        return {}
    try:
        src = open(duel_path, encoding="utf-8", errors="replace").read()
    except OSError:
        return {}
    m = re.search(r"DUEL_CONFIGS\s*=\s*\{", src)
    if not m:
        return {}
    start = m.end() - 1
    depth = 0
    in_str = None
    esc = False
    end = -1
    for i in range(start, len(src)):
        ch = src[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == in_str:
                in_str = None
        else:
            if ch in ("'", '"'):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
    if end < 0:
        return {}
    try:
        data = ast.literal_eval(src[start:end])
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class Compiler:
    COND_RE = re.compile(r'^(?P<neg>not\s+)?(?P<var>[A-Za-z_]\w*)\s*'
                         r'(?:(?P<op>==|!=|>=|<=|>|<)\s*(?P<val>-?\d+))?$')

    # to jump when a condition is FALSE, run the inverse comparison
    INVERSE = {"==": "!=", "!=": "==", "<": ">=", ">=": "<", ">": "<=", "<=": ">"}
    JUMP_OP = {"==": OP_JNE, "!=": OP_JEQ, "<": OP_JGE, ">=": OP_JLT,
               ">": OP_JLE, "<=": OP_JGT}

    def __init__(self, game, game_dir: str):
        self.game = game
        self.game_dir = game_dir
        self.esh_duels = _load_esh_duels(game_dir)
        self.assets = Assets(game_dir)
        self.strings = [""]
        self.string_ids = {"": 0}
        self.vars: list[str] = []
        self.var_ids: dict[str, int] = {}
        self.who = [""]
        self.who_ids = {"": 0}
        self.code: list[tuple[int, int, int]] = []
        self.choices: list[dict] = []
        self.labels: dict[str, int] = {}
        self.jump_patches: list[tuple[int, str]] = []
        self.source: list[dict] = []
        self.frames: list[dict] = []
        self.frame_ids: dict[tuple, int] = {}
        self.state = {"scene": None, "sprites": []}
        self.current_frame = None
        self.refused: list[str] = []
        self.warnings: list[str] = []
        self.dropped: list[str] = list(game.dropped)

    # -- symbols
    def s(self, text: str) -> int:
        if text not in self.string_ids:
            self.string_ids[text] = len(self.strings)
            self.strings.append(text)
        return self.string_ids[text]

    def v(self, name: str) -> int:
        if name not in self.var_ids:
            self.var_ids[name] = len(self.vars)
            self.vars.append(name)
        return self.var_ids[name]

    def w(self, name: str) -> int:
        if name not in self.who_ids:
            self.who_ids[name] = len(self.who)
            self.who.append(name)
        return self.s(name)

    # -- emission
    def emit(self, op: int, a: int = 0, b: int = 0, node: Node | None = None) -> int:
        pc = len(self.code)
        self.code.append((op, a & 0xFFFF, b & 0xFFFFFFFF))
        self.source.append({"pc": pc, "file": node.origin if node else "",
                            "line": node.lineno if node else 0})
        return pc

    def patch(self, pc: int, value: int, mode: str = "full"):
        op, a, b = self.code[pc]
        if mode == "full":
            b = value & 0xFFFFFFFF
        elif mode == "high":
            b = (b & 0xFFFF) | ((value & 0xFFFF) << 16)
        else:
            b = (b & 0xFFFF0000) | (value & 0xFFFF)
        self.code[pc] = (op, a, b)

    def need_frame(self, node: Node | None = None):
        key = (self.state["scene"], tuple(self.state["sprites"]))
        if key == self.current_frame:
            return
        self.current_frame = key
        if key not in self.frame_ids:
            self.frame_ids[key] = len(self.frames)
            self.frames.append({"key": key})
        self.emit(OP_FRAME, 0, self.frame_ids[key], node)

    HAS_FLAG_RE = re.compile(r'^(?P<neg>not\s+)?has_flag\(\s*["\'](?P<name>[A-Za-z0-9_]+)["\']\s*\)$')

    @staticmethod
    def _clean_text(s: str) -> str:
        s = re.sub(r"\{[^}]*\}", "", s)
        return s.replace("[[", "[").replace("]]", "]")

    @staticmethod
    def _clean_speaker(name: str) -> str:
        if " · " in name:
            left, right = name.split(" · ", 1)
            if any(ord(c) > 127 for c in left) and any(c.isascii() and c.isalpha() for c in right):
                return right.strip()
        return name

    def jump_if_false(self, cond: str, node: Node) -> tuple[int, str] | None:
        raw = cond.strip()
        if raw == '_return == "next_chapter"' or raw == "_return == 'next_chapter'":
            return self.emit(OP_JNE, self.v("_next_chapter"), 1, node), "high"
        fm = self.HAS_FLAG_RE.match(raw)
        if fm:
            var = self.v("flag_" + fm.group("name"))
            neg = bool(fm.group("neg"))
            return self.emit(OP_JNZ if neg else OP_JZ, var, 0, node), "full"
        m = self.COND_RE.match(raw)
        if not m:
            self.refused.append(f"condition `{cond}` ({node.origin}:{node.lineno})")
            return None
        var = self.v(m.group("var"))
        op = m.group("op")
        if m.group("neg"):
            op = self.INVERSE.get(op, op) if op else op
            plain_negates = op is None
        else:
            plain_negates = False
        val = int(m.group("val")) & 0xFFFF if m.group("val") is not None else 0

        if op is None:
            # jump when the variable is false; `not x` inverts that
            return self.emit(OP_JNZ if plain_negates else OP_JZ, var, 0, node), "full"
        return self.emit(self.JUMP_OP[op], var, val, node), "high"

    def compile_nodes(self, nodes):
        for node in nodes:
            self.compile_node(node)

    def compile_node(self, node: Node):
        k = node.kind

        if k == "label":
            self.labels[node.arg] = len(self.code)
            self.emit(OP_NOP, 0, self.s(node.arg), node)
            if node.origin in ("duel.rpy", "minigames.rpy") and (
                node.arg == "wuxia_duel" or node.arg.startswith("minigame_")
            ):
                self.emit(OP_RET, 0, 0, node)
                return
            self.compile_nodes(node.body)

        elif k in ("say", "narrate"):
            self.need_frame(node)
            who = node.cond if k == "say" else ""
            raw_name = self.game.characters.get(who, who) if who else ""
            name = self._clean_speaker(raw_name)
            text = self._clean_text(node.arg)
            self.emit(OP_SAY, self.w(name), self.s(text), node)

        elif k == "menu":
            choices = [n for n in node.body if n.kind == "choice"]
            captions = [n for n in node.body if n.kind in ("say", "narrate")]
            prompt = 0xFFFF
            if captions:
                prompt = self.s(self._clean_text(captions[-1].arg))
            self.need_frame(node)
            menu_pc = self.emit(OP_MENU, prompt, 0, node)
            first = len(self.choices)
            for ch in choices:
                cond_var, cond_op, cond_val = 0xFFFF, COND_NONE, 0
                if ch.cond:
                    c_raw = ch.cond.strip()
                    fm = self.HAS_FLAG_RE.match(c_raw)
                    m = self.COND_RE.match(c_raw)
                    if fm:
                        cond_var = self.v("flag_" + fm.group("name"))
                        cond_op = COND_EQ if fm.group("neg") else COND_NE
                        cond_val = 0
                    elif m:
                        cond_var = self.v(m.group("var"))
                        op = m.group("op")
                        cond_op = COND_CODE[op] if op else COND_EQ
                        cond_val = int(m.group("val") or 1)
                        if m.group("neg"):
                            cond_op = INVERT_CODE.get(cond_op, cond_op)
                    else:
                        self.refused.append(
                            f"choice condition `{ch.cond}` ({ch.origin}:{ch.lineno})")
                self.choices.append({"text": self.s(self._clean_text(ch.arg)),
                                     "cond_var": cond_var, "cond_op": cond_op,
                                     "cond_val": cond_val, "target": 0, "node": ch})
            count = len(self.choices) - first
            self.patch(menu_pc, (first << 16) | count)
            if count == 0:
                self.warnings.append(f"menu with no choices at {node.origin}:{node.lineno}")
            end_jumps = []
            for entry in self.choices[first:]:
                entry["target"] = len(self.code)
                self.compile_nodes(entry["node"].body)
                end_jumps.append(self.emit(OP_JUMP, 0, 0, entry["node"]))
            here = len(self.code)
            for pc in end_jumps:
                self.patch(pc, here)

        elif k == "jump":
            pc = self.emit(OP_JUMP, 0, 0, node)
            self.jump_patches.append((pc, node.arg))

        elif k == "call":
            arg_s = node.arg.strip()
            dm = re.match(r'^wuxia_duel\(\s*["\']([A-Za-z0-9_]+)["\']\s*\)$', arg_s)
            if dm and dm.group(1) in self.esh_duels:
                self._compile_esh_duel(self.esh_duels[dm.group(1)], node)
                return
            mm = re.match(r'^(minigame_(?:archery|wine_vat|neigong|dragon_palm))\((.*)\)$', arg_s)
            if mm:
                practice = "practice=True" in mm.group(2).replace(" ", "")
                self._compile_esh_minigame(mm.group(1), practice, node)
                return
            pc = self.emit(OP_CALL, 0, 0, node)
            self.jump_patches.append((pc, node.arg))

        elif k == "return":
            # RET halts when the call stack is empty, so this is correct for both
            # "return to caller" and "end of the story"
            self.emit(OP_RET, 0, 0, node)

        elif k in ("scene", "show", "hide"):
            self.apply_staging(node)

        elif k == "if":
            end_jumps = []
            for cond, body in node.branches:
                if cond is None:
                    self.compile_nodes(body)
                    break
                jmp = self.jump_if_false(cond, node)
                self.compile_nodes(body)
                end_jumps.append(self.emit(OP_JUMP, 0, 0, node))
                here = len(self.code)
                if jmp:
                    self.patch(jmp[0], here, jmp[1])
            here = len(self.code)
            for pc in end_jumps:
                self.patch(pc, here)

        elif k == "dollar":
            fm = re.match(r'^set_flag\(\s*["\']([A-Za-z0-9_]+)["\']\s*,\s*(True|False)\s*\)$', node.arg)
            am = re.match(r'^(add_(?:trait|stat|bond|rel))\(\s*["\']([A-Za-z0-9_]+)["\']\s*,\s*(-?\d+)\s*\)$', node.arg)
            m = re.match(r'^([A-Za-z_]\w*)\s*(\+=|-=|=)\s*(-?\d+|True|False)$', node.arg)
            if fm:
                self.emit(OP_SET, self.v("flag_" + fm.group(1)), 1 if fm.group(2) == "True" else 0, node)
                return
            if am:
                self.emit(OP_ADD, self.v(am.group(1)[4:] + "_" + am.group(2)), int(am.group(3)) & 0xFFFF, node)
                return
            if not m:
                self.refused.append(f"python `$ {node.arg}` ({node.origin}:{node.lineno})")
                return
            name, op, raw = m.groups()
            value = {"True": 1, "False": 0}.get(raw)
            value = int(raw) if value is None else value
            if op == "-=":
                value = -value
            self.emit(OP_SET if op == "=" else OP_ADD, self.v(name), value & 0xFFFF, node)

        elif k == "unsupported":
            src_line = node.source.strip()
            if src_line.startswith("call screen chapter_summary"):
                quoted = re.findall(r'"([^"]*)"', src_line)
                if quoted:
                    summary_txt = " — ".join(q for q in quoted[:2] if q)
                    self.need_frame(node)
                    self.emit(OP_SAY, 0, self.s(self._clean_text(summary_txt)), node)
                self.emit(OP_SET, self.v("_next_chapter"), 1, node)
                return
            if src_line.startswith("show screen centered_text"):
                quoted = re.findall(r'"([^"]*)"', src_line)
                if quoted:
                    parts = [p.strip() for p in quoted[0].replace("\\n", "\n").splitlines() if p.strip()]
                    # Drop pure-CJK lines on devices whose reader font only carries Latin/Vietnamese glyphs.
                    latin_parts = [p for p in parts if any(c.isascii() and c.isalnum() for c in p)]
                    card_txt = " — ".join(latin_parts or parts)
                    if card_txt:
                        self.need_frame(node)
                        self.emit(OP_SAY, 0, self.s(self._clean_text(card_txt)), node)
                return
            if src_line.startswith("hide screen "):
                return
            self.refused.append(f"{node.arg} ({node.origin}:{node.lineno})")

        elif k in ("elif", "else", "pass", "config", "character", "default"):
            pass

        else:
            self.warnings.append(f"unhandled node {k} at {node.origin}:{node.lineno}")

    def _compile_esh_duel(self, cfg: dict, node: Node):
        """Compile a 3-round tactical wuxia_duel into native e-ink choices & state updates."""
        self.need_frame(node)
        duel_title = self._clean_speaker(cfg["title"])
        p_name = cfg.get("player_name", "Player")
        e_name = cfg.get("enemy_name", "Opponent")
        score_var = self.v("_duel_score")
        # Bias by +10 so unsigned 16-bit comparisons (OP_JGE >= 10) never touch negative thresholds.
        self.emit(OP_SET, score_var, 10, node)
        self.emit(OP_SAY, 0, self.s(f"[Duel] {duel_title} — {p_name} vs. {e_name}"), node)

        beats = {"strike": "feint", "deflect": "strike", "feint": "deflect"}
        stance_labels = [
            ("strike", "Fierce Strike (Beats Feint | Chivalry>=2/Martial>=4 wins ties)"),
            ("deflect", "Deflect & Counter (Beats Strike | Caution>=2/Qi>=4 wins ties)"),
            ("feint", "Feint & Pierce (Beats Deflect | Insight>=2/Qinggong>=4 wins ties)"),
        ]
        edge_checks = {
            "strike": ("trait_chivalry", 2, "stat_martial", 4),
            "deflect": ("trait_caution", 2, "stat_qi", 4),
            "feint": ("trait_insight", 2, "stat_qinggong", 4),
        }

        for r_idx, rnd in enumerate(cfg.get("rounds", [])[:3], 1):
            tell = self._clean_text(rnd.get("tell", ""))
            e_stance = rnd.get("enemy_stance", "strike")
            prompt_sid = self.s(f"[Round {r_idx}/3] {tell}")
            menu_pc = self.emit(OP_MENU, prompt_sid, 0, node)
            first = len(self.choices)
            for _st, lbl in stance_labels:
                self.choices.append({
                    "text": self.s(lbl), "cond_var": 0xFFFF,
                    "cond_op": COND_NONE, "cond_val": 0, "target": 0,
                })
            self.patch(menu_pc, (first << 16) | len(stance_labels))
            end_jumps = []

            for c_i, (p_stance, _lbl) in enumerate(stance_labels):
                self.choices[first + c_i]["target"] = len(self.code)
                if beats[p_stance] == e_stance:
                    self.emit(OP_ADD, score_var, 1, node)
                    self.emit(OP_SAY, 0, self.s(self._clean_text(rnd["win_text"])), node)
                elif p_stance == e_stance:
                    t_var, t_min, s_var, s_min = edge_checks[p_stance]
                    j1 = self.emit(OP_JGE, self.v(t_var), t_min, node)
                    j2 = self.emit(OP_JGE, self.v(s_var), s_min, node)
                    self.emit(OP_SAY, 0, self.s(self._clean_text(rnd["draw_text"])), node)
                    j_done = self.emit(OP_JUMP, 0, 0, node)
                    edge_pc = len(self.code)
                    self.patch(j1, edge_pc, "high")
                    self.patch(j2, edge_pc, "high")
                    self.emit(OP_ADD, score_var, 1, node)
                    self.emit(OP_SAY, 0, self.s("[Martial Edge!] " + self._clean_text(rnd["win_text"])), node)
                    self.patch(j_done, len(self.code))
                else:
                    self.emit(OP_ADD, score_var, (-1) & 0xFFFF, node)
                    self.emit(OP_SAY, 0, self.s(self._clean_text(rnd["loss_text"])), node)
                end_jumps.append(self.emit(OP_JUMP, 0, 0, node))

            here = len(self.code)
            for pc in end_jumps:
                self.patch(pc, here)

        # Resolve outcome: score >= 10 means p_wins >= e_wins
        j_lose = self.emit(OP_JLT, score_var, 10, node)
        self.emit(OP_SET, self.v("flag_" + cfg["win_flag"]), 1, node)
        if cfg.get("win_trait"):
            self.emit(OP_ADD, self.v("trait_" + cfg["win_trait"]), 1, node)
        if cfg.get("win_bond"):
            self.emit(OP_ADD, self.v("bond_" + cfg["win_bond"]), 1, node)
        if cfg.get("win_stat"):
            sn, sv = cfg["win_stat"]
            self.emit(OP_ADD, self.v("stat_" + sn), int(sv) & 0xFFFF, node)
        if cfg.get("win_rel"):
            rn, rv = cfg["win_rel"]
            self.emit(OP_ADD, self.v("rel_" + rn), int(rv) & 0xFFFF, node)
        self.emit(OP_SAY, 0, self.s(f"Duel Victory! {p_name} prevails over {e_name}."), node)
        j_after = self.emit(OP_JUMP, 0, 0, node)

        lose_pc = len(self.code)
        self.patch(j_lose, lose_pc, "high")
        self.emit(OP_SET, self.v("flag_" + cfg["win_flag"]), 0, node)
        self.emit(OP_SAY, 0, self.s(f"Duel Defeat — {e_name} holds the upper hand."), node)
        self.patch(j_after, len(self.code))

    def _compile_esh_minigame(self, name: str, practice: bool, node: Node):
        """Compile ESH training minigames into faithful 3-stage tactical choices."""
        self.need_frame(node)
        mg_score = self.v("_mg_score")
        self.emit(OP_SET, mg_score, 0, node)

        specs = {
            "minigame_archery": {
                "title": "Mongolian Archery · 彎弓射鵰",
                "win_thresh": 100,
                "win_msg": "Eagle-Shooting Hero! Your arrows strike true.",
                "lose_msg": "Apprentice Archer — steady your draw against the wind.",
                "win_flag": "minigame_archery_won",
                "win_adds": [("trait_chivalry", 1), ("trait_insight", 1), ("stat_archery", 2), ("rel_jebe", 1)],
                "lose_adds": [("stat_archery", 1)],
                "stages": [
                    ("[Arrow 1/3] Twin black eagles ride an icy crosswind across the steppe.", [
                        ("Lead high into the updraft until both wings overlap", 100, "DOUBLE PIERCE! One arrow takes both eagles in the gale! (+100)"),
                        ("Track the lead eagle cleanly along the ridge", 40, "Clean strike! One eagle tumbles from the wind! (+40)"),
                        ("Snap-shoot immediately before aiming", 0, "The arrow whistles wide into the clouds! (+0)"),
                    ]),
                    ("[Arrow 2/3] A pair banks sharply across the glaring afternoon sun.", [
                        ("Shield your gaze and loose at their crossing shadow", 100, "DOUBLE PIERCE! Unflinching aim drops the pair! (+100)"),
                        ("Follow only the larger bird's wingtip", 40, "Clean strike on the wing! (+40)"),
                        ("Draw full and loose blindly into the glare", 0, "Blinded by the sun, the shaft flies wide! (+0)"),
                    ]),
                    ("[Arrow 3/3] One final pair dives fast toward the cliffside.", [
                        ("Match Jebe's steady exhale and loose on stillness", 100, "DOUBLE PIERCE! The arrow splits the diving pair! (+100)"),
                        ("Aim low beneath the diving wingbeat", 40, "Clean strike! One eagle falls cleanly! (+40)"),
                        ("Loose hurriedly before settling your stance", 0, "Your bowstring trembles—the shot misses! (+0)"),
                    ]),
                ],
            },
            "minigame_wine_vat": {
                "title": "400-Catty Bronze Vat · 醉仙樓舉鼎",
                "win_thresh": 75,
                "win_msg": "Unshakable stance! The Seven Freaks nod in open respect.",
                "lose_msg": "The heavy vat trembles—keep tempering your lower stance.",
                "win_flag": "minigame_wine_vat_won",
                "win_adds": [("trait_chivalry", 1), ("bond_seven_freaks", 1), ("stat_martial", 1), ("stat_qi", 1)],
                "lose_adds": [],
                "stages": [
                    ("[Vat 1/3] Catch the Spinning Bronze Vat hurled across the tavern!", [
                        ("Coiling-silk spiral: yield slightly then sink your horse stance", 50, "DEAD CENTER! The heavy vat settles motionless on one palm! (+50)"),
                        ("Plant both heels and brace upright head-on", 25, "STEADY CATCH! Sparks jar your wrists, yet the vat holds! (+25)"),
                        ("Lunge forward to grab the rim recklessly", 0, "SLIP! Wine splashes across the tavern floorboards! (+0)"),
                    ]),
                    ("[Vat 2/3] Balance the 400-catty bronze vat atop Ke Zhen'e's iron staff!", [
                        ("Breathe down to the dantian and center the pivot softly", 50, "DEAD CENTER! Not a drop ripples inside the bronze lip! (+50)"),
                        ("Adjust your wrist grip step by step under tension", 25, "STEADY BALANCE! The iron staff groans but stands firm! (+25)"),
                        ("Muscularly wrench the staff upright mid-wobble", 0, "SLIP! The vat tilts and sloshes across the floor! (+0)"),
                    ]),
                    ("[Vat 3/3] Return the toast across the crowded hall without spilling a drop!", [
                        ("Sweep in one unbroken waist-driven arc with relaxed shoulders", 50, "DEAD CENTER! The bronze vat lands softly before Qiu Chuji! (+50)"),
                        ("Heave cleanly with stiff elbows toward the main table", 25, "STEADY RETURN! Heavy footsteps shake the timber, yet it lands! (+25)"),
                        ("Hurl it fast to end the contest quickly", 0, "SLIP! Foam spills across the table edge! (+0)"),
                    ]),
                ],
            },
            "minigame_neigong": {
                "title": "Quanzhen Neigong · 全真吐納",
                "win_thresh": 75,
                "win_msg": "Pure meridian stillness! Inner qi flows effortlessly.",
                "lose_msg": "Scattered thoughts remain—practice patience night by night.",
                "win_flag": "minigame_neigong_won",
                "win_adds": [("trait_insight", 1), ("bond_qiu_chuji", 1), ("stat_qi", 3), ("stat_qinggong", 1)],
                "lose_adds": [("stat_qi", 1)],
                "stages": [
                    ("[Cycle 1/3] Still the Mind Beneath the Moon.", [
                        ("Observe passing thoughts calmly without grasping or forcing", 50, "PURE HARMONY! Your mind mirrors a still autumn pond! (+50)"),
                        ("Count slow rhythmic breaths at a fixed pace", 25, "CALM BREATH! Your pulse steadies beneath the stars! (+25)"),
                        ("Force your mind blank with clenched fists", 0, "SCATTERED THOUGHT! Forcing stillness breeds restlessness! (+0)"),
                    ]),
                    ("[Cycle 2/3] Draw Pure Qi to the Dantian.", [
                        ("Inhale long and thin, letting warmth sink naturally to the navel", 50, "PURE HARMONY! Warmth gathers steadily inside your dantian! (+50)"),
                        ("Keep shoulders level with brief measured inhales", 25, "CALM BREATH! Gentle warmth reaches your waist! (+25)"),
                        ("Gulp deep noisy breaths trying to pull more qi faster", 0, "SCATTERED THOUGHT! Chest tightness blocks the meridian! (+0)"),
                    ]),
                    ("[Cycle 3/3] Guide Breath Along the Meridians.", [
                        ("Lead with subtle intent rather than muscular tension", 50, "PURE HARMONY! Breath circulates smoothly from spine to crown! (+50)"),
                        ("Hold your posture firm and trace the path step by step", 25, "CALM BREATH! A steady warmth courses along your back! (+25)"),
                        ("Push the current rapidly to prove mastery sooner", 0, "SCATTERED THOUGHT! Never force inner breath prematurely! (+0)"),
                    ]),
                ],
            },
            "minigame_dragon_palm": {
                "title": "Dragon-Subduing Palms · 亢龍有悔",
                "win_thresh": 75,
                "win_msg": "Dragon's Roar! Seven parts unleashed, three parts serene in reserve.",
                "lose_msg": "Slow fists forge truer steel—keep practicing.",
                "win_flag": "minigame_dragon_palm_won",
                "win_adds": [("trait_chivalry", 1), ("stat_martial", 3), ("stat_qi", 2), ("rel_hong_qigong", 2)],
                "lose_adds": [("stat_martial", 1), ("rel_hong_qigong", 1)],
                "stages": [
                    ("[Form 1/3] Proud Dragon Shows Remorse · 亢龍有悔", [
                        ("Strike seven parts forward while keeping three parts in reserve", 50, "DRAGON'S ROAR! Pine needles snap ten paces away yet your stance holds! (+50)"),
                        ("Probe cautiously with half-strength palm wind", 25, "TRUE PALM WIND! Clean form, though timid in power! (+25)"),
                        ("Pour all ten parts into one explosive reckless lunge", 0, "OVEREXTENDED! Hong Qigong frowns—never spend all ten parts! (+0)"),
                    ]),
                    ("[Form 2/3] Dragon Soars in the Field · 見龍在田", [
                        ("Root both heels and drive through the center with spare guard", 50, "DRAGON'S ROAR! An iron gale parts the fallen leaves! (+50)"),
                        ("Step cleanly in mid-guard and release crisp short force", 25, "TRUE PALM WIND! Sturdy footwork carries the strike! (+25)"),
                        ("Leap all-out off your toes for maximum reach", 0, "OVEREXTENDED! Mid-air imbalance breaks your reserve! (+0)"),
                    ]),
                    ("[Form 3/3] Divine Dragon Swings Its Tail · 神龍擺尾", [
                        ("Pivot at the waist, unleashing 7 parts cleanly with instant recovery", 50, "DRAGON'S ROAR! Thunder cracks the autumn pine bark! (+50)"),
                        ("Turn steadily to deflect and follow through safely", 25, "TRUE PALM WIND! Measured and steady under the pines! (+25)"),
                        ("Spin furiously spending every ounce of stamina", 0, "OVEREXTENDED! Exhausting ten parts leaves your back wide open! (+0)"),
                    ]),
                ],
            },
        }
        sp = specs[name]
        self.emit(OP_SAY, 0, self.s(f"[Training] {sp['title']}"), node)
        for prompt_txt, opts in sp["stages"]:
            menu_pc = self.emit(OP_MENU, self.s(prompt_txt), 0, node)
            first = len(self.choices)
            for label, _pts, _msg in opts:
                self.choices.append({
                    "text": self.s(label), "cond_var": 0xFFFF,
                    "cond_op": COND_NONE, "cond_val": 0, "target": 0,
                })
            self.patch(menu_pc, (first << 16) | len(opts))
            end_jumps = []
            for idx_o, (_label, pts, msg) in enumerate(opts):
                self.choices[first + idx_o]["target"] = len(self.code)
                if pts > 0:
                    self.emit(OP_ADD, mg_score, pts, node)
                self.emit(OP_SAY, 0, self.s(msg), node)
                end_jumps.append(self.emit(OP_JUMP, 0, 0, node))
            here = len(self.code)
            for pc in end_jumps:
                self.patch(pc, here)

        if not practice:
            j_lose = self.emit(OP_JLT, mg_score, sp["win_thresh"], node)
            self.emit(OP_SET, self.v("flag_" + sp["win_flag"]), 1, node)
            for vn, dv in sp["win_adds"]:
                self.emit(OP_ADD, self.v(vn), dv & 0xFFFF, node)
            self.emit(OP_SAY, 0, self.s(sp["win_msg"]), node)
            j_after = self.emit(OP_JUMP, 0, 0, node)

            self.patch(j_lose, len(self.code), "high")
            self.emit(OP_SET, self.v("flag_" + sp["win_flag"]), 0, node)
            for vn, dv in sp["lose_adds"]:
                self.emit(OP_ADD, self.v(vn), dv & 0xFFFF, node)
            self.emit(OP_SAY, 0, self.s(sp["lose_msg"]), node)
            self.patch(j_after, len(self.code))

    def apply_staging(self, node: Node):
        key, _pos = split_position(node.arg)
        tag = key.split()[0] if key else ""
        if node.kind == "scene":
            self.state["scene"] = node.arg.strip()
            self.state["sprites"] = []
        elif node.kind == "show":
            self.state["sprites"] = [s for s in self.state["sprites"]
                                     if split_position(s)[0].split()[0] != tag] + [node.arg.strip()]
        else:
            self.state["sprites"] = ([s for s in self.state["sprites"]
                                      if split_position(s)[0].split()[0] != tag] if tag else [])

    # -- frames
    def bake_frames(self, grayscale: bool = False) -> list[dict]:
        baked = []
        for entry in self.frames:
            scene, sprites = entry["key"]
            if scene == "__title__":
                title_im = None
                for cand in ("images/backgrounds/title_bg.jpg", "images/bg_title.jpg", "gui/main_menu.png"):
                    p = os.path.join(self.assets.game_dir, cand)
                    if os.path.isfile(p):
                        with Image.open(p) as raw_im:
                            title_im = self.assets._fit_cover(raw_im.convert("RGBA"), SCREEN_W, SCREEN_H)
                        break
                if title_im is None:
                    title_im = Image.new("RGBA", (SCREEN_W, SCREEN_H), (240, 238, 232, 255))
                if grayscale:
                    bw, lsb, msb = image_to_gray4_planes(title_im)
                    p0, p1, p2 = packbits(bw), packbits(lsb), packbits(msb)
                    baked.append({
                        "name": "__title__", "w": SCREEN_W, "h": SCREEN_H, "format": 2,
                        "raw_len": len(bw) * 3, "p1_off": len(p0), "p2_off": len(p0) + len(p1),
                        "data": p0 + p1 + p2,
                    })
                else:
                    raw = image_to_1bit(title_im).tobytes()
                    packed = packbits(raw)
                    use_packed = len(packed) < len(raw)
                    baked.append({
                        "name": "__title__", "w": SCREEN_W, "h": SCREEN_H,
                        "format": 1 if use_packed else 0, "raw_len": len(raw),
                        "p1_off": 0, "p2_off": 0, "data": packed if use_packed else raw,
                    })
                continue
            if grayscale:
                if scene == "black":
                    canvas = Image.new("RGBA", (SCREEN_W, SCREEN_H), (0, 0, 0, 255))
                else:
                    canvas = Image.new("RGBA", (SCREEN_W, SCREEN_H), (255, 255, 255, 255))
                    if scene:
                        got = self.assets.load(scene, "scene", grayscale=True)
                        if got:
                            im, _ = got
                            canvas.alpha_composite(
                                im, ((SCREEN_W - im.width) // 2, (SCREEN_H - im.height) // 2))
                        else:
                            self.warnings.append(f"missing background `{scene}`, left white")
                for sprite in sprites:
                    key, pos = split_position(sprite)
                    got = self.assets.load(key, "sprite", grayscale=True)
                    if not got:
                        self.warnings.append(f"missing sprite `{key}`, skipped")
                        continue
                    im, _ = got
                    if pos in ("left", "stage_left"):
                        x = 36
                    elif pos in ("right", "stage_right", "offscreenright"):
                        x = max(0, SCREEN_W - im.width - 36)
                    else:
                        x = (SCREEN_W - im.width) // 2
                    y = max(16, BAND_Y - im.height - 18) if im.height <= 260 else (SCREEN_H - im.height)
                    canvas.alpha_composite(im, (x, y))
                bw, lsb, msb = image_to_gray4_planes(canvas)
                p0 = packbits(bw)
                p1 = packbits(lsb)
                p2 = packbits(msb)
                data = p0 + p1 + p2
                baked.append({
                    "name": f"{scene or 'blank'}|{'+'.join(_sprite_label(s) for s in sprites) or '-'}",
                    "w": SCREEN_W, "h": SCREEN_H,
                    "format": 2,
                    "raw_len": len(bw) * 3,
                    "p1_off": len(p0),
                    "p2_off": len(p0) + len(p1),
                    "data": data,
                })
                continue

            if scene == "black":
                canvas = Image.new("1", (SCREEN_W, SCREEN_H), 0)
            else:
                canvas = Image.new("1", (SCREEN_W, SCREEN_H), 1)
                if scene:
                    got = self.assets.load(scene, "scene")
                    if got:
                        bits, _ = got
                        canvas.paste(bits, ((SCREEN_W - bits.width) // 2,
                                            (SCREEN_H - bits.height) // 2))
                    else:
                        self.warnings.append(f"missing background `{scene}`, left white")
            for sprite in sprites:
                key, pos = split_position(sprite)
                got = self.assets.load(key, "sprite")
                if not got:
                    self.warnings.append(f"missing sprite `{key}`, skipped")
                    continue
                bits, mask = got
                if pos in ("left", "stage_left"):
                    x = 36
                elif pos in ("right", "stage_right", "offscreenright"):
                    x = max(0, SCREEN_W - bits.width - 36)
                else:
                    x = (SCREEN_W - bits.width) // 2
                y = max(16, BAND_Y - bits.height - 18) if bits.height <= 260 else (SCREEN_H - bits.height)
                region = canvas.crop((x, y, x + bits.width, y + bits.height))
                merged = ImageChops.logical_or(
                    ImageChops.logical_and(region, ImageChops.invert(mask)),
                    ImageChops.logical_and(bits, mask))
                canvas.paste(merged, (x, y))
            raw = canvas.tobytes()
            packed = packbits(raw)
            use_packed = len(packed) < len(raw)
            baked.append({
                "name": f"{scene or 'blank'}|{'+'.join(_sprite_label(s) for s in sprites) or '-'}",
                "w": SCREEN_W, "h": SCREEN_H,
                "format": 1 if use_packed else 0,
                "raw_len": len(raw),
                "p1_off": 0,
                "p2_off": 0,
                "data": packed if use_packed else raw,
            })
        return baked


def build_pack(game, game_dir: str, grayscale: bool = False):
    cc = Compiler(game, game_dir)
    entry_pc = cc.emit(OP_JUMP, 0, 0)
    cc.compile_nodes(game.nodes)
    cc.emit(OP_HALT, 0, 0)

    if "start" in cc.labels:
        cc.patch(entry_pc, cc.labels["start"])
    else:
        cc.patch(entry_pc, 1)

    for pc, label in cc.jump_patches:
        if label not in cc.labels:
            cc.refused.append(f"jump to unknown label `{label}`")
            # Replace unresolved call/jump with NOP so playback skips missing minigames instead of restarting at pc 0.
            cc.code[pc] = (OP_NOP, 0, cc.s(label))
            continue
        cc.patch(pc, cc.labels[label])

    title_frame_idx = -1
    for cand in ("images/backgrounds/title_bg.jpg", "images/bg_title.jpg", "gui/main_menu.png"):
        if os.path.isfile(os.path.join(game_dir, cand)):
            title_frame_idx = len(cc.frames)
            cc.frames.append({"key": ("__title__", ())})
            break

    frames = cc.bake_frames(grayscale=grayscale)

    # register asset names before the string table is serialised, or their ids
    # point past the end of it at runtime
    for f in frames:
        cc.s(f["name"])

    blobs = [s.encode() for s in cc.strings]
    offsets, running = [], 0
    for b in blobs:
        offsets.append((running, len(b)))
        running += len(b)
    strtab = (struct.pack("<I", len(cc.strings))
              + b"".join(struct.pack("<II", o, l) for o, l in offsets)
              + b"".join(blobs))

    script = b"".join(struct.pack("<BHI", op, a, b) for op, a, b in cc.code)
    choice_blob = b"".join(struct.pack("<IHBBhi2x", c["text"], c["cond_var"],
                                       c["cond_op"], 0, c["cond_val"], c["target"])
                           for c in cc.choices)

    chapters = []
    for lbl, cname in ESH_CHAPTER_ORDER:
        if lbl in cc.labels and cc.labels[lbl] < len(cc.code):
            chapters.append({"name": cname, "pc": int(cc.labels[lbl])})

    title_str = "Legend of the Condor Heroes" if cc.esh_duels else (
        os.path.basename(os.path.abspath(game_dir.rstrip("/"))) or "untitled"
    )
    meta: dict = {"title": title_str}
    if title_frame_idx >= 0:
        meta["title_frame"] = title_frame_idx
    if chapters:
        meta["chapters"] = chapters
    meta.update({
        "generator": "vncc 0.2",
        "vars": [{"id": i, "name": n} for i, n in enumerate(cc.vars)],
        "who": [{"id": i, "name": n} for i, n in enumerate(cc.who)],
        "labels": cc.labels,
        "source": cc.source,
        "dropped": cc.dropped,
        "refused": cc.refused,
        "warnings": cc.warnings,
    })
    meta_blob = json.dumps(meta, indent=1, ensure_ascii=False).encode()

    strtab_off = HEADER
    script_off = strtab_off + len(strtab)
    choice_off = script_off + len(script)
    asset_off = choice_off + len(choice_blob)
    data_off = asset_off + ASSET_ENTRY * len(frames)
    meta_off = data_off + sum(len(f["data"]) for f in frames)

    table, blob, cursor = [], b"", data_off
    for f in frames:
        table.append(struct.pack(ASSET_STRUCT, cc.s(f["name"]), 0, f["w"], f["h"],
                                 f["format"], cursor, len(f["data"]),
                                 f.get("p1_off", 0), f.get("p2_off", 0), 0, 0, 0))
        blob += f["data"]
        cursor += len(f["data"])
    asset_table = b"".join(table)
    assert len(asset_table) == ASSET_ENTRY * len(frames)

    header = struct.pack("<4sHHIIIIIIIIIIIIHHHH", MAGIC, VERSION, 0,
                         strtab_off, len(strtab), script_off, len(script),
                         asset_off, len(asset_table), len(frames),
                         choice_off, len(choice_blob), len(cc.choices),
                         meta_off, len(meta_blob),
                         SCREEN_W, SCREEN_H, BAND_Y, BAND_H)
    assert len(header) == HEADER

    pack = header + strtab + script + choice_blob + asset_table + blob + meta_blob
    stats = {
        "bytes": len(pack), "instructions": len(cc.code), "strings": len(cc.strings),
        "frames": len(frames),
        "frame_bytes": sum(len(f["data"]) for f in frames),
        "frame_raw": sum(f["raw_len"] for f in frames),
        "choices": len(cc.choices), "labels": cc.labels, "vars": cc.vars,
        "who": cc.who, "refused": cc.refused, "warnings": cc.warnings,
        "dropped": cc.dropped, "missing_assets": sorted(cc.assets.missing),
    }
    return pack, stats


def disassemble(pack: bytes) -> str:
    (magic, version, flags, so, sl, co, cl, ao, al, ac, cho, chl, chc,
     mo, ml, sw, sh, by, bh) = struct.unpack_from("<4sHHIIIIIIIIIIIIHHHH", pack, 0)
    count = struct.unpack_from("<I", pack, so)[0]
    data_start = so + 4 + count * 8
    strs = []
    for i in range(count):
        off, ln = struct.unpack_from("<II", pack, so + 4 + i * 8)
        strs.append(pack[data_start + off:data_start + off + ln].decode())
    meta = json.loads(pack[mo:mo + ml].decode())
    src = {s["pc"]: s for s in meta.get("source", [])}

    names = {OP_SAY: "SAY", OP_FRAME: "FRAME", OP_SET: "SET", OP_ADD: "ADD",
             OP_JUMP: "JUMP", OP_JZ: "JZ", OP_JNZ: "JNZ", OP_MENU: "MENU",
             OP_HALT: "HALT", OP_NOP: "NOP", OP_JEQ: "JEQ", OP_JNE: "JNE",
             OP_CALL: "CALL", OP_RET: "RET", OP_JLT: "JLT", OP_JGE: "JGE",
             OP_JGT: "JGT", OP_JLE: "JLE"}
    cmpop = {OP_JEQ: "==", OP_JNE: "!=", OP_JLT: "<", OP_JGE: ">=",
             OP_JGT: ">", OP_JLE: "<="}
    out = [f"VNPK v{version}  {sw}x{sh}  band y={by} h={bh}  {cl//7} instructions",
           f"assets={ac} choices={chc} strings={count} meta={ml}B", ""]
    asset_names = []
    for i in range(ac):
        (sid, kind, w, h, fmt, doff, dlen, moff, mlen, f1, f2, pad) = struct.unpack_from(
            ASSET_STRUCT, pack, ao + i * ASSET_ENTRY)
        asset_names.append(f"#{i} {strs[sid]!r} {w}x{h} fmt={fmt} {dlen}B")
    for pc in range(cl // 7):
        op, a, b = struct.unpack_from("<BHI", pack, co + pc * 7)
        where = src.get(pc, {})
        loc = f"   {where.get('file','')}:{where.get('line','')}" if where.get("file") else ""
        if op == OP_SAY:
            arg = f'who={strs[a]!r} "{strs[b][:60]}"'
        elif op == OP_MENU:
            start, cnt = b >> 16, b & 0xFFFF
            prompt = strs[a][:40] if a != 0xFFFF else "-"
            arg = f"prompt={prompt!r} choices={cnt}@{start}"
        elif op == OP_FRAME:
            arg = f"asset #{b} {asset_names[b].split(' ', 1)[1] if b < len(asset_names) else '?'}"
        elif op == OP_NOP:
            arg = f"label {strs[b]!r}"
        elif op in cmpop:
            arg = f"var#{a}({meta['vars'][a]['name']}) {cmpop[op]} {b & 0xFFFF} -> jump {b >> 16}"
        elif op == OP_CALL:
            arg = f"-> {b} (push return)"
        elif op == OP_RET:
            arg = "(return, or halt when the stack is empty)"
        elif op == OP_SET:
            arg = f"{meta['vars'][a]['name']} = {b}"
        elif op == OP_ADD:
            arg = f"{meta['vars'][a]['name']} += {b}"
        elif op == OP_JUMP:
            arg = f"-> {b}"
        else:
            arg = ""
        out.append(f"{pc:5d}  {str(names.get(op, op)):6s} {arg}{loc}")
    out += ["", "assets:"] + [f"  {a}" for a in asset_names]
    if meta.get("dropped"):
        out += ["", "dropped:"] + [f"  {d}" for d in meta["dropped"]]
    if meta.get("refused"):
        out += ["", "refused:"] + [f"  {r}" for r in meta["refused"]]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("game_dir")
    ap.add_argument("-o", "--out")
    ap.add_argument("--disasm")
    ap.add_argument("--gray", action="store_true", help="encode frames as 4-level grayscale (format 2)")
    ap.add_argument("--strict", action="store_true")
    args = ap.parse_args()

    game = load_game(args.game_dir)
    pack, stats = build_pack(game, args.game_dir, grayscale=args.gray)
    out = args.out or (os.path.basename(os.path.abspath(args.game_dir.rstrip("/"))) + ".vnpack")
    with open(out, "wb") as fh:
        fh.write(pack)

    print(f"compiled {args.game_dir} -> {out}")
    print(f"  {stats['bytes']/1024:.1f} KB | {stats['instructions']} instructions"
          f" | {stats['strings']} strings | {stats['choices']} choices")
    print(f"  {stats['frames']} frames ({stats['frame_bytes']/1024:.1f} KB packed"
          f" from {stats['frame_raw']/1024:.1f} KB raw)")
    print(f"  labels: {', '.join(stats['labels'])}")
    if stats["vars"]:
        print(f"  vars:   {', '.join(stats['vars'])}")
    if stats["dropped"]:
        print(f"  dropped (cosmetic): {len(stats['dropped'])}")
    if stats["missing_assets"]:
        print(f"  MISSING IMAGES: {', '.join(stats['missing_assets'])}")
    for w in stats["warnings"]:
        print("  warning:", w)
    if stats["refused"]:
        print(f"  REFUSED ({len(stats['refused'])}):")
        for r in stats["refused"]:
            print("    !", r)
    if args.disasm:
        with open(args.disasm, "w", encoding="utf-8") as fh:
            fh.write(disassemble(pack))
        print(f"  disassembly -> {args.disasm}")
    if args.strict and stats["refused"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
