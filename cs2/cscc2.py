#!/usr/bin/env python3
"""cscc2.py - ChoiceScript -> .vnpack versi 2 (tahap 3).

Kompilasi 108 scene menjadi satu pack: instruksi linear 16 byte, lompatan
diselesaikan ke indeks instruksi, ekspresi dipracompile jadi RPN, teks dengan
interpolasi ${...} dipecah menjadi satu string bertanda \\x01 + tabel ekspresi.

Direktif yang belum didukung TIDAK dibuang diam-diam: dikeluarkan sebagai
OP_UNSUPPORTED bersama nama aslinya, lalu dihitung di laporan.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Harus sama dengan vnp2::kNoStr di firmware. Kalau pakai 0, VM membacanya sebagai
# string #0 -- dan `*goto_scene intro` (tanpa label) gagal dengan pesan label acak.
NO_STR = 0xFFFFFFFF

import cscc
import csexpr
import vnpk2 as V

UNSUPPORTED = {
    "stat_chart", "input_text", "input_number", "achievement", "achieve", "image",
    "sound", "music", "script", "save_checkpoint", "restore_checkpoint", "sm_init",
    "sm_download", "product", "print", "bug", "title", "author", "scene_list",
    "achievement_visible", "check_achievements", "temp_array", "looplimit",
    "ending", "params", "comment",
}
HAS_COND = 4


class ExprCompiler:
    """Token ChoiceScript -> program RPN.

    Semantik mengikuti csexpr.py (yang sudah diuji 2.042 kasus terhadap mesin
    asli): literal angka disimpan sebagai TEKS, tanpa presedensi operator,
    tanpa operator unary, satu operator per tingkat kurung.
    """

    def __init__(self, writer: V.Writer, var_index: dict[str, int]):
        self.w = writer
        self.var_index = var_index

    def compile(self, expr: str) -> bytes:
        toks = csexpr.tokenize(expr)
        node = self._expr(toks)
        if toks:
            raise csexpr.ExprError(f"expected no more tokens, found {toks[0].name}")
        out = bytearray()
        self._emit(node, out)
        out.append(0)
        return bytes(out)

    # --- tata bahasa ---------------------------------------------------------
    def _expr(self, toks: list[csexpr.Tok]):
        if not toks:
            raise csexpr.ExprError("no expression specified")
        left = self._value(toks)
        if not toks or toks[0].name in ("CLOSE_PARENTHESIS", "CLOSE_CURLY", "CLOSE_BRACKET"):
            return left
        op = toks[0]
        if op.name != "OPERATOR":
            raise csexpr.ExprError(f"expected OPERATOR, was {op.name}")
        toks.pop(0)
        right = self._value(toks)
        return ("op", op.value, left, right)

    def _value(self, toks: list[csexpr.Tok]):
        if not toks:
            raise csexpr.ExprError("expected a value")
        t = toks.pop(0)
        if t.name == "OPEN_PARENTHESIS":
            node = self._expr(toks)
            if not toks or toks[0].name != "CLOSE_PARENTHESIS":
                raise csexpr.ExprError("kurung penutup tidak ada")
            toks.pop(0)
            return node
        if t.name == "OPEN_CURLY":
            # {nama} = ambil variabel yang namanya dihitung saat dijalankan
            inner = self._expr(toks)
            if not toks or toks[0].name != "CLOSE_CURLY":
                raise csexpr.ExprError("kurung penutup {...} tidak ada")
            toks.pop(0)
            return ("dynname", inner)
        if t.name == "FUNCTION":
            if not toks or toks[0].name != "OPEN_PARENTHESIS":
                raise csexpr.ExprError(f"expected OPEN_PARENTHESIS after {t.value}")
            toks.pop(0)
            arg = self._expr(toks)
            if not toks or toks[0].name != "CLOSE_PARENTHESIS":
                raise csexpr.ExprError(f"kurung penutup fungsi {t.value} tidak ada")
            toks.pop(0)
            return ("func", t.value, arg)
        if t.name == "NUMBER":
            return ("str", str(t.value))
        if t.name == "STRING":
            return ("interp", str(t.value))
        if t.name == "VAR":
            if t.value == "true":
                return ("bool", True)
            if t.value == "false":
                return ("bool", False)
            segs = []
            while toks and toks[0].name in ("OPEN_BRACKET", "OPEN_CURLY"):
                close = "CLOSE_BRACKET" if toks[0].name == "OPEN_BRACKET" else "CLOSE_CURLY"
                toks.pop(0)
                inner = self._expr(toks)
                if not toks or toks[0].name != close:
                    raise csexpr.ExprError(f"kurung penutup {close} tidak ada")
                toks.pop(0)
                segs.append(inner)
            if segs:
                return ("dyn", t.value, segs)
            return ("var", t.value)
        raise csexpr.ExprError(f"unexpected token {t.name}")

    # --- emisi ---------------------------------------------------------------
    def _emit_name(self, base: str, segs: list, out: bytearray) -> None:
        """Rangkai `base_seg1_seg2` seperti mesin asli (pemisah garis bawah)."""
        out += bytes([V.R_PUSH_STR]) + self.w.str(base).to_bytes(4, "little")
        for seg in segs:
            out += bytes([V.R_PUSH_STR]) + self.w.str("_").to_bytes(4, "little")
            out += bytes([V.R_OP, V.RPN_OPERATORS.index("&")])   # &
            self._emit(seg, out)
            out += bytes([V.R_OP, V.RPN_OPERATORS.index("&")])

    def _emit_interp(self, text: str, out: bytearray) -> None:
        """String literal yang berisi ${...} diisi nilainya saat dijalankan."""
        if "${" not in text:
            out += bytes([V.R_PUSH_STR]) + self.w.str(text).to_bytes(4, "little")
            return
        parts: list[str] = []
        i = 0
        while i < len(text):
            j = text.find("${", i)
            if j < 0:
                parts.append(text[i:])
                break
            parts.append(text[i:j])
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
            parts.append("\x02" + text[j + 2:k])
            i = k + 1

        def push_part(part: str) -> None:
            nonlocal out
            if part.startswith("\x02"):
                self._emit(self._expr(csexpr.tokenize(part[1:])), out)
            else:
                out += bytes([V.R_PUSH_STR]) + self.w.str(part).to_bytes(4, "little")

        push_part(parts[0])
        for part in parts[1:]:
            push_part(part)
            out += bytes([V.R_OP, V.RPN_OPERATORS.index("&")])

    def _emit(self, node, out: bytearray) -> None:
        kind = node[0]
        if kind == "str":
            out += bytes([V.R_PUSH_STR]) + self.w.str(node[1]).to_bytes(4, "little")
        elif kind == "var":
            idx = self.var_index.get(node[1])
            if idx is None:
                idx = len(self.w.vars)
                self.var_index[node[1]] = idx
                self.w.vars.append(V.Var(name_str=self.w.str(node[1]), type=0, init=0))
            out += bytes([V.R_PUSH_VAR]) + idx.to_bytes(4, "little")
        elif kind == "bool":
            out += bytes([V.R_PUSH_BOOL, 1 if node[1] else 0])
        elif kind == "dyn":
            self._emit_name(node[1], node[2], out)
            out += bytes([V.R_DYN_GET])
        elif kind == "dynname":
            self._emit(node[1], out)
            out += bytes([V.R_DYN_GET])
        elif kind == "interp":
            self._emit_interp(node[1], out)
        elif kind == "func":
            if node[1] not in V.RPN_FUNCTIONS:
                raise csexpr.ExprError(f"unknown function {node[1]}")
            self._emit(node[2], out)
            out += bytes([V.R_FUNC, V.RPN_FUNCTIONS.index(node[1])])
        elif kind == "op":
            if node[1] not in V.RPN_OPERATORS:
                raise csexpr.ExprError(f"operator {node[1]} tidak ada di tabel RPN")
            self._emit(node[2], out)
            self._emit(node[3], out)
            out += bytes([V.R_OP, V.RPN_OPERATORS.index(node[1])])
        else:
            raise csexpr.ExprError(f"node tidak dikenal {kind}")


def collect_options(items, conds=None):
    """Opsi di dalam *choice boleh berada di bawah *if/*else.

    ChoiceScript hanya menampilkan opsi itu bila kondisinya benar, jadi kondisinya
    digabung dengan syarat *selectable_if milik opsi tersebut. Tanpa ini, seluruh
    opsi bersyarat (dan label di dalamnya) hilang tanpa pesan.
    """
    conds = list(conds or [])
    for it in items:
        if it.kind == "option":
            yield it, list(conds)
        elif it.kind in ("if", "elseif", "elsif") and "#" in str(it.arg):
            # Bentuk inline `*if (syarat) #Teks opsi`: teks opsi ada di direktif,
            # isi opsi ada di body. Dibungkus sebagai option supaya teksnya ikut
            # tampil dan seluruh isinya (termasuk *choice/*label di dalam) dikompilasi.
            cond, text = str(it.arg).split("#", 1)
            mods = list(getattr(it, "modifiers", []) or [])
            if cond.strip():
                mods.append(f"selectable_if {cond.strip()}")
            yield cscc.Op(kind="option", line=getattr(it, "line", 0), arg=text.strip(),
                          body=it.body, modifiers=mods), list(conds)
        elif it.kind in ("if", "elseif", "elsif"):
            yield from collect_options(it.body, conds + [it.expr.strip()])
        elif it.kind == "else":
            yield from collect_options(it.body, conds)


def split_interp(text: str) -> tuple[str, list[str]]:
    """Teks ${...} -> satu string dengan penanda \x01 + daftar ekspresi berurutan."""
    out: list[str] = []
    exprs: list[str] = []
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
        exprs.append(text[j + 2:k])
        out.append("\x01")
        i = k + 1
    return "".join(out), exprs


def load_input_scenes(input_path: str) -> tuple[dict[str, str], str]:
    """Load ChoiceScript scenes from a .txt folder, a compiled .html, or a wrapper folder."""
    path = os.path.abspath(input_path)
    if os.path.isdir(path):
        entries = [e for e in sorted(os.listdir(path)) if not e.startswith(".")]
        has_txt = any(e.endswith(".txt") and os.path.isfile(os.path.join(path, e)) for e in entries)
        has_html = any(e.lower().endswith((".html", ".htm")) and os.path.isfile(os.path.join(path, e)) for e in entries)
        if not has_txt and not has_html:
            subdirs = [e for e in entries if os.path.isdir(os.path.join(path, e))]
            if len(subdirs) == 1:
                path = os.path.join(path, subdirs[0])

    html_file: str | None = None
    if os.path.isfile(path) and path.lower().endswith((".html", ".htm")):
        html_file = path
    elif os.path.isdir(path):
        txt_files = sorted(f for f in os.listdir(path) if f.endswith(".txt") and os.path.isfile(os.path.join(path, f)))
        if txt_files:
            out: dict[str, str] = {}
            for f in txt_files:
                with open(os.path.join(path, f), encoding="utf-8", errors="replace") as fh:
                    out[f[:-4]] = fh.read()
            return out, path
        html_files = sorted(f for f in os.listdir(path)
                            if f.lower().endswith((".html", ".htm")) and os.path.isfile(os.path.join(path, f)))
        for hf in html_files:
            hp = os.path.join(path, hf)
            with open(hp, encoding="utf-8", errors="replace") as fh:
                if re.search(r"allScenes\s*=\s*\{", fh.read(2 * 1024 * 1024)):
                    html_file = hp
                    break
        if html_file is None and html_files:
            html_file = os.path.join(path, html_files[0])

    if html_file:
        html_txt = open(html_file, encoding="utf-8", errors="replace").read()
        m = re.search(r"allScenes\s*=\s*(\{)", html_txt)
        if not m:
            raise SystemExit(f"cscc2: could not find 'allScenes = {{' in {html_file}")
        all_scenes, _ = json.JSONDecoder().raw_decode(html_txt, m.start(1))
        out = {name: "\n".join(sc.get("lines", [])) for name, sc in all_scenes.items()}
        return out, os.path.dirname(html_file)

    return {}, path


def main() -> int:
    ap = argparse.ArgumentParser(description="Compile ChoiceScript -> .vnpack v2")
    ap.add_argument("scene_dir")
    ap.add_argument("-o", "--out", default="story.vnpack")
    ap.add_argument("--only", default="", help="comma-separated scene list (testing)")
    ap.add_argument("--max-img-w", type=int, default=416, help="max width for embedded *image (px)")
    ap.add_argument("--max-img-h", type=int, default=230, help="max height for embedded *image (px)")
    ap.add_argument("--no-images", action="store_true", help="skip embedding *image assets")
    args = ap.parse_args()

    scene_texts, asset_dir = load_input_scenes(args.scene_dir)
    parent_dir = os.path.dirname(asset_dir)
    img_cache: dict[tuple[str, str], int] = {}

    def packbits(data: bytes) -> bytes:
        out = bytearray()
        idx, length = 0, len(data)
        while idx < length:
            run = 1
            while idx + run < length and data[idx + run] == data[idx] and run < 128:
                run += 1
            if run >= 3:
                out.append(257 - run)
                out.append(data[idx])
                idx += run
            else:
                start = idx
                while idx < length and idx - start < 128:
                    k = idx + 1
                    while k < length and data[k] == data[idx] and k - idx < 3:
                        k += 1
                    if k - idx >= 3:
                        break
                    idx = min(k, start + 128)
                out.append(idx - start - 1)
                out.extend(data[start:idx])
        return bytes(out)

    def resolve_and_encode_image(img_name: str, align_str: str) -> int | None:
        if args.no_images:
            return None
        try:
            from PIL import Image
        except ImportError:
            return None
        key = (img_name, align_str)
        if key in img_cache:
            return img_cache[key]
        candidates = [
            os.path.join(asset_dir, img_name),
            os.path.join(parent_dir, img_name),
            os.path.join(asset_dir, "images", img_name),
            os.path.join(parent_dir, "images", img_name),
        ]
        found = next((p for p in candidates if os.path.isfile(p)), None)
        if not found:
            target_low = os.path.basename(img_name).lower()
            for search_dir in (asset_dir, os.path.join(asset_dir, "images")):
                if os.path.isdir(search_dir):
                    for fn in os.listdir(search_dir):
                        cand = os.path.join(search_dir, fn)
                        if fn.lower() == target_low and os.path.isfile(cand):
                            found = cand
                            break
                if found:
                    break
        if not found:
            return None
        with Image.open(found) as im:
            had_alpha = im.mode in ("RGBA", "LA", "P")
            if had_alpha:
                rgba = im.convert("RGBA")
                bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
                bg.alpha_composite(rgba)
                im = bg
                ink_bbox = im.convert("L").point(lambda v: 255 if v < 245 else 0).getbbox()
                if ink_bbox:
                    x0, y0, x1, y1 = ink_bbox
                    pad = 4
                    im = im.crop((
                        max(0, x0 - pad), max(0, y0 - pad),
                        min(im.width, x1 + pad), min(im.height, y1 + pad),
                    ))
            scale = min(args.max_img_w / im.width, args.max_img_h / im.height, 1.0)
            nw = max(8, (round(im.width * scale) // 8) * 8)
            nh = max(8, round(im.height * scale))
            im = im.resize((nw, nh), Image.LANCZOS).convert("L")
            bits = im.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
            raw = bits.tobytes()
            packed = packbits(raw)
            use_packbits = len(packed) < len(raw)
            al_code = {"center": 0, "left": 1, "right": 2}.get(align_str.lower(), 0)
            idx = len(w.images)
            w.images.append(V.ImageAsset(
                name_str=w.str(os.path.basename(found)),
                w=nw, h=nh, fmt=1 if use_packbits else 0, align=al_code,
                data=packed if use_packbits else raw,
            ))
            img_cache[key] = idx
            return idx

    all_names = sorted(scene_texts.keys())
    names = [n for n in all_names if n in args.only.split(",")] if args.only else all_names

    scenes: dict[str, cscc.Scene] = {}
    for n in names:
        scenes[n] = cscc.parse_scene(n, scene_texts[n])

    w = V.Writer()
    unsupported = Counter()
    errors: list[str] = []
    stats = Counter()
    var_index: dict[str, int] = {}
    ec = ExprCompiler(w, var_index)

    def expr_off(expr: str, where: str) -> int:
        if os.environ.get("VN_DEBUG_EXPR"):
            print(f"EXPR {where}: {expr!r}", file=sys.stderr, flush=True)
        try:
            return w.add_expr(ec.compile(expr))
        except csexpr.ExprError as e:
            errors.append(f"{where}: '{expr}' -> {e}")
            return w.add_expr(bytes([V.R_PUSH_BOOL, 0, 0]))

    def name_off(target: str, where: str) -> int:
        """Kompilasi SASARAN dinamis (`dao[dao_name]["exp"]`, `{atr}`) jadi string nama."""
        text = target.strip()
        try:
            blob = bytearray()
            if text.startswith("{") and text.endswith("}"):
                ec._emit(ec._expr(csexpr.tokenize(text[1:-1])), blob)
            else:
                node = ec._expr(csexpr.tokenize(text))
                if node[0] == "dyn":
                    ec._emit_name(node[1], node[2], blob)
                else:
                    ec._emit(node, blob)   # nilainya sendiri adalah nama variabel
            blob.append(0)
            return w.add_expr(bytes(blob))
        except csexpr.ExprError as e:
            errors.append(f"{where}: '{target}' -> {e}")
            blob = bytearray([V.R_PUSH_STR]) + w.str("").to_bytes(4, "little") + b"\x00"
            return w.add_expr(bytes(blob))

    meta_title = ""
    meta_author = ""
    for n in names:  # pastikan semua *create masuk tabel variabel lebih dulu
        for op in cscc.walk(scenes[n].ops):
            if op.kind == "title":
                meta_title = (op.arg or "").strip()
            elif op.kind == "author":
                meta_author = (op.arg or "").strip()
            if op.kind in ("create", "temp", "set", "rand") and op.args:
                name = op.args[0].lower()
                if name not in var_index:
                    var_index[name] = len(w.vars)
                    w.vars.append(V.Var(name_str=w.str(name), type=0, init=0))

    # Instruksi pc 0: judul/penulis, dibaca Pack2::open() untuk layar awal.
    w.emit(V.OP_META, imm=w.str(f"{meta_title}\x1f{meta_author}"))

    order: list[str] = []      # isi *scene_list dari startup.scene
    missing: list[str] = []    # rujukan ke scene/label yang tidak ada di korpus

    for n in names:
        sc = scenes[n]
        entry_pc = len(w.insns)
        label_pc: dict[str, int] = {}
        fixups: list[tuple[int, str, str]] = []   # (pc, target, lokasi)

        def trap(w_, msg: str, where: str) -> int:
            pc = w_.emit(V.OP_UNSUPPORTED, a=w_.str(msg), imm=w_.str(where))
            w_.emit(V.OP_ABORT)
            return pc

        def emit_ops(ops: list[cscc.Op]) -> None:
            i = 0
            while i < len(ops):
                op = ops[i]
                k = op.kind
                if k == "label":
                    label_pc[op.arg.strip()] = len(w.insns)
                    i += 1
                    continue
                if k in ("if", "elseif", "elsif"):
                    # kumpulkan rantai if / elseif / else
                    chain: list[tuple[str | None, list[cscc.Op]]] = []
                    j = i
                    while j < len(ops) and ops[j].kind in ("if", "elseif", "elsif", "else"):
                        o = ops[j]
                        chain.append((None if o.kind == "else" else o.expr, o.body))
                        j += 1
                    jumps: list[int] = []
                    for cond, body in chain:
                        jf = -1
                        if cond is not None:
                            jf = w.emit(V.OP_IF, imm=expr_off(cond, f"{n}:{op.line}"))
                            stats["if"] += 1
                        emit_ops(body)
                        if (cond, body) is not chain[-1]:
                            jumps.append(w.emit(V.OP_GOTO))
                        if jf >= 0:
                            w.insns[jf].imm2 = len(w.insns)
                    for pos in jumps:
                        w.insns[pos].imm = len(w.insns)
                    i = j
                    continue
                if k in ("choice", "fake_choice"):
                    gathered = list(collect_options(op.options))
                    opt_start = len(w.opts)
                    for o, _conds in gathered:
                        w.opts.append(V.Opt(text_str=w.str(o.arg), cond_expr=0xFFFF, flags=0, target_pc=0))
                    w.emit(V.OP_CHOICE, a=0xFFFF, imm=opt_start, imm2=len(gathered))
                    stats[k] += 1
                    ends: list[int] = []
                    for idx, (o, conds) in enumerate(gathered):
                        w.opts[opt_start + idx].target_pc = len(w.insns)
                        allconds = list(conds)
                        for m in o.modifiers:
                            if m.startswith("selectable_if"):
                                allconds.append(m[len("selectable_if"):].strip())
                            elif m.startswith("hide_reuse"):
                                w.opts[opt_start + idx].flags |= 1
                            elif m.startswith("disable_reuse"):
                                w.opts[opt_start + idx].flags |= 2
                        if len(allconds) == 1:
                            cond = allconds[0]
                        elif len(allconds) > 1:
                            # Bahasa ini tidak punya presedensi: gabungan syarat harus
                            # bersarang dengan kurung, bukan dirangkai rata.
                            cond = allconds[0]
                            for c in allconds[1:]:
                                cond = f"({cond}) and ({c})"
                        if allconds:
                            w.opts[opt_start + idx].cond_expr = expr_off(cond, f"{n}:{o.line}")
                            w.opts[opt_start + idx].flags |= HAS_COND
                        emit_ops(o.body)
                        if not w.insns or w.insns[-1].op not in (
                                V.OP_GOTO, V.OP_GOTO_SCENE, V.OP_RETURN, V.OP_END,
                                V.OP_FINISH, V.OP_ABORT):
                            ends.append(w.emit(V.OP_GOTO))
                    for pos in ends:
                        w.insns[pos].imm = len(w.insns)
                    i += 1
                    continue
                if k == "say" and n == "startup" and op.arg.strip() in names:
                    # Di startup.scene, nama scene berdiri sendiri adalah isi
                    # *scene_list - urutan main, bukan teks yang dibaca pemain.
                    order.append(op.arg.strip())
                    i += 1
                    continue
                if k == "say":
                    text, exprs = split_interp(op.arg)
                    interp_off = 0
                    if exprs:
                        # program dulu, baru tabel di belakangnya (tabel harus utuh)
                        offs = [expr_off(e, f"{n}:{op.line}") for e in exprs]
                        interp_off = w.interp_table(len(offs))
                        for slot, o in enumerate(offs):
                            w.set_interp(interp_off, slot, o)
                    w.emit(V.OP_SAY, a=w.str(text), imm=interp_off, imm2=len(exprs))
                    stats["say"] += 1
                elif k == "page_break":
                    w.emit(V.OP_PAGE_BREAK); stats["page_break"] += 1
                elif k == "line_break":
                    w.emit(V.OP_LINE_BREAK); stats["line_break"] += 1
                elif k == "goto":
                    tgt = (op.args[0] if op.args else "").strip()
                    if tgt.startswith("{"):
                        w.emit(V.OP_GOTO_DYN, imm=name_off(tgt[1:-1], f"{n}:{op.line}"))
                        stats["goto"] += 1
                    else:
                        fixups.append((w.emit(V.OP_GOTO), tgt, f"{n}:{op.line}"))
                        stats["goto"] += 1
                elif k == "gosub":
                    tgt = (op.args[0] if op.args else "").strip()
                    if tgt.startswith("{"):
                        w.emit(V.OP_GOSUB_DYN, imm=name_off(tgt[1:-1], f"{n}:{op.line}"))
                    else:
                        # *gosub <label> [argumen...] -- argumen juga didukung, dipakai
                        # oleh pola sbr: *label opinion -> *gosub main_opinion char true ...
                        for arg in op.args[1:]:
                            w.emit(V.OP_PUSH_ARG, imm=expr_off(arg, f"{n}:{op.line}"))
                        fixups.append((w.emit(V.OP_GOSUB), tgt, f"{n}:{op.line}"))
                    stats["gosub"] += 1
                elif k == "goto_scene":
                    tgt = (op.args[0] if op.args else "").strip()
                    if tgt.startswith("{"):
                        w.emit(V.OP_GOTO_SCENE_DYN, imm=name_off(tgt[1:-1], f"{n}:{op.line}"))
                    elif tgt not in names:
                        missing.append(f"{n}:{op.line}: *goto_scene '{tgt}' (scene tidak ada)")
                        trap(w, f"scene '{tgt}' tidak ada", f"{n}:{op.line}")
                    else:
                        w.emit(V.OP_GOTO_SCENE, a=names.index(tgt),
                               imm=w.str(op.args[1]) if len(op.args) > 1 else NO_STR)
                    stats["goto_scene"] += 1
                elif k == "gosub_scene":
                    tgt = (op.args[0] if op.args else "").strip()
                    if tgt.startswith("{"):
                        for arg in op.args[1:]:
                            w.emit(V.OP_PUSH_ARG, imm=expr_off(arg, f"{n}:{op.line}"))
                        w.emit(V.OP_GOSUB_SCENE_DYN, imm=name_off(tgt[1:-1], f"{n}:{op.line}"))
                    elif tgt not in names:
                        # Sisi cerita opsional yang tidak disertakan penulis: catat
                        # dan lanjutkan, jangan hentikan cerita di tengah jalan.
                        missing.append(f"{n}:{op.line}: *gosub_scene '{tgt}' (scene tidak ada)")
                        w.emit(V.OP_UNSUPPORTED, a=w.str("gosub_scene"),
                               imm=w.str(f"{tgt}\x1f{n}:{op.line}"))
                    else:
                        call_args = op.args[2:]
                        for arg in call_args:
                            w.emit(V.OP_PUSH_ARG, imm=expr_off(arg, f"{n}:{op.line}"))
                        w.emit(V.OP_GOSUB_SCENE, a=names.index(tgt),
                               imm=w.str(op.args[1]) if len(op.args) > 1 else NO_STR,
                               imm2=len(call_args))
                    stats["gosub_scene"] += 1
                elif k == "params":
                    # Parameter subrutin: VM mengikat nilai OP_PUSH_ARG ke nama-nama ini.
                    w.emit(V.OP_PARAMS, imm=w.str("\x1f".join(op.args)))
                    stats["params"] += 1
                elif k == "finish":
                    w.emit(V.OP_FINISH); stats["finish"] += 1
                elif k == "ending":
                    w.emit(V.OP_ABORT); stats["ending"] += 1
                elif k == "return":
                    w.emit(V.OP_RETURN); stats["return"] += 1
                elif k in ("set", "create", "temp"):
                    if len(op.args) >= 2:
                        target = op.args[0].lower()
                        value = " ".join(op.args[1:])
                        if value[:2] in ("%+", "%-") or value[:1] in "+-&*/^":
                            value = f"{target} {value}"
                        if "[" in target or target.startswith("{"):
                            # Sasaran dinamis: `dao[dao_name]["exp"]`, `{atr}`.
                            w.emit(V.OP_SET_DYN,
                                   imm=name_off(target, f"{n}:{op.line}"),
                                   imm2=expr_off(value, f"{n}:{op.line}"))
                        else:
                            idx = var_index.setdefault(target, len(w.vars))
                            if idx == len(w.vars):
                                w.vars.append(V.Var(name_str=w.str(target), type=0, init=0))
                            opc = V.OP_SET if k != "temp" else V.OP_TEMP_INIT
                            w.emit(opc, a=idx, imm=expr_off(value, f"{n}:{op.line}"))
                        stats[k] += 1
                elif k == "temp_array":
                    # *temp_array <nama> <jumlah> [nilai awal]
                    # Mesin asli menyimpan elemen sebagai variabel "<nama>_<i>",
                    # jadi ketiga bentuk akses (literal, dinamis, interpolasi)
                    # bekerja tanpa jalur khusus.
                    if len(op.args) >= 2 and op.args[1].strip().isdigit():
                        name = op.args[0].strip().lower()
                        count = int(op.args[1].strip())
                        init = " ".join(op.args[2:]).strip() if len(op.args) > 2 else "0"
                        for elem in range(1, count + 1):
                            vname = f"{name}_{elem}"
                            idx = var_index.get(vname)
                            if idx is None:
                                idx = len(w.vars)
                                var_index[vname] = idx
                                w.vars.append(V.Var(name_str=w.str(vname), type=0, init=0))
                            w.emit(V.OP_TEMP_INIT, a=idx, imm=expr_off(init, f"{n}:{op.line}"))
                        w.emit(V.OP_ARRAY_DECL, imm=w.str(f"{name}\x1f{count}\x1f{init}"))
                        stats["temp_array"] += 1
                    else:
                        unsupported[k] += 1
                        w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                elif k in ("title", "author", "scene_list", "sm_init", "sm_download",
                           "looplimit", "bug", "comment"):
                    # Metadata/penanda penulis: tidak menghasilkan layar apa pun.
                    # *title/*author disimpan ke satu instruksi kMeta di awal pack
                    # (lihat penyisipan setelah loop scene), sisanya no-op.
                    stats[k] += 1
                elif k == "achievement":
                    # Deklarasi achievement (startup): id, [visible 0|1], judul,
                    # beserta 2 baris deskripsi terindentasi di bawahnya.
                    j = i + 1
                    while j < len(ops) and ops[j].indent > op.indent:
                        j += 1
                    stats["achievement"] += 1
                    i = j
                    continue
                elif k == "achieve":
                    # *achieve <id> -> pemberitahuan singkat, bukan teks cerita.
                    w.emit(V.OP_UNSUPPORTED, a=w.str("achieve"), imm=w.str((op.arg or "").strip()))
                    stats["achieve"] += 1
                elif k == "stat_chart":
                    # Blok: baris lebih dalam adalah isinya (percent/opposed_pair/text).
                    # Dikumpulkan di sini supaya label-labelnya tidak tercetak sebagai teks.
                    raw_entries = []
                    j = i + 1
                    while j < len(ops) and ops[j].indent > op.indent:
                        o = ops[j]
                        if o.kind == "say" and (o.arg or "").strip():
                            raw_entries.append((o.indent, o.arg.strip()))
                        j += 1
                    spec = []
                    m_idx = 0
                    while m_idx < len(raw_entries):
                        ent_ind, ent = raw_entries[m_idx]
                        parts = ent.split()
                        head = parts[0].lower() if parts else ""
                        if head in ("text", "percent") and len(parts) >= 2:
                            if parts[1].startswith(("(", '"')) or "(" in parts[1]:
                                spec.append(f"{head} {ent.split(None, 1)[1]}")
                            else:
                                var_low = parts[1].lower()
                                lbl = " ".join(parts[2:])
                                spec.append(f"{head} {var_low}" + (f" {lbl}" if lbl else ""))
                            m_idx += 1
                        elif head == "opposed_pair" and len(parts) >= 2:
                            var_raw = parts[1]
                            left_rest = " ".join(parts[2:])
                            sub_labels = []
                            k_idx = m_idx + 1
                            while k_idx < len(raw_entries):
                                s_ind, s_txt = raw_entries[k_idx]
                                s_head = s_txt.split(None, 1)[0].lower()
                                if s_ind <= ent_ind or s_head in ("text", "percent", "opposed_pair"):
                                    break
                                sub_labels.append(s_txt)
                                k_idx += 1
                            spec.append(f"opposed_pair {var_raw.lower()}")
                            if len(sub_labels) >= 2:
                                spec.append(sub_labels[0])
                                spec.append(sub_labels[1])
                            elif len(sub_labels) == 1:
                                spec.append(left_rest if left_rest else var_raw)
                                spec.append(sub_labels[0])
                            else:
                                spec.append(left_rest if left_rest else var_raw)
                                spec.append("")
                            m_idx = k_idx
                        else:
                            spec.append(ent)
                            m_idx += 1
                    w.emit(V.OP_STAT_CHART, imm=w.str("\n".join(spec)))
                    stats["stat_chart"] += 1
                    i = j
                    continue
                elif k in ("input_text", "input_number"):
                    # *input_text var / *input_number var min max
                    # The VM stops here and hands the editor to the activity; the
                    # variable is written when the player confirms.
                    if not op.args:
                        unsupported[k] += 1
                        w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                    else:
                        target = op.args[0].strip().lower()
                        idx = var_index.get(target)
                        if idx is None:
                            idx = len(w.vars)
                            var_index[target] = idx
                            w.vars.append(V.Var(name_str=w.str(target), type=0, init=0))
                        if k == "input_text":
                            w.emit(V.OP_INPUT_TEXT, a=idx)
                        else:
                            lo = op.args[1] if len(op.args) > 1 else "0"
                            hi = op.args[2] if len(op.args) > 2 else "100"
                            w.emit(V.OP_INPUT_NUMBER, a=idx,
                                   imm=expr_off(lo, f"{n}:{op.line}"),
                                   imm2=expr_off(hi, f"{n}:{op.line}"))
                        stats[k] += 1
                elif k == "rand":
                    if len(op.args) >= 3:
                        lo = int(op.args[1]) if op.args[1].lstrip("-").isdigit() else 0
                        hi = int(op.args[2]) if op.args[2].lstrip("-").isdigit() else 0
                        tgt = op.args[0].lower()
                        if "[" in tgt or tgt.startswith("{"):
                            w.emit(V.OP_RAND_DYN, imm=name_off(tgt, f"{n}:{op.line}"),
                                   imm2=(lo & 0xFFFF) | ((hi & 0xFFFF) << 16))
                        else:
                            idx = var_index.get(tgt)
                            if idx is None:
                                idx = len(w.vars)
                                var_index[tgt] = idx
                                w.vars.append(V.Var(name_str=w.str(tgt), type=0, init=0))
                            w.emit(V.OP_RAND, a=idx, imm=lo, imm2=hi)
                        stats["rand"] += 1
                    else:
                        unsupported[k] += 1
                        w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                elif k == "image":
                    if op.args:
                        img_name = op.args[0].strip()
                        align_str = op.args[1].strip().lower() if len(op.args) > 1 else "center"
                        if align_str not in ("center", "left", "right"):
                            align_str = "center"
                        img_idx = resolve_and_encode_image(img_name, align_str)
                        if img_idx is not None:
                            al_code = {"center": 0, "left": 1, "right": 2}[align_str]
                            w.emit(V.OP_IMAGE, a=img_idx, imm=w.str(img_name), imm2=al_code)
                            stats["image"] += 1
                        else:
                            errors.append(f"{n}:{op.line}: *image '{img_name}' not found")
                            w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                            unsupported[k] += 1
                    else:
                        unsupported[k] += 1
                        w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                else:
                    unsupported[k] += 1
                    w.emit(V.OP_UNSUPPORTED, a=w.str(k), imm=w.str(op.arg))
                i += 1

        emit_ops(sc.ops)
        w.emit(V.OP_END)

        lower_labels = {k.lower(): v for k, v in label_pc.items()}
        for pos, target, where in fixups:
            pc = label_pc.get(target)
            if pc is None:
                # ChoiceScript memperlakukan label tanpa peduli huruf besar/kecil;
                # penulis sering menulis *goto Guide_OS untuk *label guide_os.
                pc = lower_labels.get(target.lower())
            if pc is None:
                # Label tidak ada di scene ini: berhenti dengan pesan jelas, jangan
                # melompat ke pc 0 (itu akan memutar ulang scene sampai batas langkah).
                missing.append(f"{where}: label '{target}' tidak ada di {n}.txt")
                w.insns[pos].imm = trap(w, f"label '{target}' tidak ada", where)
            else:
                w.insns[pos].imm = pc

        w.scenes.append(V.Scene(name_str=w.str(n), entry_pc=entry_pc,
                                labels=[(w.str(k), v) for k, v in label_pc.items()]))

    listed = [names.index(x) for x in order if x in names]
    seen = set(listed)
    w.order = listed + [i for i in range(len(names))
                        if i not in seen and list(names)[i] != "startup"]
    w.start_pc = w.order[0] if w.order else 0

    data = w.build()
    open(args.out, "wb").write(data)
    print(f"pack      : {args.out}  {len(data)} byte ({len(data)/1048576:.2f} MiB)")
    print(f"instruksi : {len(w.insns)}   opsi: {len(w.opts)}   string: {len(w.strings)}"
          f"   scene: {len(w.scenes)}   variabel: {len(w.vars)}   ekspresi: {w.expr_count}")
    print("op        :", dict(stats.most_common(12)))
    print("belum     :", dict(unsupported.most_common(12)) or "tidak ada")
    with open(args.out + ".missing.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(missing) + "\n" if missing else "")
    if missing:
        print(f"rujukan mati: {len(missing)}  (semua di {args.out}.missing.txt)")
    with open(args.out + ".errors.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(errors) + "\n")
    if errors:
        print(f"error     : {len(errors)}  (semua di {args.out}.errors.txt)")
        for e in errors[:8]:
            print("   ", e)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
