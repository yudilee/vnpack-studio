#!/usr/bin/env python3
"""ks2vnpack.py - compile Katawa Shoujo (.rpyc + .rpa) into .vnpack v1."""
from __future__ import annotations

import argparse
import io
import json
import multiprocessing
import os
import pickle
import re
import struct
import zlib
from collections import OrderedDict
from PIL import Image

import rpa
import vncc

SCREEN_W = vncc.SCREEN_W
SCREEN_H = vncc.SCREEN_H
BAND_Y = vncc.BAND_Y
BAND_H = vncc.BAND_H

ACT1_SCRIPTS = [
    "script-a1-monday.rpyc",
    "script-a1-tuesday.rpyc",
    "script-a1-wednesday.rpyc",
    "script-a1-thursday.rpyc",
    "script-a1-friday.rpyc",
    "script-a1-saturday.rpyc",
    "script-a1-sunday.rpyc",
]

ALL_SCRIPTS = ACT1_SCRIPTS + [
    "script-a2-emi.rpyc", "script-a2-hanako.rpyc", "script-a2-lilly.rpyc",
    "script-a2-rin.rpyc", "script-a2-shizune.rpyc",
    "script-a3-emi.rpyc", "script-a3-hanako.rpyc", "script-a3-lilly.rpyc",
    "script-a3-rin.rpyc", "script-a3-shizune.rpyc",
    "script-a4-emi.rpyc", "script-a4-hanako.rpyc", "script-a4-lilly.rpyc",
    "script-a4-rin.rpyc", "script-a4-shizune.rpyc",
]

ACT_TITLES = {
    "tc_act1": "Act 1: Life Expectancy",
    "tc_act2_emi": "Act 2 — Emi: Run with Patience",
    "tc_act3_emi": "Act 3 — Emi: Hitting Bottom",
    "tc_act4_emi": "Act 4 — Emi: Moving Forward",
    "tc_act2_hanako": "Act 2 — Hanako: Hide and Seek",
    "tc_act3_hanako": "Act 3 — Hanako: Distance",
    "tc_act4_hanako": "Act 4 — Hanako: The World Outside",
    "tc_act2_lilly": "Act 2 — Lilly: Gentle Shadows",
    "tc_act3_lilly": "Act 3 — Lilly: Autumnal Clarity",
    "tc_act4_lilly": "Act 4 — Lilly: Tomorrow's Horizon",
    "tc_act2_rin": "Act 2 — Rin: Still Life",
    "tc_act3_rin": "Act 3 — Rin: Distance and Brushstrokes",
    "tc_act4_rin": "Act 4 — Rin: In Free Fall",
    "tc_act2_shizune": "Act 2 — Shizune: Silent Signals",
    "tc_act3_shizune": "Act 3 — Shizune: Unspoken",
    "tc_act4_shizune": "Act 4 — Shizune: Forward",
}

PATH_END_TITLES = {
    "emi": "Ending Reached — Emi (Good Ending)",
    "lilly": "Ending Reached — Lilly (Good Ending)",
    "shizune": "Ending Reached — Shizune (Good / Normal Ending)",
    "rin": "Ending Reached — Rin",
    "rintrue": "Ending Reached — Rin (True Ending)",
    "hanako": "Ending Reached — Hanako (Good Ending)",
    "hanakorage": "Ending Reached — Hanako (Bad / Neutral Ending)",
    "hanakosad": "Ending Reached — Hanako (Bad Ending)",
    "": "Ending Reached — Bad Ending",
}

ACT1_EXIT_LABELS = {
    "tc_act2_emi": "End of Act 1 — Route Reached: Emi (Run with Patience)",
    "tc_act2_lilly": "End of Act 1 — Route Reached: Lilly (Gentle Shadows)",
    "tc_act2_rin": "End of Act 1 — Route Reached: Rin (Still Life)",
    "tc_act2_shizune": "End of Act 1 — Route Reached: Shizune (Silent Signals)",
    "H2": "End of Act 1 — Bad Ending (Manly Picnic / Rooftop)",
    "restart": "End of Act 1 — Complete",
}

VFX_SKIP_TAGS = {
    "snow", "sakura", "heartattack", "hospitalmask", "wallodrugs",
    "passoutop1", "n_vignette", "fireshine", "fireworks", "fw_screen",
    "rain", "steam", "steam2", "fog", "completionbonus",
    "rp_hisao", "rp_rin", "noiseoverlay", "hanako_fw", "dandelions_blurbg",
    "dandelions_blurfg", "dandelionsbg", "dandelionsfg", "alivetext",
}

KS_STATIC_ALIASES = {
    "emi annoyedbounce": {"path": "sprites/emi/emi_basic_annoyed.png"},
    "emi gymbounce": {"path": "sprites/emi/emi_basic_happy_gym.png"},
    "emi gymbounce_once": {"path": "sprites/emi/emi_basic_closedhappy_gym.png"},
    "emi gymconcentratebounce": {"path": "sprites/emi/emi_basic_concentrate_gym.png"},
    "emi happybounce": {"path": "sprites/emi/emi_basic_happy.png"},
    "evh rin_h_left": {"path": "event/rin_h/rin_h_left.png"},
    "evh rin_h_left_close": {"path": "event/rin_h/rin_h_left_close.png"},
    "evh rin_h_normal": {"path": "event/rin_h/rin_h_normal.png"},
    "evh rin_h_normal_close": {"path": "event/rin_h/rin_h_normal_close.png"},
    "evh rin_h_right": {"path": "event/rin_h/rin_h_right.png"},
    "evh rin_h_right_close": {"path": "event/rin_h/rin_h_right_close.png"},
    "evh rin_h_strain": {"path": "event/rin_h/rin_h_strain.png"},
    "evh rin_h_strain_close": {"path": "event/rin_h/rin_h_strain_close.png"},
    "evh rin_h2_pan_away": {"path": "event/rin_h2/rin_h2_u_away.jpg"},
    "evh rin_h2_pan_closed": {"path": "event/rin_h2/rin_h2_u_closed.jpg"},
    "evh rin_h2_pan_surprise": {"path": "event/rin_h2/rin_h2_u_surprise.jpg"},
    "unlock_evh rin_h2_pan_away": {"path": "event/rin_h2/rin_h2_u_away.jpg"},
    "unlock_evh rin_h2_pan_closed": {"path": "event/rin_h2/rin_h2_u_closed.jpg"},
    "unlock_evh rin_h2_pan_surprise": {"path": "event/rin_h2/rin_h2_u_surprise.jpg"},
}

KS_CHAPTER_ORDER = [
    ("tc_act1", "Act 1: Life Expectancy"),
    ("tc_act2_emi", "Emi — Act 2"),
    ("tc_act3_emi", "Emi — Act 3"),
    ("tc_act4_emi", "Emi — Act 4"),
    ("tc_act2_hanako", "Hanako — Act 2"),
    ("tc_act3_hanako", "Hanako — Act 3"),
    ("tc_act4_hanako", "Hanako — Act 4"),
    ("tc_act2_lilly", "Lilly — Act 2"),
    ("tc_act3_lilly", "Lilly — Act 3"),
    ("tc_act4_lilly", "Lilly — Act 4"),
    ("tc_act2_rin", "Rin — Act 2"),
    ("tc_act3_rin", "Rin — Act 3"),
    ("tc_act4_rin", "Rin — Act 4"),
    ("tc_act2_shizune", "Shizune — Act 2"),
    ("tc_act3_shizune", "Shizune — Act 3"),
    ("tc_act4_shizune", "Shizune — Act 4"),
]

TAG_RE = re.compile(r"\{[^{}]*\}")


# ---------------------------------------------------------------------------
# Safe Ren'Py .rpyc AST loader (no arbitrary Python execution)
# ---------------------------------------------------------------------------

class AstNode:
    def __init__(self, mod: str, name: str):
        self._cls = f"{mod}.{name}"

    def __setstate__(self, st):
        if isinstance(st, dict):
            self.__dict__.update(st)
        elif isinstance(st, tuple) and len(st) == 2 and isinstance(st[1], dict):
            self.__dict__.update(st[1])
        else:
            self._state = st


class PyExprStr(str):
    def __new__(cls, s="", *a):
        return str.__new__(cls, s)


class _SafeRenpyUnpickler(pickle.Unpickler):
    def find_class(self, mod, name):
        if mod in ("builtins", "__builtin__") and name in ("set", "frozenset", "slice", "object"):
            if isinstance(__builtins__, dict):
                return __builtins__[name]
            return getattr(__builtins__, name)
        if mod == "collections" and name == "OrderedDict":
            from collections import OrderedDict
            return OrderedDict
        if mod == "codecs" and name == "encode":
            import codecs
            return codecs.encode
        if name == "PyExpr":
            return PyExprStr
        cls = type(name, (AstNode,), {})

        def _new(c, *a, **kw):
            inst = AstNode.__new__(c)
            inst._cls = f"{mod}.{name}"
            if a:
                inst._args = a
            return inst

        cls.__new__ = _new
        return cls


def load_rpyc(path: str) -> list:
    raw = open(path, "rb").read()
    if raw.startswith(b"RENPY RPC2"):
        slot, start, length = struct.unpack_from("<III", raw, 10)
        blob = zlib.decompress(raw[start:start + length])
    else:
        blob = zlib.decompress(raw)
    _hdr, stmts = _SafeRenpyUnpickler(io.BytesIO(blob), encoding="latin1").load()
    return stmts


def pysrc(pycode) -> str:
    st = getattr(pycode, "_state", None)
    if isinstance(st, tuple) and len(st) >= 2 and isinstance(st[1], str):
        return st[1]
    return str(getattr(pycode, "source", "") or "")


def parse_speakers(ui_strings_path: str) -> dict[str, str]:
    stmts = load_rpyc(ui_strings_path)
    out = {
        "n": "", "centered": "", "nvle": "", "nvl": "",
        "hi": "Hisao", "ha": "Hanako", "emi": "Emi", "rin": "Rin",
        "li": "Lilly", "shi": "Shizune", "mi": "Misha", "ke": "Kenji",
        "mu": "Mutou", "nk": "Nurse", "no": "Nomiya", "yu": "Yuuko",
        "sa": "Sae", "aki": "Akira", "hh": "Hideaki", "hx": "Jigoro",
        "emm": "Meiko", "sk": "Shopkeep", "mk": "Miki", "mystery": "???",
    }
    name_re = re.compile(r'displayDict\["en"\]\.name_(\w+)\s*=\s*u?"([^"]*)"')
    for s in stmts:
        for b in getattr(s, "block", []) or []:
            if getattr(b, "_cls", "") == "renpy.ast.Python":
                for line in pysrc(b.code).splitlines():
                    m = name_re.search(line)
                    if m:
                        out[m.group(1)] = m.group(2)
    return out


# ---------------------------------------------------------------------------
# Text formatting cleanup
# ---------------------------------------------------------------------------

def clean_text(raw: str) -> str:
    if not raw:
        return ""
    s = raw.replace("\\n", "\n").replace('\\"', '"').replace("\\'", "'")
    # Preserve curly-brace tags like {i}, {w}, {p}, {nw}, {fast}, {color=...} -> strip cleanly
    s = TAG_RE.sub("", s)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


# ---------------------------------------------------------------------------
# Image resolution & compositing from r18.rpa + data.rpa + ui_settings.rpyc
# ---------------------------------------------------------------------------

class KsAssets:
    def __init__(self, rpa_paths: list[str], ui_settings_path: str):
        self.archives: list[rpa.RpaArchive] = []
        self.files: dict[str, tuple[rpa.RpaArchive, str]] = {}
        # Priority: earlier --rpa args (e.g. r18.rpa) override later ones (data.rpa).
        for p in rpa_paths:
            ar = rpa.RpaArchive(p)
            self.archives.append(ar)
            for name in ar.names():
                key = name.replace("\\", "/").lstrip("/").lower()
                if key not in self.files:
                    self.files[key] = (ar, name)

        self.explicit: dict[str, dict] = {}
        self._load_ui_settings(ui_settings_path)
        self.cache: OrderedDict[str, Image.Image | None] = OrderedDict()
        self.max_cache = 64
        self.missing: set[str] = set()

    def _cache_put(self, key: str, val: Image.Image | None) -> Image.Image | None:
        self.cache[key] = val
        self.cache.move_to_end(key)
        while len(self.cache) > self.max_cache:
            self.cache.popitem(last=False)
        return val

    def _load_ui_settings(self, ui_settings_path: str) -> None:
        self.explicit.update(KS_STATIC_ALIASES)
        if not os.path.isfile(ui_settings_path):
            return
        stmts = load_rpyc(ui_settings_path)
        path_re = re.compile(r'["\']((?:bgs|event|sprites|vfx)/[^"\']+\.(?:png|jpg|jpeg))["\']', re.I)
        key_ref_re = re.compile(r'["\']((?:ev|evh|bg)\s+[A-Za-z0-9_]+)["\']')
        solid_re = re.compile(r'Solid\(\s*["\']#?([0-9a-fA-F]{6})["\']')
        crop_re = re.compile(r'im\.Crop\(\s*["\']([^"\']+)["\']\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)')

        def collect_atl_exprs(atl_obj, out: list[str]) -> None:
            if atl_obj is None:
                return
            for expr, _ in getattr(atl_obj, "expressions", []) or []:
                if isinstance(expr, str):
                    out.append(expr)
            for st in getattr(atl_obj, "statements", []) or []:
                collect_atl_exprs(st, out)
            for blk in getattr(atl_obj, "blocks", []) or []:
                collect_atl_exprs(blk, out)
            if hasattr(atl_obj, "block"):
                collect_atl_exprs(atl_obj.block, out)

        def walk(blk):
            for s in blk:
                if getattr(s, "_cls", "") == "renpy.ast.Image":
                    key = " ".join(s.imgname).lower()
                    src_parts = []
                    code_src = pysrc(getattr(s, "code", None))
                    if code_src:
                        src_parts.append(code_src)
                    collect_atl_exprs(getattr(s, "atl", None), src_parts)
                    src = "\n".join(src_parts)
                    info: dict = {}
                    mc = crop_re.search(src)
                    if mc:
                        info["path"] = mc.group(1).lower()
                        info["crop"] = (int(mc.group(2)), int(mc.group(3)), int(mc.group(4)), int(mc.group(5)))
                    else:
                        mp = path_re.search(src)
                        if mp:
                            info["path"] = mp.group(1).lower()
                        else:
                            mk = key_ref_re.search(src)
                            if mk and mk.group(1).lower() != key:
                                info["alias"] = mk.group(1).lower()
                    ms = solid_re.search(src)
                    if ms:
                        info["solid"] = ms.group(1)
                    if "night(" in src or "_ni" in key or "sp_night(" in src:
                        info["tint"] = "night"
                    elif "sunset(" in src or "_ss" in key or "sp_sunset(" in src:
                        info["tint"] = "sunset"
                    if info and key not in self.explicit:
                        self.explicit[key] = info
                for sub in getattr(s, "block", []) or []:
                    if isinstance(sub, list):
                        walk(sub)
                if hasattr(s, "block") and isinstance(s.block, list):
                    walk(s.block)

        walk(stmts)

    def bake_title_canvas(self) -> Image.Image:
        bg = self._open_path("ui/main/bg-main.png")
        if bg is not None:
            canvas = self._fit_cover_top_bias(bg, SCREEN_W, SCREEN_H)
        else:
            canvas = Image.new("RGBA", (SCREEN_W, SCREEN_H), (244, 240, 232, 255))
        logo = self._open_path("ui/bt-logolarge.png")
        if logo is not None:
            lw = 320
            lh = max(1, round(logo.height * (lw / max(1, logo.width))))
            logo_s = logo.resize((lw, lh), Image.LANCZOS)
            canvas.alpha_composite(logo_s, (36, max(24, (SCREEN_H - lh) // 2 - 20)))
        return canvas

    def _open_path(self, rel_lower: str) -> Image.Image | None:
        hit = self.files.get(rel_lower.lower())
        if not hit:
            return None
        ar, orig = hit
        with Image.open(io.BytesIO(ar.read(orig))) as im:
            return im.convert("RGBA")

    def _find_by_stem(self, dirs: tuple[str, ...], stem: str, strip_suffixes: bool = True) -> tuple[str | None, str | None]:
        candidates = [stem]
        tint = None
        if stem.endswith("_ni"):
            tint = "night"
        elif stem.endswith("_ss"):
            tint = "sunset"

        if strip_suffixes:
            cur = stem
            for _ in range(4):
                changed = False
                for suf in ("_start", "_move", "_end", "_close", "_ss", "_ni", "_rn",
                            "_bw", "_fb", "_blur", "_alpha", "_residual", "_zoomin",
                            "_zoomout", "_med", "_facepullout", "_largepullout",
                            "_pullout", "_pan", "_small", "_awind", "_tears"):
                    if cur.endswith(suf):
                        cur = cur[:-len(suf)]
                        candidates.append(cur)
                        changed = True
                if not changed:
                    break

        for cand in candidates:
            for d in dirs:
                for ext in (".jpg", ".png", ".jpeg"):
                    rel = f"{d}{cand}{ext}".lower()
                    if rel in self.files:
                        return rel, tint
        return None, tint

    @staticmethod
    def _apply_tint(im: Image.Image, tint: str | None) -> Image.Image:
        if not tint:
            return im
        r, g, b, a = im.split()
        if tint == "night":
            r = r.point(lambda x: int(x * 0.62))
            g = g.point(lambda x: int(x * 0.68))
            b = b.point(lambda x: int(x * 0.85))
        elif tint == "sunset":
            r = r.point(lambda x: min(255, int(x * 1.05)))
            g = g.point(lambda x: int(x * 0.84))
            b = b.point(lambda x: int(x * 0.72))
        return Image.merge("RGBA", (r, g, b, a))

    @staticmethod
    def _fit_cover_top_bias(im: Image.Image, w: int, h: int) -> Image.Image:
        scale = max(w / im.width, h / im.height)
        nw = max(w, round(im.width * scale))
        nh = max(h, round(im.height * scale))
        im = im.resize((nw, nh), Image.LANCZOS)
        x0 = (nw - w) // 2
        y0 = int((nh - h) * 0.30)
        return im.crop((x0, y0, x0 + w, y0 + h))

    def load(self, spec_key: str, role: str, _depth: int = 0) -> Image.Image | None:
        ckey = f"{role}:{spec_key}"
        if ckey in self.cache:
            self.cache.move_to_end(ckey)
            return self.cache[ckey]

        if spec_key == "__ks_title__":
            return self._cache_put(ckey, self.bake_title_canvas())

        parts = spec_key.split()
        if not parts:
            return self._cache_put(ckey, None)

        tag = parts[0].lower()
        last_tok = parts[-1].lower()
        if last_tok in ("invis", "invis_close") or tag in VFX_SKIP_TAGS or spec_key.lower().startswith('solid("') or spec_key.lower() == "shizu epictransition":
            return self._cache_put(ckey, None)

        if spec_key in ("black", "black solid"):
            return self._cache_put(ckey, Image.new("RGBA", (SCREEN_W, SCREEN_H), (0, 0, 0, 255)))
        if spec_key == "white":
            return self._cache_put(ckey, Image.new("RGBA", (SCREEN_W, SCREEN_H), (255, 255, 255, 255)))
        if spec_key == "darkgrey":
            return self._cache_put(ckey, Image.new("RGBA", (SCREEN_W, SCREEN_H), (13, 13, 13, 255)))

        if "im.composite(" in spec_key.lower():
            mp = re.search(r'["\']((?:bgs|event|sprites|vfx)/[^"\']+\.(?:png|jpg|jpeg))["\']', spec_key, re.I)
            if mp:
                raw_im = self._open_path(mp.group(1).lower())
                if raw_im is not None:
                    tint = "night" if "night(" in spec_key.lower() else ("sunset" if "sunset(" in spec_key.lower() else None)
                    raw_im = self._apply_tint(raw_im, tint)
                    return self._cache_put(ckey, self._scale_for_role(raw_im, role, is_close="_close" in spec_key.lower()))

        # 1. Explicit entry from ui_settings.rpyc / static aliases
        exp = self.explicit.get(spec_key.lower())
        if exp:
            if "alias" in exp and _depth < 4:
                im = self.load(exp["alias"], role, _depth + 1)
                return self._cache_put(ckey, im)
            if "solid" in exp:
                hx = exp["solid"]
                im = Image.new("RGBA", (SCREEN_W, SCREEN_H), (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16), 255))
                return self._cache_put(ckey, im)
            if "path" in exp:
                raw_im = self._open_path(exp["path"])
                if raw_im is not None:
                    if "crop" in exp:
                        x, y, cw, ch = exp["crop"]
                        raw_im = raw_im.crop((x, y, min(raw_im.width, x + cw), min(raw_im.height, y + ch)))
                    raw_im = self._apply_tint(raw_im, exp.get("tint"))
                    im = self._scale_for_role(raw_im, role, is_close="_close" in spec_key)
                    return self._cache_put(ckey, im)

        # 2. Convention lookup in r18.rpa -> data.rpa
        im_raw: Image.Image | None = None
        tint: str | None = None
        is_close = False

        if tag == "bg" and len(parts) >= 2:
            rel, tint = self._find_by_stem(("bgs/",), parts[1])
            if rel:
                im_raw = self._open_path(rel)
        elif tag in ("ev", "evh", "unlock_ev", "unlock_evh", "evhunlock") and len(parts) >= 2:
            ev_dirs = tuple([""] + sorted(set(
                k.rsplit("/", 1)[0] + "/" for k in self.files if k.startswith("event/")
            )))
            rel, tint = self._find_by_stem(ev_dirs, parts[1])
            if rel:
                im_raw = self._open_path(rel)
        elif len(parts) >= 2:
            expr = "_".join(parts[1:])
            is_close = expr.endswith("_close") or "_close_" in expr
            dir_candidates = [tag]
            if tag == "muto":
                dir_candidates.append("muto")
            elif tag == "shizu":
                dir_candidates.append("shizu")
            elif tag == "hana":
                dir_candidates.append("hanako")
            elif tag == "yu":
                dir_candidates.append("yuuko")
            elif tag == "no":
                dir_candidates.append("nomiya")

            # Strip trailing _ss/_ni/_rn from expression for disk match
            expr_clean = re.sub(r"(_ss|_ni|_rn|_fb|_bw)+$", "", expr)
            if expr.endswith("_ni"):
                tint = "night"
            elif expr.endswith("_ss"):
                tint = "sunset"

            spr_dirs = []
            for d in dir_candidates:
                if is_close:
                    spr_dirs.append(f"sprites/{d}/close/")
                spr_dirs.append(f"sprites/{d}/")
                spr_dirs.append(f"sprites/{d}/close/")
            for base_expr in (expr, expr_clean, expr_clean.replace("_close", "")):
                for d in spr_dirs:
                    # KS filenames look like sprites/misha/misha_hips_grin.png or sprites/misha/close/misha_hips_grin_close.png
                    for name_cand in (f"{d}{tag}_{base_expr}.png", f"{d}{tag}_{base_expr}_close.png", f"{d}{base_expr}.png"):
                        if name_cand.lower() in self.files:
                            im_raw = self._open_path(name_cand.lower())
                            break
                    if im_raw is not None:
                        break
                if im_raw is not None:
                    break
        elif tag in ("crowd", "crowd_ss", "crowd_ni"):
            tint = "night" if tag.endswith("_ni") else ("sunset" if tag.endswith("_ss") else None)
            im_raw = self._open_path("vfx/crowd1.png")

        if im_raw is None:
            if tag not in VFX_SKIP_TAGS and role == "scene":
                self.missing.add(spec_key)
                return self._cache_put(ckey, Image.new("RGBA", (SCREEN_W, SCREEN_H), (22, 22, 26, 255)))
            if tag not in VFX_SKIP_TAGS:
                self.missing.add(spec_key)
            return self._cache_put(ckey, None)

        im_raw = self._apply_tint(im_raw, tint)
        im = self._scale_for_role(im_raw, role, is_close=is_close)
        return self._cache_put(ckey, im)

    def _scale_for_role(self, im: Image.Image, role: str, is_close: bool = False) -> Image.Image:
        if role == "scene":
            return self._fit_cover_top_bias(im, SCREEN_W, SCREEN_H)
        target_h = SCREEN_H if is_close else 440
        scale = target_h / max(1, im.height)
        nw = max(1, round(im.width * scale))
        nh = max(1, round(im.height * scale))
        return im.resize((nw, nh), Image.LANCZOS)


# ---------------------------------------------------------------------------
# Transform position parsing & frame composition
# ---------------------------------------------------------------------------

def parse_xalign(at_list) -> float | None:
    """Return horizontal screen fraction (0.0..1.0), or None if offscreen."""
    x = 0.5
    for item in at_list or []:
        s = str(item).strip()
        if s in ("offscreenleft", "offscreenright"):
            return None
        if s in ("left", "bgleft", "twoleft"):
            x = 0.27
        elif s in ("right", "bgright", "tworight"):
            x = 0.73
        elif s == "center":
            x = 0.5
        elif s.startswith("Slide("):
            # Slide(start_x, start_y, dst_x, dst_y, ...)
            nums = re.findall(r"-?\d+(?:\.\d+)?", s)
            if len(nums) >= 3:
                dst = float(nums[2])
                if dst < -0.05 or dst > 1.05:
                    return None
                x = max(0.15, min(0.85, dst))
        elif "xpos=" in s:
            m = re.search(r"xpos=([0-9.]+)", s)
            if m:
                x = max(0.15, min(0.85, float(m.group(1))))
    return x


# ---------------------------------------------------------------------------
# Compiler to .vnpack v1 bytecode
# ---------------------------------------------------------------------------

class KsCompiler:
    def __init__(self, assets: KsAssets, speakers: dict[str, str]):
        self.assets = assets
        self.speakers = speakers
        self.strings = [""]
        self.string_ids = {"": 0}
        self.vars: list[str] = ["_return"]
        self.var_ids: dict[str, int] = {"_return": 0}
        self.code: list[tuple[int, int, int]] = []
        self.choices: list[dict] = []
        self.labels: dict[str, int] = {}
        self.jump_patches: list[tuple[int, str]] = []
        self.frames: list[dict] = []
        self.frame_ids: dict[tuple, int] = {}
        self.state = {"scene": None, "sprites": {}}  # sprites: tag -> (full_spec, x_frac)
        self.current_frame = None
        self.last_speaker = ""
        self.warnings: list[str] = []

    def s(self, text: str) -> int:
        if text not in self.string_ids:
            self.string_ids[text] = len(self.strings)
            self.strings.append(text)
        return self.string_ids[text]

    def var(self, name: str) -> int:
        if name not in self.var_ids:
            self.var_ids[name] = len(self.vars)
            self.vars.append(name)
        return self.var_ids[name]

    def emit(self, op: int, a: int = 0, b: int = 0) -> int:
        pc = len(self.code)
        self.code.append((op, a, b))
        return pc

    def mark_label(self, name: str) -> None:
        if name not in self.labels:
            self.labels[name] = len(self.code)

    def _emit_jump_ref(self, op: int, var_id: int, val_lo16: int, target_label: str) -> int:
        pc = self.emit(op, var_id, val_lo16 & 0xFFFF)
        self.jump_patches.append((pc, target_label))
        return pc

    def ensure_frame(self) -> None:
        scene = self.state["scene"]
        if scene is None:
            return
        sprites = tuple(sorted(self.state["sprites"].items()))
        key = (scene, sprites)
        if key not in self.frame_ids:
            fid = len(self.frames)
            self.frame_ids[key] = fid
            self.frames.append({"scene": scene, "sprites": sprites})
        fid = self.frame_ids[key]
        if fid != self.current_frame:
            self.current_frame = fid
            self.emit(vncc.OP_FRAME, 0, fid)

    def resolve_speaker(self, who_raw) -> str:
        if who_raw is None:
            return ""
        w = str(who_raw).strip()
        if w == "extend":
            return self.last_speaker
        if (w.startswith('"') and w.endswith('"')) or (w.startswith("'") and w.endswith("'")):
            return w[1:-1]
        if w in self.speakers:
            return self.speakers[w]
        return w

    # -- condition / expression compilation for imachine --------------------

    @staticmethod
    def _strip_outer_parens(expr: str) -> str:
        s = expr.strip()
        while s.startswith("(") and s.endswith(")"):
            depth = 0
            in_str = None
            wraps_all = True
            for idx, ch in enumerate(s):
                if in_str:
                    if ch == in_str and s[idx - 1] != "\\":
                        in_str = None
                elif ch in ('"', "'"):
                    in_str = ch
                elif ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                    if depth == 0 and idx < len(s) - 1:
                        wraps_all = False
                        break
            if not wraps_all or depth != 0:
                break
            s = s[1:-1].strip()
        return s

    def compile_cond_true_jumps(self, cond_str: str, true_label: str, false_label: str) -> None:
        """Emit bytecode jumping to true_label if cond_str holds, else false_label."""
        c = self._strip_outer_parens(cond_str)
        if c == "True":
            self._emit_jump_ref(vncc.OP_JUMP, 0, 0, true_label)
            return
        if " and " in c:
            parts = [self._strip_outer_parens(p) for p in c.split(" and ")]
            nxt_lbls = [f"__and_{len(self.code)}_{idx}" for idx in range(len(parts) - 1)]
            for idx, part in enumerate(parts):
                t_lbl = nxt_lbls[idx] if idx < len(parts) - 1 else true_label
                self._emit_single_cond(part, t_lbl, false_label)
                if idx < len(parts) - 1:
                    self.mark_label(nxt_lbls[idx])
            return
        if " or " in c:
            parts = [self._strip_outer_parens(p) for p in c.split(" or ")]
            nxt_lbls = [f"__or_{len(self.code)}_{idx}" for idx in range(len(parts) - 1)]
            for idx, part in enumerate(parts):
                f_lbl = nxt_lbls[idx] if idx < len(parts) - 1 else false_label
                self._emit_single_cond(part, true_label, f_lbl)
                if idx < len(parts) - 1:
                    self.mark_label(nxt_lbls[idx])
            return
        self._emit_single_cond(c, true_label, false_label)

    def _emit_single_cond(self, expr: str, true_label: str, false_label: str) -> None:
        s = expr.strip()
        m_seen = re.match(r'^(not\s+)?seen_scene\s*\(\s*["\']([^"\']+)["\']\s*\)$', s)
        if m_seen:
            neg = bool(m_seen.group(1))
            vid = self.var(f"seen_{m_seen.group(2)}")
            op = vncc.OP_JZ if neg else vncc.OP_JNZ
            self._emit_jump_ref(op, vid, 0, true_label)
            self._emit_jump_ref(vncc.OP_JUMP, 0, 0, false_label)
            return

        m_ret = re.match(r'^_return\s*(==|!=)\s*m(\d+)$', s)
        if m_ret:
            op = vncc.OP_JEQ if m_ret.group(1) == "==" else vncc.OP_JNE
            self._emit_jump_ref(op, self.var("_return"), int(m_ret.group(2)), true_label)
            self._emit_jump_ref(vncc.OP_JUMP, 0, 0, false_label)
            return

        m_cmp = re.match(r'^([A-Za-z_]\w*)\s*(==|!=|>=|<=|>|<)\s*(-?\d+)$', s)
        if m_cmp:
            cmp_map = {
                "==": vncc.OP_JEQ, "!=": vncc.OP_JNE,
                "<": vncc.OP_JLT, ">=": vncc.OP_JGE,
                ">": vncc.OP_JGT, "<=": vncc.OP_JLE,
            }
            vid = self.var(m_cmp.group(1))
            val = int(m_cmp.group(3)) & 0xFFFF
            self._emit_jump_ref(cmp_map[m_cmp.group(2)], vid, val, true_label)
            self._emit_jump_ref(vncc.OP_JUMP, 0, 0, false_label)
            return

        # Fallback: treat bare variable as truthy check
        if re.match(r'^(not\s+)?[A-Za-z_]\w*$', s):
            neg = s.startswith("not ")
            vname = s[4:].strip() if neg else s
            self._emit_jump_ref(vncc.OP_JZ if neg else vncc.OP_JNZ, self.var(vname), 0, true_label)
            self._emit_jump_ref(vncc.OP_JUMP, 0, 0, false_label)
            return

        self.warnings.append(f"unhandled condition: {s!r}")
        self._emit_jump_ref(vncc.OP_JUMP, 0, 0, false_label)

    # -- AST compilation ----------------------------------------------------

    def compile_imachine_block(self, blk: list, scope: str) -> None:
        uid = 0
        for b in blk:
            cls = getattr(b, "_cls", "")
            if cls == "renpy.ast.Call":
                lbl = getattr(b, "label", "")
                args_obj = getattr(b, "arguments", None)
                args_list = getattr(args_obj, "arguments", None) if args_obj else None
                arg0 = str(args_list[0][1]).strip().strip("\"'") if args_list else ""
                if lbl == "iscene" and arg0:
                    self.emit(vncc.OP_SET, self.var(f"seen_{arg0}"), 1)
                    self._emit_jump_ref(vncc.OP_CALL, 0, 0, f"en_{arg0}")
                elif lbl == "imenu" and arg0:
                    self._emit_jump_ref(vncc.OP_CALL, 0, 0, f"en_{arg0}")
                elif lbl == "act_op":
                    stem = re.sub(r"\.[^.]+$", "", arg0)
                    title = ACT_TITLES.get(stem, stem.replace("_", " ").title() or "Katawa Shoujo")
                    self.state["scene"] = "black"
                    self.state["sprites"].clear()
                    self.ensure_frame()
                    self.emit(vncc.OP_SAY, 0, self.s(title))
                elif lbl == "path_end":
                    msg = PATH_END_TITLES.get(arg0.lower(), f"Ending Reached — {arg0.title()}")
                    self.state["scene"] = "black"
                    self.state["sprites"].clear()
                    self.ensure_frame()
                    self.emit(vncc.OP_SAY, 0, self.s(msg))
                else:
                    self.warnings.append(f"{scope}: unknown imachine call {lbl}({arg0})")
            elif cls == "renpy.ast.UserStatement":
                line = (getattr(b, "line", "") or "").strip()
                if line.startswith("jump_out "):
                    tgt = line.split()[-1]
                    self._emit_jump_ref(vncc.OP_JUMP, 0, 0, tgt)
            elif cls == "renpy.ast.Python":
                src = pysrc(b.code).strip()
                for ln in src.splitlines():
                    ln = ln.strip()
                    m_inc = re.match(r'^([A-Za-z_]\w*)\s*\+=\s*(\d+)$', ln)
                    m_dec = re.match(r'^([A-Za-z_]\w*)\s*-=\s*(\d+)$', ln)
                    m_set = re.match(r'^([A-Za-z_]\w*)\s*=\s*(-?\d+|True|False)$', ln)
                    if m_inc:
                        self.emit(vncc.OP_ADD, self.var(m_inc.group(1)), int(m_inc.group(2)) & 0xFFFF)
                    elif m_dec:
                        self.emit(vncc.OP_ADD, self.var(m_dec.group(1)), (-int(m_dec.group(2))) & 0xFFFF)
                    elif m_set:
                        raw_v = m_set.group(2)
                        val = 1 if raw_v == "True" else (0 if raw_v == "False" else int(raw_v))
                        self.emit(vncc.OP_SET, self.var(m_set.group(1)), val & 0xFFFF)
            elif cls == "renpy.ast.If":
                uid += 1
                end_lbl = f"__if_end_{scope}_{len(self.code)}_{uid}"
                for idx, (cond, sub) in enumerate(b.entries):
                    t_lbl = f"__if_t_{scope}_{len(self.code)}_{idx}"
                    f_lbl = f"__if_f_{scope}_{len(self.code)}_{idx}"
                    self.compile_cond_true_jumps(str(cond), t_lbl, f_lbl)
                    self.mark_label(t_lbl)
                    self.compile_imachine_block(sub, f"{scope}_b{idx}")
                    self._emit_jump_ref(vncc.OP_JUMP, 0, 0, end_lbl)
                    self.mark_label(f_lbl)
                self.mark_label(end_lbl)

    def compile_script_stmts(self, stmts: list, script_name: str, emit_menu_ret: bool = True) -> None:
        in_menu_label = False
        for s in stmts:
            cls = getattr(s, "_cls", "")
            if cls == "renpy.ast.Label":
                name = getattr(s, "name", "")
                if name:
                    if in_menu_label and emit_menu_ret:
                        self.emit(vncc.OP_RET)
                    self.mark_label(name)
                    in_menu_label = name.startswith("en_choice") or "_choice" in name
                if getattr(s, "block", None):
                    self.compile_script_stmts(s.block, script_name, emit_menu_ret=False)
            elif cls == "renpy.ast.Scene":
                self.state["sprites"].clear()
                imspec = getattr(s, "imspec", None)
                if imspec and imspec[0]:
                    spec_key = " ".join(str(x).lower() for x in imspec[0])
                    if self.assets.load(spec_key, "scene") is not None:
                        self.state["scene"] = spec_key
            elif cls == "renpy.ast.Show":
                imspec = getattr(s, "imspec", None)
                if imspec and imspec[0]:
                    parts = [str(x).lower() for x in imspec[0]]
                    tag = parts[0]
                    spec_key = " ".join(parts)
                    if tag in ("bg", "ev"):
                        if self.assets.load(spec_key, "scene") is not None:
                            self.state["scene"] = spec_key
                            if tag == "ev":
                                self.state["sprites"].clear()
                    elif tag not in VFX_SKIP_TAGS:
                        x_frac = parse_xalign(imspec[3] if len(imspec) > 3 else [])
                        if x_frac is None:
                            self.state["sprites"].pop(tag, None)
                        elif self.assets.load(spec_key, "sprite") is not None:
                            self.state["sprites"][tag] = (spec_key, x_frac)
            elif cls == "renpy.ast.Hide":
                imspec = getattr(s, "imspec", None)
                if imspec and imspec[0]:
                    tag = str(imspec[0][0]).lower()
                    self.state["sprites"].pop(tag, None)
            elif cls == "renpy.ast.Say":
                text = clean_text(getattr(s, "what", "") or "")
                who = self.resolve_speaker(getattr(s, "who", None))
                self.last_speaker = who
                if text:
                    self.ensure_frame()
                    self.emit(vncc.OP_SAY, self.s(who), self.s(text))
            elif cls == "renpy.ast.Menu":
                items = getattr(s, "items", []) or []
                first_idx = len(self.choices)
                choice_end = f"__menu_end_{script_name}_{len(self.code)}"
                targets: list[str] = []
                for idx, it in enumerate(items):
                    label_txt = clean_text(str(it[0] or ""))
                    tgt_lbl = f"__mopt_{script_name}_{len(self.code)}_{idx}"
                    targets.append(tgt_lbl)
                    self.choices.append({
                        "text": self.s(label_txt),
                        "cond_var": 0xFFFF,
                        "cond_op": vncc.COND_NONE,
                        "cond_val": 0,
                        "target": 0,
                        "target_label": tgt_lbl,
                    })
                self.ensure_frame()
                self.emit(vncc.OP_MENU, 0xFFFF, (first_idx << 16) | len(items))
                for idx, it in enumerate(items):
                    self.mark_label(targets[idx])
                    blk = it[2] if len(it) >= 3 and it[2] else []
                    self.compile_script_stmts(blk, script_name, emit_menu_ret=False)
                    self._emit_jump_ref(vncc.OP_JUMP, 0, 0, choice_end)
                self.mark_label(choice_end)
            elif cls == "renpy.ast.Return":
                expr = str(getattr(s, "expression", "") or "").strip()
                m_ret = re.match(r'^m(\d+)$', expr)
                if m_ret:
                    self.emit(vncc.OP_SET, self.var("_return"), int(m_ret.group(1)))
                self.emit(vncc.OP_RET)
            elif cls == "renpy.ast.Jump":
                tgt = str(getattr(s, "target", "") or "").strip()
                if tgt:
                    self._emit_jump_ref(vncc.OP_JUMP, 0, 0, tgt)
            elif cls == "renpy.ast.Call":
                lbl = str(getattr(s, "label", "") or "").strip()
                if lbl:
                    self._emit_jump_ref(vncc.OP_CALL, 0, 0, lbl)
            elif cls == "renpy.ast.If":
                end_lbl = f"__sif_end_{script_name}_{len(self.code)}"
                for idx, (cond, sub) in enumerate(s.entries):
                    t_lbl = f"__sif_t_{script_name}_{len(self.code)}_{idx}"
                    f_lbl = f"__sif_f_{script_name}_{len(self.code)}_{idx}"
                    self.compile_cond_true_jumps(str(cond), t_lbl, f_lbl)
                    self.mark_label(t_lbl)
                    self.compile_script_stmts(sub, f"{script_name}_i{idx}", emit_menu_ret=False)
                    self._emit_jump_ref(vncc.OP_JUMP, 0, 0, end_lbl)
                    self.mark_label(f_lbl)
                self.mark_label(end_lbl)
            elif cls == "renpy.ast.UserStatement":
                line = (getattr(s, "line", "") or "").strip()
                if line == "nvl clear":
                    pass
            elif cls == "renpy.ast.Python":
                src = pysrc(s.code).strip()
                for ln in src.splitlines():
                    ln = ln.strip()
                    m_inc = re.match(r'^([A-Za-z_]\w*)\s*\+=\s*(\d+)$', ln)
                    m_set = re.match(r'^([A-Za-z_]\w*)\s*=\s*(-?\d+|True|False)$', ln)
                    if m_inc:
                        self.emit(vncc.OP_ADD, self.var(m_inc.group(1)), int(m_inc.group(2)) & 0xFFFF)
                    elif m_set:
                        rv = m_set.group(2)
                        val = 1 if rv == "True" else (0 if rv == "False" else int(rv))
                        self.emit(vncc.OP_SET, self.var(m_set.group(1)), val & 0xFFFF)
            # Fall through: top-level script scene ends cleanly with RET for call iscene(...)
        if emit_menu_ret and in_menu_label and (not self.code or self.code[-1][0] != vncc.OP_RET):
            self.emit(vncc.OP_RET)
        elif emit_menu_ret and not (self.code and self.code[-1][0] in (vncc.OP_RET, vncc.OP_JUMP, vncc.OP_HALT)):
            self.emit(vncc.OP_RET)

    def patch_jumps(self) -> None:
        unresolved = []
        for pc, tgt in self.jump_patches:
            if tgt not in self.labels:
                if f"en_{tgt}" in self.labels:
                    tgt = f"en_{tgt}"
                else:
                    unresolved.append(tgt)
                    continue
            addr = self.labels[tgt]
            op, a, b = self.code[pc]
            if op in (vncc.OP_JUMP, vncc.OP_JZ, vncc.OP_JNZ, vncc.OP_CALL):
                self.code[pc] = (op, a, addr)
            else:
                if addr >= 0x10000:
                    raise SystemExit(f"ks2vnpack: conditional jump target {tgt}@{addr} exceeds uint16")
                self.code[pc] = (op, a, (addr << 16) | (b & 0xFFFF))
        if unresolved:
            raise SystemExit(f"ks2vnpack: unresolved labels: {sorted(set(unresolved))}")

        for c in self.choices:
            c["target"] = self.labels[c["target_label"]]

    def frame_names(self) -> list[str]:
        names = []
        for f in self.frames:
            name = f["scene"]
            if f["sprites"]:
                name += "|" + "+".join(f"{sp}@{xf:.2f}" for _, (sp, xf) in f["sprites"])
            names.append(name)
        return names


_WORKER_ASSETS: KsAssets | None = None


def _worker_init(rpa_paths: list[str], ui_settings_path: str) -> None:
    global _WORKER_ASSETS
    _WORKER_ASSETS = KsAssets(rpa_paths, ui_settings_path)


def _worker_bake(task: tuple[int, dict, bool]) -> tuple[int, int, int, int, bytes]:
    idx, f, grayscale = task
    assets = _WORKER_ASSETS
    assert assets is not None
    scene_im = assets.load(f["scene"], "scene")
    canvas = scene_im.copy() if scene_im is not None else Image.new("RGBA", (SCREEN_W, SCREEN_H), (0, 0, 0, 255))
    for _tag, (sp_spec, x_frac) in f["sprites"]:
        sp_im = assets.load(sp_spec, "sprite")
        if sp_im is None:
            continue
        x = max(0, min(SCREEN_W - sp_im.width, round(SCREEN_W * x_frac - sp_im.width / 2)))
        y = max(0, SCREEN_H - sp_im.height)
        canvas.alpha_composite(sp_im, (x, y))

    if grayscale:
        bw, lsb, msb = vncc.image_to_gray4_planes(canvas)
        p0 = vncc.packbits(bw)
        p1 = vncc.packbits(lsb)
        p2 = vncc.packbits(msb)
        blob = p0 + p1 + p2
        return (idx, 2, len(p0), len(p0) + len(p1), blob)
    raw = vncc.image_to_1bit(canvas).tobytes()
    pk = vncc.packbits(raw)
    if len(pk) < len(raw):
        return (idx, 1, 0, 0, pk)
    return (idx, 0, 0, 0, raw)


def write_pack_streaming(
    out_path: str,
    cc: KsCompiler,
    rpa_paths: list[str],
    ui_settings_path: str,
    grayscale: bool,
    workers: int,
    title: str,
) -> int:
    # Append dedicated 800x480 Main Menu title frame BEFORE serializing strtab/asset_table!
    title_frame_idx = len(cc.frames)
    cc.frames.append({"scene": "__ks_title__", "sprites": []})

    chapters = []
    for lbl, cname in KS_CHAPTER_ORDER:
        if lbl in cc.labels and cc.labels[lbl] < len(cc.code):
            chapters.append({"name": cname, "pc": int(cc.labels[lbl])})

    prefix_check = json.dumps({"title": title, "title_frame": title_frame_idx, "chapters": chapters}).encode("utf-8")
    if len(prefix_check) >= 3800:
        raise SystemExit(f"ks2vnpack: meta header prefix too large ({len(prefix_check)} bytes)")

    # Register every frame asset name BEFORE serializing strtab!
    fnames = cc.frame_names()
    fname_sids = [cc.s(nm) for nm in fnames]

    blobs = [s.encode("utf-8") for s in cc.strings]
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
    meta = {
        "title": title,
        "title_frame": title_frame_idx,
        "chapters": chapters,
        "generator": "ks2vnpack 0.3",
        "vars": [{"id": i, "name": n} for i, n in enumerate(cc.vars)],
        "labels": cc.labels,
        "warnings": cc.warnings[:50],
    }
    meta_blob = json.dumps(meta, indent=1).encode("utf-8")

    nframes = len(cc.frames)
    strtab_off = vncc.HEADER
    script_off = strtab_off + len(strtab)
    choice_off = script_off + len(script)
    asset_off = choice_off + len(choice_blob)
    data_off = asset_off + vncc.ASSET_ENTRY * nframes

    table_entries = [b""] * nframes
    tasks = ((idx, f, grayscale) for idx, f in enumerate(cc.frames))
    cursor = data_off

    with open(out_path, "wb") as fh:
        fh.write(b"\x00" * vncc.HEADER)
        fh.write(strtab)
        fh.write(script)
        fh.write(choice_blob)
        fh.write(b"\x00" * (vncc.ASSET_ENTRY * nframes))

        def record_result(res: tuple[int, int, int, int, bytes]) -> None:
            nonlocal cursor
            idx, fmt, p1_off, p2_off, blob = res
            fh.write(blob)
            table_entries[idx] = struct.pack(
                vncc.ASSET_STRUCT, fname_sids[idx], 0, SCREEN_W, SCREEN_H,
                fmt, cursor, len(blob), p1_off, p2_off, 0, 0, 0,
            )
            cursor += len(blob)
            if (idx + 1) % 250 == 0 or idx + 1 == nframes:
                print(f"  baked {idx + 1}/{nframes} frames...", flush=True)

        if workers > 1 and nframes > 1:
            with multiprocessing.Pool(processes=workers, initializer=_worker_init,
                                      initargs=(rpa_paths, ui_settings_path)) as pool:
                for res in pool.imap(_worker_bake, tasks, chunksize=8):
                    record_result(res)
        else:
            _worker_init(rpa_paths, ui_settings_path)
            for t in tasks:
                record_result(_worker_bake(t))

        meta_off = cursor
        fh.write(meta_blob)
        total_size = cursor + len(meta_blob)
        if total_size >= 0x100000000:
            raise SystemExit(f"ks2vnpack: pack size {total_size} exceeds 4 GiB uint32 limit")

        asset_table = b"".join(table_entries)
        header = struct.pack(
            "<4sHHIIIIIIIIIIIIHHHH",
            vncc.MAGIC, vncc.VERSION, 0,
            strtab_off, len(strtab), script_off, len(script),
            asset_off, len(asset_table), nframes,
            choice_off, len(choice_blob), len(cc.choices),
            meta_off, len(meta_blob),
            SCREEN_W, SCREEN_H, BAND_Y, BAND_H,
        )
        fh.seek(0)
        fh.write(header)
        fh.seek(asset_off)
        fh.write(asset_table)

    return total_size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("game_dir", help="Extracted Katawa Shoujo game/ directory")
    ap.add_argument("--rpa", action="append", default=[], help="RPA archive paths in priority order")
    ap.add_argument("--act1", action="store_true", help="Compile Act 1 only (Monday-Sunday)")
    ap.add_argument("--gray", action="store_true", help="Encode frames as 4-level grayscale (format 2)")
    ap.add_argument("--workers", type=int, default=4, help="Parallel frame baking workers")
    ap.add_argument("-o", "--out", default="katawa-shoujo-full-gray.vnpack")
    args = ap.parse_args()

    rpa_paths = list(args.rpa)
    if not rpa_paths:
        default_data = os.path.join(args.game_dir, "data.rpa")
        if os.path.isfile(default_data):
            rpa_paths.append(default_data)

    ui_settings_path = os.path.join(args.game_dir, "ui_settings.rpyc")
    assets = KsAssets(rpa_paths, ui_settings_path)
    speakers = parse_speakers(os.path.join(args.game_dir, "ui-strings.rpyc"))
    cc = KsCompiler(assets, speakers)

    # Emit entry jump to imachine
    entry_jump = cc.emit(vncc.OP_JUMP, 0, 0)
    cc.jump_patches.append((entry_jump, "NOP1"))

    # Compile imachine.rpyc labels
    im_stmts = load_rpyc(os.path.join(args.game_dir, "imachine.rpyc"))
    seen_im_exit = False
    for s in im_stmts:
        if getattr(s, "_cls", "") != "renpy.ast.Label":
            continue
        lbl = s.name
        if args.act1 and seen_im_exit:
            break
        cc.mark_label(lbl)
        if lbl == "op_video":
            cc.state["scene"] = "black"
            cc.state["sprites"].clear()
            cc.ensure_frame()
            cc.emit(vncc.OP_SAY, 0, cc.s("Katawa Shoujo — Opening"))
            cc._emit_jump_ref(vncc.OP_JUMP, 0, 0, "NOP2")
        elif lbl == "tc_act1":
            cc.state["scene"] = "black"
            cc.state["sprites"].clear()
            cc.ensure_frame()
            cc.emit(vncc.OP_SAY, 0, cc.s("Act 1: Life Expectancy"))
            cc._emit_jump_ref(vncc.OP_JUMP, 0, 0, "A1")
        else:
            cc.compile_imachine_block(s.block, lbl)
        if lbl == "A44":
            seen_im_exit = True

    if args.act1:
        for exit_lbl, exit_msg in ACT1_EXIT_LABELS.items():
            cc.mark_label(exit_lbl)
            cc.state["scene"] = "black"
            cc.state["sprites"].clear()
            cc.ensure_frame()
            cc.emit(vncc.OP_SAY, 0, cc.s(exit_msg))
            cc.emit(vncc.OP_HALT)
    else:
        cc.mark_label("restart")
        cc.state["scene"] = "black"
        cc.state["sprites"].clear()
        cc.ensure_frame()
        cc.emit(vncc.OP_SAY, 0, cc.s("Thank you for playing Katawa Shoujo."))
        cc.emit(vncc.OP_HALT)

    # Helper labels from UI scripts (timeskip transition)
    cc.mark_label("en_timeskip")
    cc.state["scene"] = "black"
    cc.state["sprites"].clear()
    cc.ensure_frame()
    cc.emit(vncc.OP_SAY, 0, cc.s("..."))
    cc.emit(vncc.OP_RET)

    # Compile scripts (Act 1 or all 22 routes)
    scripts = ACT1_SCRIPTS if args.act1 else ALL_SCRIPTS
    for script_fn in scripts:
        stmts = load_rpyc(os.path.join(args.game_dir, script_fn))
        cc.compile_script_stmts(stmts, script_fn, emit_menu_ret=True)

    cc.patch_jumps()
    scope_tag = "Act 1" if args.act1 else "Full"
    print(f"parsed {scope_tag}: {len(cc.code)} insns, {len(cc.choices)} choices, "
          f"{len(cc.frames)} unique frames, {len(assets.missing)} missing assets", flush=True)
    if cc.warnings:
        print(f"  warnings ({len(cc.warnings)}): {cc.warnings[:10]}", flush=True)

    missing_list = sorted(assets.missing)
    assets.cache.clear()
    for ar in assets.archives:
        ar.close()

    total_size = write_pack_streaming(
        args.out, cc, rpa_paths, ui_settings_path,
        grayscale=args.gray, workers=max(1, args.workers),
        title=f"Katawa Shoujo ({scope_tag})",
    )

    print(f"compiled {args.game_dir} -> {args.out}")
    print(f"  {total_size/1024/1024:.2f} MiB ({total_size} bytes) | {len(cc.code)} insns | "
          f"{len(cc.strings)} strings | {len(cc.choices)} choices | {len(cc.frames)} frames")
    print(f"  missing assets ({len(missing_list)}): {missing_list[:25]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
