#!/usr/bin/env python3
"""vnvm.py - load a .vnpack and execute it; render frames to a 1-bit bitmap.

This is the reference implementation the ESP32 runtime has to match: a switch
over a dozen opcodes, no heap use after load, every offset bounds-checked before
it is read. Rendering is deliberately separate from execution so the device can
keep the text band on a partial refresh and the frame on a full one.
"""

from __future__ import annotations

import json
import struct

from PIL import Image, ImageDraw, ImageFont

from vncc import (ASSET_STRUCT, ASSET_ENTRY, CHOICE_ENTRY, HEADER, MAGIC, VERSION,
                  COND_NONE, COND_EQ, COND_NE, COND_LT, COND_GE, COND_GT, COND_LE,
                  unpackbits)

HEADER_FMT = "<4sHHIIIIIIIIIIIIHHHH"

OP_SAY, OP_FRAME, OP_SET, OP_ADD = 1, 2, 3, 4
OP_JUMP, OP_JZ, OP_JNZ, OP_MENU = 5, 6, 7, 8
OP_HALT, OP_NOP, OP_JEQ, OP_JNE = 9, 10, 11, 12
OP_CALL, OP_RET, OP_JLT, OP_JGE, OP_JGT, OP_JLE = 13, 14, 15, 16, 17, 18

MAX_CALL_DEPTH = 16


class PackError(Exception):
    pass


class Pack:
    def __init__(self, data: bytes):
        if len(data) < HEADER:
            raise PackError(f"file too short ({len(data)} bytes)")
        (magic, version, flags, so, sl, co, cl, ao, al, ac, cho, chl, chc,
         mo, ml, sw, sh, by, bh) = struct.unpack_from(HEADER_FMT, data, 0)
        if magic != MAGIC:
            raise PackError(f"bad magic {magic!r}, not a .vnpack")
        if version != VERSION:
            raise PackError(f"pack version {version} unsupported (this reader does {VERSION})")

        self.data = data
        self.flags = flags
        self.screen = (sw, sh)
        self.band = (by, bh)
        self.asset_count = ac
        self.choice_count = chc

        # bounds-check every section before trusting a single offset
        for name, off, ln in (("strtab", so, sl), ("script", co, cl),
                              ("assets", ao, al), ("choices", cho, chl),
                              ("meta", mo, ml)):
            if off < HEADER or off + ln > len(data):
                raise PackError(f"{name} section out of bounds "
                                f"({off}+{ln} vs file {len(data)})")

        self.strings = self._read_strings(so, sl)
        self.code = self._read_code(co, cl)
        self.choices = self._read_choices(cho, chl)
        self.assets = self._read_assets(ao, ac)
        self.meta = json.loads(data[mo:mo + ml].decode())

    # -- sections
    def _read_strings(self, so: int, sl: int):
        count = struct.unpack_from("<I", self.data, so)[0]
        if 4 + count * 8 > sl:
            raise PackError("string table overruns its section")
        base = so + 4 + count * 8
        out = []
        for i in range(count):
            off, ln = struct.unpack_from("<II", self.data, so + 4 + i * 8)
            if base + off + ln > so + sl:
                raise PackError(f"string {i} out of bounds")
            out.append(self.data[base + off:base + off + ln].decode("utf-8", "replace"))
        return out

    def _read_code(self, co: int, cl: int):
        if cl % 7:
            raise PackError(f"script section is not a multiple of 7 bytes ({cl})")
        return [struct.unpack_from("<BHI", self.data, co + i * 7) for i in range(cl // 7)]

    def _read_choices(self, cho: int, chl: int):
        if chl != self.choice_count * CHOICE_ENTRY:
            raise PackError("choice section size disagrees with header")
        out = []
        for i in range(self.choice_count):
            sid, cvar, cop, _pad, cval, target = struct.unpack_from(
                "<IHBBhi2x", self.data, cho + i * CHOICE_ENTRY)
            out.append({"text": sid, "cond_var": cvar, "cond_op": cop,
                        "cond_val": cval, "target": target})
        return out

    def _read_assets(self, ao: int, ac: int):
        out = []
        for i in range(ac):
            (sid, kind, w, h, fmt, doff, dlen, moff, mlen, f1, f2, pad) = struct.unpack_from(
                ASSET_STRUCT, self.data, ao + i * ASSET_ENTRY)
            if doff + dlen > len(self.data):
                raise PackError(f"asset {i} data out of bounds")
            out.append({"name": sid, "kind": kind, "w": w, "h": h, "fmt": fmt,
                        "off": doff, "len": dlen, "mask_off": moff, "mask_len": mlen})
        return out

    # -- accessors
    def string(self, i: int) -> str:
        return self.strings[i] if 0 <= i < len(self.strings) else ""

    def asset_image(self, i: int) -> Image.Image:
        a = self.assets[i]
        raw = self.data[a["off"]:a["off"] + a["len"]]
        need = ((a["w"] + 7) // 8) * a["h"]
        if a["fmt"] == 2:
            if a["mask_off"] > 0 and a["mask_len"] > a["mask_off"] and a["mask_len"] < a["len"]:
                bw = unpackbits(raw[:a["mask_off"]], need)
                lsb = unpackbits(raw[a["mask_off"]:a["mask_len"]], need)
                msb = unpackbits(raw[a["mask_len"]:], need)
            else:
                all_bits = unpackbits(raw, need * 3)
                bw, lsb, msb = all_bits[:need], all_bits[need:need * 2], all_bits[need * 2:need * 3]
            if len(bw) < need or len(lsb) < need or len(msb) < need:
                raise PackError(f"grayscale asset {i} truncated")
            w, h = a["w"], a["h"]
            rb = (w + 7) // 8
            gray = bytearray(w * h)
            for y in range(h):
                for x in range(w):
                    idx = y * rb + (x >> 3)
                    m = 0x80 >> (x & 7)
                    if bw[idx] & m:
                        lv = 255
                    elif lsb[idx] & m:
                        lv = 85
                    elif msb[idx] & m:
                        lv = 170
                    else:
                        lv = 0
                    gray[y * w + x] = lv
            return Image.frombytes("L", (w, h), bytes(gray))
        bits = unpackbits(raw, need) if a["fmt"] == 1 else raw
        if len(bits) < need:
            raise PackError(f"asset {i} decodes to {len(bits)} bytes, need {need}")
        return Image.frombytes("1", (a["w"], a["h"]), bits[:need])


class VM:
    """Executes the pack. step() returns one event and blocks there."""

    def __init__(self, pack: Pack, entry: int = 0):
        self.pack = pack
        self.pc = entry
        self.vars = [0] * max(1, len(pack.meta.get("vars", [])))
        self.frame = None
        self.done = False
        self.choices_log: list[int] = []
        self.call_stack: list[int] = []

    def _var(self, i: int) -> int:
        return self.vars[i] if 0 <= i < len(self.vars) else 0

    def _set(self, i: int, v: int):
        if 0 <= i < len(self.vars):
            self.vars[i] = v

    @staticmethod
    def _s16(v: int) -> int:
        return v - 0x10000 if v >= 0x8000 else v

    def choice_visible(self, c: dict) -> bool:
        op = c["cond_op"]
        if op == COND_NONE or c["cond_var"] == 0xFFFF:
            return True
        v, t = self._var(c["cond_var"]), c["cond_val"]
        if op == COND_EQ:
            return v == t
        if op == COND_NE:
            return v != t
        if op == COND_LT:
            return v < t
        if op == COND_GE:
            return v >= t
        if op == COND_GT:
            return v > t
        if op == COND_LE:
            return v <= t
        raise PackError(f"unknown choice condition op {op}")

    def visible_choices(self, first: int, count: int):
        out = []
        for idx in range(first, first + count):
            c = self.pack.choices[idx]
            if self.choice_visible(c):
                out.append((idx, self.pack.string(c["text"])))
        return out

    def step(self) -> dict:
        guard = 0
        while True:
            guard += 1
            if guard > 200_000:
                raise PackError("instruction budget exhausted (infinite loop?)")
            if self.pc < 0 or self.pc >= len(self.pack.code):
                self.done = True
                return {"kind": "end", "reason": "pc out of range", "frame": self.frame}
            op, a, b = self.pack.code[self.pc]
            self.pc += 1

            if op == OP_SAY:
                return {"kind": "say", "who": self.pack.string(a),
                        "text": self.pack.string(b), "frame": self.frame, "pc": self.pc - 1}
            if op == OP_FRAME:
                if b >= len(self.pack.assets):
                    raise PackError(f"frame asset {b} out of range")
                self.frame = b
                continue
            if op == OP_SET:
                self._set(a, self._s16(b))
                continue
            if op == OP_ADD:
                self._set(a, self._var(a) + self._s16(b))
                continue
            if op == OP_JUMP:
                self.pc = b
                continue
            if op == OP_JZ:
                if self._var(a) == 0:
                    self.pc = b
                continue
            if op == OP_JNZ:
                if self._var(a) != 0:
                    self.pc = b
                continue
            if op == OP_JEQ:
                if self._var(a) == (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_JNE:
                if self._var(a) != (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_JLT:
                if self._var(a) < (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_JGE:
                if self._var(a) >= (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_JGT:
                if self._var(a) > (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_JLE:
                if self._var(a) <= (b & 0xFFFF):
                    self.pc = b >> 16
                continue
            if op == OP_CALL:
                if len(self.call_stack) >= MAX_CALL_DEPTH:
                    raise PackError("call depth exceeded")
                self.call_stack.append(self.pc)
                self.pc = b
                continue
            if op == OP_RET:
                if not self.call_stack:
                    self.done = True
                    return {"kind": "end", "frame": self.frame, "pc": self.pc - 1}
                self.pc = self.call_stack.pop()
                continue
            if op == OP_MENU:
                first, count = b >> 16, b & 0xFFFF
                prompt = "" if a == 0xFFFF else self.pack.string(a)
                return {"kind": "menu", "prompt": prompt,
                        "choices": self.visible_choices(first, count),
                        "frame": self.frame, "pc": self.pc - 1}
            if op == OP_NOP:
                continue
            if op == OP_HALT:
                self.done = True
                return {"kind": "end", "frame": self.frame, "pc": self.pc - 1}
            raise PackError(f"unknown opcode {op} at pc {self.pc - 1}")

    def choose(self, visible_index: int, event: dict):
        chosen = event["choices"][visible_index][0]
        self.choices_log.append(chosen)
        self.pc = self.pack.choices[chosen]["target"]

    # -- save / load (sidecar format from VNPACK.md)
    def save(self) -> bytes:
        out = struct.pack("<4sIII", b"VNsv", self.pc, 0, len(self.vars))
        out += b"".join(struct.pack("<i", v) for v in self.vars)
        out += struct.pack("<II", self.frame if self.frame is not None else 0xFFFFFFFF,
                           len(self.choices_log))
        out += b"".join(struct.pack("<I", c) for c in self.choices_log)
        out += struct.pack("<I", len(self.call_stack))
        out += b"".join(struct.pack("<I", c) for c in self.call_stack)
        return out

    def load(self, blob: bytes):
        magic, pc, _page, nvars = struct.unpack_from("<4sIII", blob, 0)
        if magic != b"VNsv":
            raise PackError("not a VNsv save")
        off = 16
        self.vars = [struct.unpack_from("<i", blob, off + i * 4)[0] for i in range(nvars)]
        off += nvars * 4
        frame, nlog = struct.unpack_from("<II", blob, off)
        off += 8
        self.frame = None if frame == 0xFFFFFFFF else frame
        self.choices_log = [struct.unpack_from("<I", blob, off + i * 4)[0] for i in range(nlog)]
        off += nlog * 4
        depth = struct.unpack_from("<I", blob, off)[0] if off + 4 <= len(blob) else 0
        off += 4
        self.call_stack = [struct.unpack_from("<I", blob, off + i * 4)[0] for i in range(depth)]
        self.pc = pc


class Renderer:
    """Composes a 1-bit frame plus the text band. Mirrors the device split:
    the frame is pushed on a full refresh, the band on a partial window."""

    def __init__(self, font_path="/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 bold_path="/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
                 size=20, name_size=18, margin=26, line_height=26):
        self.body = ImageFont.truetype(font_path, size)
        self.name = ImageFont.truetype(bold_path, name_size)
        self.margin = margin
        self.line_height = line_height

    def wrap(self, text: str, width: int, font=None) -> list[str]:
        font = font or self.body
        words, lines, cur = text.split(), [], ""
        for w in words:
            trial = (cur + " " + w).strip()
            if font.getlength(trial) <= width:
                cur = trial
            else:
                if cur:
                    lines.append(cur)
                cur = w
        if cur:
            lines.append(cur)
        return lines or [""]

    def pages(self, text: str, width: int, max_lines: int) -> list[list[str]]:
        lines = self.wrap(text, width)
        return [lines[i:i + max_lines] for i in range(0, len(lines), max_lines)] or [[""]]

    def compose(self, pack: Pack, frame_id, who: str, lines: list[str],
                choices=None, selected=0) -> Image.Image:
        base = Image.new("1", pack.screen, 1)
        if frame_id is not None:
            base = pack.asset_image(frame_id).copy()

        by, bh = pack.band
        canvas = base.convert("L")
        draw = ImageDraw.Draw(canvas)
        width = pack.screen[0]

        if choices is not None:
            box_top = max(0, by - 120)
            draw.rectangle([16, box_top, width - 17, pack.screen[1] - 17], fill=255, outline=0, width=2)
            y = box_top + 12
            for line in self.wrap(choices["prompt"], width - 2 * self.margin)[:2]:
                draw.text((self.margin, y), line, font=self.body, fill=0)
                y += self.line_height
            y += 4
            for i, (_idx, text) in enumerate(choices["choices"][:6]):
                label = f"{'>' if i == selected else ' '} {text}"
                if i == selected:
                    draw.rectangle([self.margin - 4, y - 2,
                                    width - self.margin + 4, y + self.line_height - 2],
                                   fill=0)
                    draw.text((self.margin, y), label, font=self.body, fill=255)
                else:
                    draw.text((self.margin, y), label, font=self.body, fill=0)
                y += self.line_height
        else:
            draw.rectangle([0, by, width, pack.screen[1]], fill=255)
            draw.line([0, by, width, by], fill=0, width=2)
            y = by + 8
            if who:
                draw.text((self.margin, y), who, font=self.name, fill=0)
                y += self.name.size + 4
            for line in lines:
                draw.text((self.margin, y), line, font=self.body, fill=0)
                y += self.line_height

        return canvas.convert("1", dither=Image.Dither.NONE)

    def max_lines(self, pack: Pack) -> int:
        _by, bh = pack.band
        return max(1, (bh - self.body.size - 20) // self.line_height)


def ascii_preview(img: Image.Image, cols: int = 100, rows: int = 30) -> str:
    small = img.convert("L").resize((cols, rows), Image.BOX)
    ramp = "@%#*+=-:. "
    out = []
    for y in range(rows):
        line = ""
        for x in range(cols):
            v = small.getpixel((x, y))
            line += ramp[min(len(ramp) - 1, v * len(ramp) // 256)]
        out.append(line)
    return "\n".join(out)


def open_pack(path: str) -> Pack:
    with open(path, "rb") as fh:
        return Pack(fh.read())
