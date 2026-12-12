#!/usr/bin/env python3
"""vn2cc.py - lightweight ChoiceScript v2 .vnpack compiler with *image support.

Supports core ChoiceScript commands (*title, *author, *scene_list, *create, *set,
*label, *goto, *page_break, *line_break, *stat_chart, *choice, *image, *finish)
and emits VNPK v2 packs compatible with CrossInk VnReader2Activity.
"""
from __future__ import annotations

import argparse
import os
import re
import struct
import sys
from PIL import Image

from vncc import packbits

MAGIC = b"VNPK"
VERSION = 2

HEADER = struct.Struct("<4sHHIIIIIIIIIIIIIIII")  # 72 B
INSN = struct.Struct("<BB2xIII")                 # 16 B
OPT = struct.Struct("<IIBB2xI")                  # 16 B
VAR = struct.Struct("<IBBHI")                    # 12 B
SCENE = struct.Struct("<IIHHI")                  # 16 B
IMG_ENTRY = struct.Struct("<IHHBBHII")           # 20 B

NO_EXPR = 0xFFFFFFFF

OP_SAY = 1
OP_PAGE_BREAK = 2
OP_LINE_BREAK = 3
OP_CHOICE = 4
OP_GOTO = 5
OP_SET = 10
OP_STAT_CHART = 17
OP_FINISH = 20
OP_ABORT = 21
OP_META = 31
OP_IMAGE = 32

RPN_END = 0
RPN_PUSH_NUM = 1
RPN_PUSH_STR = 2


def encode_image_1bit(path: str, align: str = "center",
                      max_w: int = 416, max_h: int = 230) -> dict:
    with Image.open(path) as im:
        if im.mode in ("RGBA", "LA", "P"):
            rgba = im.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            bg.alpha_composite(rgba)
            im = bg
        scale = min(max_w / im.width, max_h / im.height, 1.0)
        nw = max(8, (round(im.width * scale) // 8) * 8)
        nh = max(8, round(im.height * scale))
        im = im.resize((nw, nh), Image.LANCZOS).convert("L")
        bits = im.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
        raw = bits.tobytes()
        packed = packbits(raw)
        use_packbits = len(packed) < len(raw)
        al_code = {"center": 0, "left": 1, "right": 2}.get(align.lower(), 0)
        return {
            "name": os.path.basename(path),
            "w": nw,
            "h": nh,
            "format": 1 if use_packbits else 0,
            "align": al_code,
            "data": packed if use_packbits else raw,
        }


def compile_choicescript(scene_paths: list[str], base_dir: str) -> bytes:
    strings: list[str] = [""]
    str_map: dict[str, int] = {"": 0}
    expr_blob = bytearray()
    insns: list[tuple[int, int, int, int, int]] = []
    opts: list[tuple[int, int, int, int]] = []
    scenes: list[tuple[int, int]] = []
    vars_list: list[tuple[int, int, int]] = []
    var_map: dict[str, int] = {}
    images: list[dict] = []
    img_cache: dict[tuple[str, str], int] = {}

    def s(text: str) -> int:
        if text not in str_map:
            str_map[text] = len(strings)
            strings.append(text)
        return str_map[text]

    def add_expr_val(raw_val: str) -> int:
        off = len(expr_blob)
        txt = raw_val.strip()
        if len(txt) >= 2 and txt[0] == '"' and txt[-1] == '"':
            expr_blob.append(RPN_PUSH_STR)
            expr_blob.extend(struct.pack("<I", s(txt[1:-1])))
        else:
            try:
                num = float(txt)
                expr_blob.append(RPN_PUSH_NUM)
                expr_blob.extend(struct.pack("<d", num))
            except ValueError:
                expr_blob.append(RPN_PUSH_STR)
                expr_blob.extend(struct.pack("<I", s(txt)))
        expr_blob.append(RPN_END)
        return off

    def get_var(name: str, init_val: str = "0") -> int:
        key = name.lower()
        if key not in var_map:
            idx = len(vars_list)
            var_map[key] = idx
            txt = init_val.strip()
            if len(txt) >= 2 and txt[0] == '"' and txt[-1] == '"':
                vars_list.append((s(key), 1, s(txt[1:-1])))
            else:
                try:
                    num = int(float(txt))
                    vars_list.append((s(key), 0, num & 0xFFFFFFFF))
                except ValueError:
                    vars_list.append((s(key), 1, s(txt)))
        return var_map[key]

    title = "Untitled Story"
    author = ""
    raw_lines: list[tuple[int, str]] = []
    for sp in scene_paths:
        with open(sp, encoding="utf-8") as fh:
            for line in fh:
                raw = line.rstrip("\r\n")
                if not raw.strip():
                    raw_lines.append((0, ""))
                    continue
                indent = len(raw) - len(raw.lstrip(" \t"))
                stripped = raw.strip()
                if stripped.startswith("*title "):
                    title = stripped[7:].strip()
                elif stripped.startswith("*author "):
                    author = stripped[8:].strip()
                else:
                    raw_lines.append((indent, stripped))

    insns.append((OP_META, 0, 0, s(f"{title}\x1f{author}"), 0))
    labels: dict[str, int] = {}
    goto_fixups: list[tuple[int, str]] = []
    opt_fixups: list[tuple[int, str]] = []

    i = 0
    while i < len(raw_lines):
        indent, line = raw_lines[i]
        if not line:
            i += 1
            continue
        if line.startswith("*create "):
            parts = line[8:].split(None, 1)
            get_var(parts[0], parts[1] if len(parts) > 1 else "0")
            i += 1
        elif line.startswith("*set "):
            parts = line[5:].split(None, 1)
            vi = get_var(parts[0])
            insns.append((OP_SET, 0, vi, add_expr_val(parts[1] if len(parts) > 1 else "0"), 0))
            i += 1
        elif line.startswith("*label "):
            labels[line[7:].strip().lower()] = len(insns)
            i += 1
        elif line.startswith("*goto "):
            pc = len(insns)
            insns.append((OP_GOTO, 0, 0, 0, 0))
            goto_fixups.append((pc, line[6:].strip().lower()))
            i += 1
        elif line == "*page_break":
            insns.append((OP_PAGE_BREAK, 0, 0, 0, 0))
            i += 1
        elif line == "*line_break":
            insns.append((OP_LINE_BREAK, 0, 0, 0, 0))
            i += 1
        elif line in ("*finish", "*ending"):
            insns.append((OP_FINISH if line == "*finish" else OP_ABORT, 0, 0, 0, 0))
            i += 1
        elif line.startswith("*image "):
            tokens = line[7:].split()
            img_name = tokens[0]
            align = tokens[1] if len(tokens) > 1 else "center"
            key = (img_name, align)
            if key not in img_cache:
                img_path = img_name if os.path.isabs(img_name) else os.path.join(base_dir, img_name)
                if not os.path.exists(img_path):
                    raise FileNotFoundError(f"*image file not found: {img_path}")
                img_cache[key] = len(images)
                images.append(encode_image_1bit(img_path, align=align))
            img_idx = img_cache[key]
            al_code = images[img_idx]["align"]
            insns.append((OP_IMAGE, 0, img_idx, s(img_name), al_code))
            i += 1
        elif line == "*stat_chart":
            rows = []
            i += 1
            while i < len(raw_lines) and (not raw_lines[i][1] or raw_lines[i][0] > indent):
                if raw_lines[i][1]:
                    rows.append(raw_lines[i][1])
                i += 1
            insns.append((OP_STAT_CHART, 0, 0, s("\n".join(rows) + "\n"), 0))
        elif line == "*choice":
            choice_indent = indent
            choice_pc = len(insns)
            opt_start = len(opts)
            insns.append((OP_CHOICE, 0, 0xFFFFFFFF, opt_start, 0))
            choice_count = 0
            i += 1
            end_jumps: list[int] = []
            while i < len(raw_lines):
                li, lt = raw_lines[i]
                if not lt:
                    i += 1
                    continue
                if li <= choice_indent:
                    break
                if lt.startswith("#"):
                    opt_text = lt[1:].strip()
                    opt_target = len(insns)
                    oi = len(opts)
                    opts.append((s(opt_text), NO_EXPR, 0, 0, opt_target))
                    choice_count += 1
                    body_indent = li
                    i += 1
                    while i < len(raw_lines):
                        bi, bt = raw_lines[i]
                        if not bt:
                            i += 1
                            continue
                        if bi <= body_indent:
                            break
                        if bt.startswith("*goto "):
                            gpc = len(insns)
                            insns.append((OP_GOTO, 0, 0, 0, 0))
                            goto_fixups.append((gpc, bt[6:].strip().lower()))
                        elif bt == "*finish":
                            insns.append((OP_FINISH, 0, 0, 0, 0))
                        elif bt == "*ending":
                            insns.append((OP_ABORT, 0, 0, 0, 0))
                        elif bt.startswith("*set "):
                            parts = bt[5:].split(None, 1)
                            vi = get_var(parts[0])
                            insns.append((OP_SET, 0, vi, add_expr_val(parts[1]), 0))
                        elif bt.startswith("*image "):
                            tokens = bt[7:].split()
                            img_name = tokens[0]
                            align = tokens[1] if len(tokens) > 1 else "center"
                            key = (img_name, align)
                            if key not in img_cache:
                                img_path = os.path.join(base_dir, img_name)
                                img_cache[key] = len(images)
                                images.append(encode_image_1bit(img_path, align=align))
                            img_idx = img_cache[key]
                            insns.append((OP_IMAGE, 0, img_idx, s(img_name), images[img_idx]["align"]))
                        elif not bt.startswith("*"):
                            insns.append((OP_SAY, 0, s(bt), 0, 0))
                        i += 1
                    jpc = len(insns)
                    insns.append((OP_GOTO, 0, 0, 0, 0))
                    end_jumps.append(jpc)
                    continue
                i += 1
            op, fl, a, imm, _ = insns[choice_pc]
            insns[choice_pc] = (op, fl, a, imm, choice_count)
            after_pc = len(insns)
            for jpc in end_jumps:
                op, fl, a, _imm, imm2 = insns[jpc]
                insns[jpc] = (op, fl, a, after_pc, imm2)
        elif not line.startswith("*"):
            insns.append((OP_SAY, 0, s(line), 0, 0))
            i += 1
        else:
            i += 1

    insns.append((OP_ABORT, 0, 0, 0, 0))

    for pc, lbl in goto_fixups:
        if lbl not in labels:
            raise ValueError(f"unknown label `{lbl}`")
        op, fl, a, _imm, imm2 = insns[pc]
        insns[pc] = (op, fl, a, labels[lbl], imm2)

    scenes.append((s("startup"), 0))
    order = [0]

    # Pre-register image names into string table before serializing strings.
    for im in images:
        im["name_str"] = s(im["name"])

    str_data = bytearray()
    str_offs = []
    for text in strings:
        str_offs.append(len(str_data))
        str_data.extend(text.encode("utf-8"))
    str_offs.append(len(str_data))
    str_table = b"".join(struct.pack("<I", o) for o in str_offs)

    insn_blob = b"".join(INSN.pack(*x) for x in insns)
    opt_blob = b"".join(OPT.pack(*x) for x in opts)
    scene_blob = b"".join(SCENE.pack(sn, en, 0, 0, 0) for sn, en in scenes)
    var_blob = b"".join(VAR.pack(nm, tp, 0, 0, init) for nm, tp, init in vars_list)
    order_blob = b"".join(struct.pack("<I", o) for o in order)

    insn_off = HEADER.size
    opt_off = insn_off + len(insn_blob)
    expr_off = opt_off + len(opt_blob)
    str_off = expr_off + len(expr_blob)
    str_data_off = str_off + len(str_table)
    scene_off = str_data_off + len(str_data)
    var_off = scene_off + len(scene_blob)
    order_off = var_off + len(var_blob)

    img_hdr_off = order_off + len(order_blob) if images else 0
    img_table_blob = bytearray()
    img_data_blob = bytearray()
    if images:
        data_cursor = img_hdr_off + 4 + len(images) * IMG_ENTRY.size
        for im in images:
            img_table_blob.extend(IMG_ENTRY.pack(
                im["name_str"], im["w"], im["h"], im["format"], im["align"], 0,
                data_cursor, len(im["data"])))
            img_data_blob.extend(im["data"])
            data_cursor += len(im["data"])

    hdr = HEADER.pack(
        MAGIC, VERSION, 0,
        len(insns), insn_off,
        len(expr_blob), expr_off,
        len(strings), str_off,
        len(str_data), str_data_off,
        len(scenes), scene_off,
        len(vars_list), var_off,
        len(order), order_off,
        0, img_hdr_off,
    )
    out = (hdr + insn_blob + opt_blob + bytes(expr_blob) + str_table +
           bytes(str_data) + scene_blob + var_blob + order_blob)
    if images:
        out += struct.pack("<I", len(images)) + bytes(img_table_blob) + bytes(img_data_blob)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("startup", help="Path to startup.txt scene file")
    ap.add_argument("-o", "--out", required=True, help="Output .vnpack v2 file")
    args = ap.parse_args()
    data = compile_choicescript([args.startup], os.path.dirname(os.path.abspath(args.startup)))
    with open(args.out, "wb") as fh:
        fh.write(data)
    print(f"compiled {args.startup} -> {args.out} ({len(data)} bytes)")


if __name__ == "__main__":
    main()
