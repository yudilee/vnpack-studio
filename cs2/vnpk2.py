#!/usr/bin/env python3
"""vnpk2.py - format .vnpack versi 2 (ChoiceScript) + evaluator RPN + pemeriksa.

Versi 2 tidak menyimpan gambar sama sekali: isinya instruksi, ekspresi
terkompilasi (RPN), tabel string, tabel scene, dan tabel variabel. Pembaca di
perangkat cukup satu pass linear; lompatan memakai indeks instruksi.

Tata letak berkas (little endian):

  header 64 byte
    0  'VNPK'          4s
    4  versi            u16   (=2)
    6  flags            u16
    8  insn_count       u32
   12  insn_off         u32
   16  expr_count       u32
   20  expr_off         u32
   24  str_count        u32
   28  str_off          u32   (tabel offset u32[str_count+1])
   32  str_data_len     u32
   36  str_data_off     u32
   40  scene_count      u32
   44  scene_off        u32
   48  var_count        u32
   52  var_off          u32
   56  order_count      u32   (urutan main dari *scene_list di startup)
   60  order_off        u32
   64  start_pc         u32
   68  reserved         u32

  insn   16 byte: u8 op, u8 flags, u16 a, u32 imm, u32 imm2
  opt    12 byte: u16 text_str, u16 cond_expr(0xFFFF=tanpa syarat), u8 flags, u8 pad, u32 target_pc
  var     8 byte: u16 name_str, u8 type, u8 flags, u32 init (angka atau indeks string)
  scene  12 byte: u16 name_str, u16 entry_pc, u16 label_count, u16 pad, u32 label_off
  label   8 byte: u16 name_str, u16 pad, u32 pc
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MAGIC = b"VNPK"
VERSION = 2

HEADER = struct.Struct("<4sHHIIIIIIIIIIIIIIII")   # 4s + flags + versi + 16 x u32 = 72 B
INSN = struct.Struct("<BB2xIII")   # op, flags, pad, a, imm, imm2 (16 B)
OPT = struct.Struct("<IIBB2xI")   # text u32, cond_expr u32, flags, pad, pad, target u32 (16 B)
VAR = struct.Struct("<IBBHI")     # name u32, type, flags, pad, init (12 B)
SCENE = struct.Struct("<IIHHI")    # name u32, entry u32, labels, pad, label_off (16 B)
LABEL = struct.Struct("<III")      # name u32, pad, pc (12 B)
IMG_ENTRY = struct.Struct("<IHHBBHII")  # name u32, w u16, h u16, fmt u8, align u8, pad, off u32, len u32 (20 B)

# --- opcode ------------------------------------------------------------------
OP_SAY = 1
OP_PAGE_BREAK = 2
OP_LINE_BREAK = 3
OP_CHOICE = 4
OP_GOTO = 5
OP_GOTO_SCENE = 6
OP_GOSUB = 7
OP_GOSUB_SCENE = 8
OP_RETURN = 9
OP_SET = 10
OP_IF = 11
OP_ELSE = 12          # lompatan tanpa syarat di ujung cabang if
OP_RAND = 13
OP_END = 14
OP_INPUT_TEXT = 15
OP_INPUT_NUMBER = 16
OP_STAT_CHART = 17
OP_UNSUPPORTED = 18   # direktif yang belum didukung; a = jenis, imm = indeks string
OP_TEMP_INIT = 19     # a = var, imm = expr (nilai awal *temp)
OP_FINISH = 20
OP_ABORT = 21
OP_SET_DYN = 22    # imm = ekspresi NAMA, imm2 = ekspresi NILAI
OP_RAND_DYN = 23   # imm = ekspresi NAMA, imm2 = (lo & 0xFFFF) | (hi << 16)
OP_GOTO_DYN = 24        # imm = ekspresi NAMA label (scene yang sama)
OP_GOSUB_DYN = 25       # imm = ekspresi NAMA label (scene yang sama)
OP_GOTO_SCENE_DYN = 26  # imm = ekspresi NAMA scene
OP_PUSH_ARG = 27        # imm = ekspresi NILAI; argumen *gosub_scene (dievaluasi berurutan)
OP_PARAMS = 28          # imm = string nama-nama parameter, dipisah \x1f
OP_GOSUB_SCENE_DYN = 29 # imm = ekspresi NAMA scene (dengan alamat kembali)
OP_ARRAY_DECL = 30      # imm = "nama\x1fjumlah\x1fnilai awal" (*temp_array)
OP_META = 31            # imm = "judul\x1fpenulis" (*title / *author)
OP_IMAGE = 32           # a = img_idx, imm = alt/name str, imm2 = align (0=center,1=left,2=right)

OP_NAME = {v: k[3:].lower() for k, v in list(globals().items())
           if k.startswith("OP_") and isinstance(v, int)}

# --- RPN ---------------------------------------------------------------------
R_PUSH_NUM = 1
R_PUSH_STR = 2
R_PUSH_VAR = 3
R_PUSH_BOOL = 4
R_OP = 5      # payload: u8 indeks operator
R_FUNC = 6    # payload: u8 indeks fungsi
R_DYN_GET = 7  # nama variabel ada di puncak tumpukan -> nilainya
R_END = 0

# urutan HARUS sama dengan tabel di pembaca C++
RPN_OPERATORS = ["+", "-", "*", "/", "^", "&", "#", "%+", "%-", "=", "!=",
                 "<", ">", "<=", ">=", "and", "or", "modulo"]
RPN_FUNCTIONS = ["not", "round", "length", "log"]


@dataclass
class Insn:
    op: int
    flags: int = 0
    a: int = 0
    imm: int = 0
    imm2: int = 0


@dataclass
class Opt:
    text_str: int
    cond_expr: int
    flags: int
    target_pc: int


@dataclass
class Var:
    name_str: int
    type: int      # 0 angka, 1 teks, 2 boolean
    init: int


@dataclass
class Scene:
    name_str: int
    entry_pc: int
    labels: list[tuple[int, int]]   # (name_str, pc)


@dataclass
class ImageAsset:
    name_str: int
    w: int
    h: int
    fmt: int
    align: int
    data: bytes


class Writer:
    def __init__(self):
        self.insns: list[Insn] = []
        self.opts: list[Opt] = []
        self.expr = bytearray()
        self.expr_count = 0
        self.strings: list[str] = []
        self._str_index: dict[str, int] = {}
        self.vars: list[Var] = []
        self.scenes: list[Scene] = []
        self.order: list[int] = []
        self.images: list[ImageAsset] = []
        self.meta = {"title": "", "author": ""}
        self.start_pc = 0

    # --- string interning ----------------------------------------------------
    def str(self, s: str) -> int:
        idx = self._str_index.get(s)
        if idx is None:
            idx = len(self.strings)
            self.strings.append(s)
            self._str_index[s] = idx
        return idx

    # --- ekspresi ------------------------------------------------------------
    def add_expr(self, blob: bytes) -> int:
        off = len(self.expr)
        self.expr += blob
        self.expr_count += 1
        return off

    def interp_mark(self) -> int:
        """Offset awal tabel interpolasi (entri u32 berisi offset ekspresi)."""
        return len(self.expr)

    def interp_table(self, count: int) -> int:
        """Pesan tempat untuk tabel offset ekspresi (ditulis setelah programnya).

        Kalau tabel dan program ditulis bergantian, isi tabel akan menunjuk ke
        byte program — teks ${...} jadi salah tanpa ada yang gagal.
        """
        base = len(self.expr)
        self.expr += b"\x00" * (4 * count)
        return base

    def set_interp(self, base: int, index: int, expr_off: int) -> None:
        struct.pack_into("<I", self.expr, base + 4 * index, expr_off)

    # --- instruksi -----------------------------------------------------------
    def emit(self, op: int, a: int = 0, imm: int = 0, imm2: int = 0, flags: int = 0) -> int:
        self.insns.append(Insn(op=op, a=a, imm=imm, imm2=imm2, flags=flags))
        return len(self.insns) - 1

    # --- tulis berkas --------------------------------------------------------
    def build(self) -> bytes:
        out = bytearray()
        header_off = len(out)
        out += b"\x00" * HEADER.size

        insn_off = len(out)
        for i in self.insns:
            out += INSN.pack(i.op, i.flags, i.a, i.imm, i.imm2)
        opt_off = len(out)
        for o in self.opts:
            out += OPT.pack(o.text_str, o.cond_expr, o.flags, 0, o.target_pc)

        expr_off = len(out)
        out += bytes(self.expr)

        str_off = len(out)
        offsets = [0]
        data = bytearray()
        for s in self.strings:
            b = s.encode("utf-8")
            data += b
            offsets.append(len(data))
        for off in offsets:
            out += struct.pack("<I", off)
        str_data_off = len(out)
        out += bytes(data)

        var_off = len(out)
        for v in self.vars:
            out += VAR.pack(v.name_str, v.type, 0, 0, v.init)

        order_off = len(out)
        for idx in self.order:
            out += struct.pack("<I", idx)

        scene_off = len(out)
        scene_fixup: list[tuple[int, Scene]] = []
        for sc in self.scenes:
            label_off = 0  # diisi setelah label blob ditulis
            scene_fixup.append((len(out), sc))
            out += SCENE.pack(sc.name_str, sc.entry_pc, len(sc.labels), 0, label_off)
        for pos, sc in scene_fixup:
            label_off = len(out)
            for name_str, pc in sc.labels:
                out += LABEL.pack(name_str, 0, pc)
            SCENE.pack_into(out, pos, sc.name_str, sc.entry_pc, len(sc.labels), 0, label_off)

        img_hdr_off = 0
        if self.images:
            img_hdr_off = len(out)
            out += struct.pack("<I", len(self.images))
            table_pos = len(out)
            out += b"\x00" * (len(self.images) * IMG_ENTRY.size)
            for idx, im in enumerate(self.images):
                data_off = len(out)
                out += im.data
                IMG_ENTRY.pack_into(out, table_pos + idx * IMG_ENTRY.size,
                                    im.name_str, im.w, im.h, im.fmt, im.align, 0,
                                    data_off, len(im.data))

        header = HEADER.pack(
            MAGIC, VERSION, 0,
            len(self.insns), insn_off,
            self.expr_count, expr_off,
            len(self.strings), str_off,
            len(data), str_data_off,
            len(self.scenes), scene_off,
            len(self.vars), var_off,
            len(self.order), order_off,
            self.start_pc, img_hdr_off,
        )
        out[header_off:header_off + HEADER.size] = header
        return bytes(out)


# --- pembaca + eval RPN (dipakai untuk pemeriksaan, bukan di perangkat) ------
class Reader:
    def __init__(self, data: bytes):
        (self.magic, self.version, self.flags,
         self.insn_count, self.insn_off,
         self.expr_count, self.expr_off,
         self.str_count, self.str_off,
         self.str_data_len, self.str_data_off,
         self.scene_count, self.scene_off,
         self.var_count, self.var_off,
         self.order_count, self.order_off,
         self.start_pc, _res) = HEADER.unpack_from(data, 0)
        self.order = [struct.unpack_from("<I", data, self.order_off + 4 * i)[0]
                      for i in range(self.order_count)]
        self.data = data
        self.insns = [INSN.unpack_from(data, self.insn_off + i * INSN.size)
                      for i in range(self.insn_count)]
        self.str_offsets = [struct.unpack_from("<I", data, self.str_off + i * 4)[0]
                            for i in range(self.str_count + 1)]
        self.vars = [VAR.unpack_from(data, self.var_off + i * VAR.size)
                     for i in range(self.var_count)]
        self.scenes = [SCENE.unpack_from(data, self.scene_off + i * SCENE.size)
                       for i in range(self.scene_count)]
        self.opts: dict[int, list[Opt]] = {}

    def string(self, idx: int) -> str:
        if idx < 0 or idx >= self.str_count:
            raise IndexError(f"string {idx} di luar jangkauan")
        a = self.str_data_off + self.str_offsets[idx]
        b = self.str_data_off + self.str_offsets[idx + 1]
        return self.data[a:b].decode("utf-8")

    def options(self, off: int, count: int) -> list[Opt]:
        base = self.insn_off + self.insn_count * INSN.size
        out = []
        for i in range(count):
            text_str, cond_expr, flags, _p, target_pc = OPT.unpack_from(
                self.data, base + (off + i) * OPT.size)
            out.append(Opt(text_str=text_str, cond_expr=cond_expr, flags=flags, target_pc=target_pc))
        return out

    def var_index(self) -> dict[str, int]:
        """nama variabel -> indeks, dibangun sekali (dipakai akses dinamis)."""
        if getattr(self, "_var_index", None) is None:
            self._var_index = {self.string(v[0]): i for i, v in enumerate(self.vars)}
        return self._var_index

    def eval_expr(self, off: int, variables: dict[int, object]) -> object:
        """Evaluasi program RPN pada offset tertentu (untuk uji, bukan untuk device)."""
        from csexpr import Evaluator, ExprError  # impor lokal agar modul ini ringan

        ev = Evaluator({})
        op_by_index = RPN_OPERATORS

        def read_i32(b, i):
            return struct.unpack_from("<i", b, i)[0]

        stack: list[object] = []
        blob = self.data
        i = self.expr_off + off
        while True:
            op = blob[i]
            i += 1
            if op == R_PUSH_NUM:
                stack.append(read_i32(blob, i)); i += 4
            elif op == R_PUSH_STR:
                idx = struct.unpack_from("<I", blob, i)[0]; i += 4
                stack.append(self.string(idx))
            elif op == R_PUSH_VAR:
                idx = struct.unpack_from("<I", blob, i)[0]; i += 4
                if idx not in variables:
                    # Sama seperti mesin asli: variabel yang tidak ada adalah error,
                    # bukan nilai kosong. Ini yang membuat salah tulis nama variabel
                    # langsung kelihatan, tidak diam-diam bernilai 0/undefined.
                    name = self.string(self.vars[idx][0]) if idx < len(self.vars) else f"#{idx}"
                    raise ExprError(f"Non-existent variable '{name}'")
                stack.append(variables[idx])
            elif op == R_PUSH_BOOL:
                stack.append(bool(blob[i])); i += 1
            elif op == R_OP:
                code = blob[i]; i += 1
                b = stack.pop(); a = stack.pop()
                stack.append(ev.apply(op_by_index[code], a, b))
            elif op == R_FUNC:
                code = blob[i]; i += 1
                v = stack.pop()
                stack.append(ev.call(RPN_FUNCTIONS[code], v))
            elif op == R_DYN_GET:
                name = ev.js_str(stack.pop()) if hasattr(ev, "js_str") else str(stack.pop())
                idx = self.var_index().get(str(name).lower())
                if idx is None or idx not in variables:
                    raise ExprError(f"Non-existent variable '{name}'")
                stack.append(variables[idx])
            elif op == 0:
                break
            else:
                raise ExprError(f"opcode RPN tidak dikenal {op}")
        if len(stack) != 1:
            raise ExprError(f"tumpukan RPN tidak seimbang ({len(stack)})")
        return stack[0]
