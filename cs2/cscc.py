#!/usr/bin/env python3
"""cscc.py - ChoiceScript -> .vnpack compiler (tahap 1: parser + audit).

Tahap 1 belum mengeluarkan pack. Tujuannya membuktikan parser memahami korpus
nyata (108 scene, ~171.000 baris) sebelum ada mesin yang dijalankan:

  - setiap direktif dikenali (tidak ada "unknown")
  - setiap *goto / *gosub / *goto_scene / *gosub_scene menunjuk label yang ada
  - setiap label unik di dalam scene-nya
  - jumlah opsi '#...' yang terbaca sama dengan jumlah baris '#...' di sumber

Aturan indentasi ChoiceScript yang dipakai (diambil dari korpus, bukan dugaan):
  *choice            -> opsi '#' berada pada indentasi LEBIH DALAM
  #opsi              -> badan opsi = baris sesudahnya yang lebih dalam
  *if /*elseif       -> badan = baris sesudahnya yang lebih dalam
  *hide_reuse #teks  -> direktif dan opsi boleh berada di satu baris
  *label             -> global untuk scene itu, boleh berada di kedalaman mana pun
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass, field

DIRECTIVES = {
    "title", "author", "scene_list",
    "label", "goto", "goto_scene", "gosub", "gosub_scene", "return", "params",
    "choice", "fake_choice", "if", "elseif", "elsif", "else", "selectable_if",
    "hide_reuse", "disable_reuse", "allow_reuse", "page_break", "line_break",
    "set", "temp", "temp_array", "create", "rand", "looplimit",
    "input_text", "input_number", "stat_chart", "achievement", "achieve",
    "ending", "finish", "comment", "bug", "image", "sound", "music", "script",
    "check_achievements", "save_checkpoint", "restore_checkpoint",
    "sm_init", "sm_download", "product", "print", "achievement_visible",
}
OPTION_MODIFIERS = ("hide_reuse", "disable_reuse", "allow_reuse", "selectable_if")
BLOCK_KINDS = ("choice", "fake_choice", "if", "elseif", "elsif", "else")


@dataclass
class Op:
    kind: str
    line: int
    indent: int = 0
    arg: str = ""                 # teks, atau isi direktif setelah nama
    expr: str = ""                # kondisi / ekspresi mentah
    args: list[str] = field(default_factory=list)
    options: list["Op"] = field(default_factory=list)
    body: list["Op"] = field(default_factory=list)
    modifiers: list[str] = field(default_factory=list)


@dataclass
class Scene:
    name: str
    params: list[str]
    labels: dict[str, int]
    ops: list[Op]
    errors: list[str]
    option_lines: int = 0



def split_args(text: str) -> list:
    """Pisahkan argumen menghormati tanda kutip dan kurung.

    ChoiceScript mengizinkan argumen seperti `"Karmic Stomp"` dan
    `(250 - progress)`; `str.split()` memotong keduanya di tengah dan
    menggeser posisi parameter berikutnya.
    """
    out = []
    cur = []
    depth = 0
    quote = ""
    for ch in text:
        if quote:
            cur.append(ch)
            if ch == quote:
                quote = ""
            continue
        if ch in "\"'":
            quote = ch
            cur.append(ch)
            continue
        if ch == "(":
            depth += 1
            cur.append(ch)
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            cur.append(ch)
            continue
        if ch.isspace() and depth == 0:
            if cur:
                out.append("".join(cur))
                cur = []
            continue
        cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out

def split_directive(text: str) -> tuple[str, str]:
    m = re.match(r"\*([A-Za-z_]+)\s*(.*)$", text)
    return (m.group(1), m.group(2)) if m else ("", text)


def find_option_hash(s: str) -> int:
    """Indeks '#' pertama yang berada di luar tanda kutip (-1 bila tidak ada)."""
    q = None
    for i, ch in enumerate(s):
        if q:
            if ch == q:
                q = None
        elif ch in "\"'":
            q = ch
        elif ch == "#":
            return i
    return -1


def strip_modifiers(s: str) -> tuple[list[str], str]:
    """Pisahkan direktif penyaring opsi dari opsi '#' yang menempel di baris sama.

    Contoh nyata dari korpus:
      *selectable_if (robe != "none") #Take off your current robe.
      *hide_reuse #This idiot talks too much - use Dao and end him in a single move.
    """
    mods: list[str] = []
    cur = s
    while cur.startswith("*"):
        cmd, rest = split_directive(cur)
        if cmd in OPTION_MODIFIERS:
            h = find_option_hash(rest)
            if h >= 0:
                mods.append(cmd + " " + rest[:h].strip())
                return mods, rest[h:]
            mods.append(cmd + " " + rest)
            return mods, ""
        break
    return mods, cur


def parse_scene(name: str, text: str) -> Scene:
    # Tab dan spasi dipakai bercampur di korpus ini; satu tab = satu tingkat indentasi.
    lines = text.replace("\t", "  ").split("\n")
    errors: list[str] = []

    labels: dict[str, int] = {}
    for idx, raw in enumerate(lines):
        m = re.match(r"\s*\*label\s+(\S+)", raw)
        if m:
            if m.group(1) in labels:
                errors.append(f"{name}:{idx+1}: label ganda '{m.group(1)}'")
            labels[m.group(1)] = idx

    params: list[str] = []
    for raw in lines:
        m = re.match(r"\s*\*params\s+(.*)$", raw)
        if m:
            params = m.group(1).split()

    option_lines = sum(1 for raw in lines
                       if not raw.lstrip().startswith("*comment")
                       and re.match(r"\s*(\*[a-z_]+\s+.*)?#", raw))

    def indent_of(i: int) -> int:
        return len(lines[i]) - len(lines[i].lstrip(" "))

    def next_content(i: int) -> int:
        while i < len(lines) and not lines[i].strip():
            i += 1
        return i

    def parse_block(i: int, base: int) -> tuple[list[Op], int]:
        ops: list[Op] = []
        while True:
            i = next_content(i)
            if i >= len(lines):
                return ops, i
            ind = indent_of(i)
            if ind < base:
                return ops, i
            s = lines[i].strip()
            mods, s = strip_modifiers(s)

            if s.startswith("#"):
                opt = Op(kind="option", line=i + 1, indent=ind,
                         arg=re.sub(r"^\[[a-z]+\]\s*", "", s[1:]).strip(), modifiers=mods)
                body, j = parse_block(i + 1, ind + 1)
                opt.body = body
                ops.append(opt)
                i = j if j > i + 1 else i + 1
                continue

            if s.startswith("*"):
                cmd, rest = split_directive(s)
                if cmd not in DIRECTIVES:
                    errors.append(f"{name}:{i+1}: direktif tidak dikenal *{cmd}")
                    i += 1
                    continue
                if cmd in ("choice", "fake_choice"):
                    opts, j = parse_block(i + 1, ind + 1)
                    ops.append(Op(kind=cmd, line=i + 1, indent=ind, modifiers=mods, options=opts))
                    i = j
                    continue
                if cmd in BLOCK_KINDS:
                    body, j = parse_block(i + 1, ind + 1)
                    ops.append(Op(kind=cmd, line=i + 1, indent=ind, modifiers=mods,
                                  expr=rest, arg=rest, body=body))
                    i = j
                    continue
                ops.append(Op(kind=cmd, line=i + 1, indent=ind, modifiers=mods,
                              arg=rest, expr=rest if cmd in ("selectable_if",) else "",
                              args=split_args(rest)))
                i += 1
                continue

            ops.append(Op(kind="say", line=i + 1, indent=ind, arg=s))
            i += 1

    ops, _ = parse_block(0, 0)
    return Scene(name=name, params=params, labels=labels, ops=ops, errors=errors,
                 option_lines=option_lines)


def walk(ops: list[Op]):
    for op in ops:
        yield op
        yield from walk(op.body)
        yield from walk(op.options)


def audit(scenes: dict[str, Scene]) -> dict:
    unresolved: list[str] = []
    dynamic: list[str] = []
    counted_options = 0
    for sc in scenes.values():
        counted_options += sum(1 for op in walk(sc.ops) if op.kind == "option")
        for op in walk(sc.ops):
            if op.kind in ("goto", "gosub") and op.args:
                if op.args[0].startswith("{"):
                    dynamic.append(f"{sc.name}:{op.line}: *{op.kind} {op.args[0]}")
                elif op.args[0] not in sc.labels:
                    unresolved.append(f"{sc.name}:{op.line}: *{op.kind} '{op.args[0]}' tidak ada di scene")
            elif op.kind in ("goto_scene", "gosub_scene") and op.args:
                target = op.args[0]
                if target.startswith("{"):
                    dynamic.append(f"{sc.name}:{op.line}: *{op.kind} {target}")
                elif target not in scenes:
                    unresolved.append(f"{sc.name}:{op.line}: *{op.kind} scene '{target}' tidak ada")
                elif len(op.args) > 1 and op.args[1] not in scenes[target].labels:
                    par = scenes[target].params
                    if not par:  # scene tanpa *params: argumen kedua wajib label
                        unresolved.append(
                            f"{sc.name}:{op.line}: *{op.kind} {target} '{op.args[1]}' bukan label")
    return {
        "scenes": len(scenes),
        "options_in_source": sum(sc.option_lines for sc in scenes.values()),
        "options_parsed": counted_options,
        "unresolved": unresolved,
        "dynamic_targets": dynamic,
        "parse_errors": [e for sc in scenes.values() for e in sc.errors],
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="ChoiceScript parser/audit (tahap 1)")
    ap.add_argument("scene_dir")
    ap.add_argument("--out", default="")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    scenes: dict[str, Scene] = {}
    for fn in sorted(os.listdir(args.scene_dir)):
        if not fn.endswith(".txt"):
            continue
        with open(os.path.join(args.scene_dir, fn), encoding="utf-8", errors="replace") as f:
            scenes[fn[:-4]] = parse_scene(fn[:-4], f.read())

    report = audit(scenes)
    counts = Counter(op.kind for sc in scenes.values() for op in walk(sc.ops))
    report["op_kinds"] = dict(counts.most_common())
    clean = (not report["unresolved"] and not report["parse_errors"]
             and report["options_parsed"] == report["options_in_source"])
    report["clean"] = clean

    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
    elif not args.quiet:
        print(f"scene          : {report['scenes']}")
        print(f"ops            : {sum(counts.values())} ({len(counts)} jenis)")
        for k, v in counts.most_common(14):
            print(f"   {k:16s} {v}")
        print(f"opsi '#...'    : sumber {report['options_in_source']} vs terbaca {report['options_parsed']}")
        print(f"tak terpecah   : {len(report['unresolved'])}")
        for u in report["unresolved"][:8]:
            print("   ", u)
        print(f"parse error    : {len(report['parse_errors'])}")
        for e in report["parse_errors"][:5]:
            print("   ", e)
        print("STATUS         :", "BERSIH" if clean else "PERLU DIPERBAIKI")
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=1, ensure_ascii=False)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
