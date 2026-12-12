#!/usr/bin/env python3
"""rpyreport.py - measure how much of a Ren'Py game survives a 1-bit e-ink subset.

Two questions this answers, with numbers instead of guesses:
  1. Which script statements map to a minimal VN bytecode VM, which degrade,
     and which have to be refused outright?
  2. What does the art actually cost once it is 800x480 1-bit XTG?

No Ren'Py install needed: it reads .rpy source text and never executes it, so it
is safe on a game directory you did not write.
"""

import argparse
import json
import os
import re
import sys

# ---------------------------------------------------------------------------
# statement taxonomy
# ---------------------------------------------------------------------------

SUPPORTED = "supported"   # maps 1:1 onto the VN VM
DEGRADED = "degraded"     # keeps the game playable, loses the effect
REFUSED = "refused"       # no equivalent on a 1-bit e-ink panel
CONFIG = "config"         # engine configuration, discarded with the UI

KEYWORDS = {
    # narrative flow: the whole point
    "label": (SUPPORTED, ""),
    "jump": (SUPPORTED, ""),
    "call": (SUPPORTED, "label calls only"),
    "return": (SUPPORTED, ""),
    "if": (SUPPORTED, ""),
    "elif": (SUPPORTED, ""),
    "else": (SUPPORTED, ""),
    "menu": (SUPPORTED, "choices become a pick-list"),
    "pass": (SUPPORTED, ""),

    # staging: static images only
    "scene": (SUPPORTED, ""),
    "show": (SUPPORTED, "attributes fold into the image key"),
    "hide": (SUPPORTED, ""),

    # cheap wins
    "default": (SUPPORTED, ""),
    "$": (DEGRADED, "simple assignment/arith only"),
    "pause": (DEGRADED, "dropped"),
    "centered": (SUPPORTED, "rendered as a say"),
    "extend": (SUPPORTED, "appended to the previous say"),
    "window": (DEGRADED, "engine owns the text band"),

    # a 1-bit panel with no speaker cannot honour these
    "with": (DEGRADED, "transition becomes an instant cut"),
    "play": (DEGRADED, "no audio hardware"),
    "stop": (DEGRADED, "no audio hardware"),
    "queue": (DEGRADED, "no audio hardware"),
    "voice": (DEGRADED, "no audio hardware"),
    "nvl": (DEGRADED, "folded into the standard text band"),

    # the wall
    "define": (SUPPORTED, "literals only; config.* is dropped"),
    "screen": (REFUSED, "screen language has no equivalent"),
    "style": (REFUSED, "the engine owns layout"),
    "transform": (REFUSED, "ATL animation"),
    "image": (REFUSED, "static files only; ATL image blocks refused"),
    "layeredimage": (REFUSED, "runtime compositing"),
    "translate": (REFUSED, "one language per pack"),
    "python": (REFUSED, "arbitrary Python"),
    "init": (REFUSED, "init blocks run engine code"),
    "while": (REFUSED, "unbounded loop in a turn-based VM"),
    "for": (REFUSED, ""),
    "camera": (REFUSED, "movement/animation"),
}

# block statements whose body is entirely refused: count the block once, not
# every line inside it, or the refusal percentage is meaningless.
OPAQUE_BLOCKS = {"screen", "python", "init", "transform", "layeredimage", "style",
                 "translate", "image", "while", "for"}

CONFIG_PREFIXES = ("config.", "build.", "gui.", "preferences.", "style.", "_preferences")

SAY_RE = re.compile(r'^\s*(?P<who>[A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*)?\s*"(?P<text>.*)"\s*(?:\(.*\))?\s*$')
SCREEN_CALL_RE = re.compile(r'^(?:call|show|hide)\s+screen\b')
RENPY_API_RE = re.compile(r'\brenpy\.[a-zA-Z_]+')
PERSISTENT_RE = re.compile(r'\bpersistent\.[a-zA-Z_]+')
TEXT_TAG_RE = re.compile(r'\{([a-zA-Z/][^}]*)\}')
INTERP_RE = re.compile(r'\[[a-zA-Z_][^\]]*\]')
CHOICE_RE = re.compile(r'^\s*"(?P<text>.*?)"\s*(?:if\s+(?P<cond>.+?))?\s*:\s*$')

DEFAULT_IGNORE = ["screens.rpy", "gui.rpy", "options.rpy", "testcases.rpy"]


def strip_comment(line: str) -> str:
    out, in_str, esc = [], False, False
    for ch in line:
        if esc:
            out.append(ch)
            esc = False
            continue
        if ch == "\\":
            out.append(ch)
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            out.append(ch)
            continue
        if ch == "#" and not in_str:
            break
        out.append(ch)
    return "".join(out).rstrip()


def first_word(text: str) -> str:
    m = re.match(r'^\s*([A-Za-z_$][\w.$]*)', text)
    return m.group(1) if m else ""


def classify(text: str):
    """Return (keyword, category, note, detail) for one logical line."""
    if SCREEN_CALL_RE.match(text):
        return "call screen", REFUSED, "screen language", ""

    kw = first_word(text)

    if kw == "$":
        if RENPY_API_RE.search(text):
            return "$ renpy.*", REFUSED, "engine API call", ""
        if PERSISTENT_RE.search(text):
            return "$ persistent", DEGRADED, "kept in the save file instead", ""
        return "$", DEGRADED, "", ""

    # engine configuration: define/default of a config namespace value
    if kw in ("define", "default"):
        rest = text[len(kw):].strip()
        target = rest.split("=")[0].strip()
        if target.startswith(CONFIG_PREFIXES):
            return kw + " config", CONFIG, "discarded with the UI", ""
        if kw == "define" and "Character(" in rest:
            return "define character", SUPPORTED, "speaker name only; colour and text args dropped", ""

    if kw in KEYWORDS:
        cat, note = KEYWORDS[kw]
        return kw, cat, note, ""

    if RENPY_API_RE.search(text):
        return "renpy.*", REFUSED, "engine API call", ""

    # a menu option: "text": or "text" if condition:
    if CHOICE_RE.match(text):
        return "choice", SUPPORTED, "", ""

    m = SAY_RE.match(text)
    if m:
        who = (m.group("who") or "").strip()
        return ("say" if who else "narrate"), SUPPORTED, "", who

    return (kw or "?"), REFUSED, "unrecognised statement", ""


def iter_lines(path):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for lineno, raw in enumerate(fh, 1):
            raw = raw.replace("\ufeff", "")
            yield lineno, raw


def analyse_script(path):
    """Classify every logical line; collapse refused block bodies.

    Returns (rows, skipped) where rows are (lineno, kw, cat, note, detail, text)
    and skipped maps construct -> body lines swallowed by an opaque block.
    """
    rows, skipped = [], {}
    skip_below, skip_kw, skip_count = None, None, 0
    in_docstring = False

    for lineno, raw in iter_lines(path):
        line = strip_comment(raw)
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        text = line.strip()

        if text.count('"""') % 2 == 1:
            in_docstring = not in_docstring
            continue
        if in_docstring:
            continue

        # body of a refused block: swallow it, count it once
        if skip_below is not None:
            if indent > skip_below:
                skip_count += 1
                continue
            skipped[skip_kw] = max(skipped.get(skip_kw, 0), skip_count)
            skip_below = skip_kw = None
            skip_count = 0

        kw, cat, note, detail = classify(text)
        rows.append((lineno, kw, cat, note, detail, text))

        if cat == REFUSED and text.endswith(":") and kw in OPAQUE_BLOCKS:
            skip_below, skip_kw, skip_count = indent, kw, 0

    if skip_below is not None:
        skipped[skip_kw] = max(skipped.get(skip_kw, 0), skip_count)
    return rows, skipped


def image_inventory(game_dir):
    """Project game/images onto 800x480 1-bit XTG and measure the cost."""
    img_dir = os.path.join(game_dir, "images")
    if not os.path.isdir(img_dir):
        return None
    try:
        from PIL import Image
    except ImportError:
        return {"error": "Pillow not installed, skipped asset projection"}

    def packbits_len(data: bytes) -> int:
        total, i, n = 0, 0, len(data)
        while i < n:
            run = 1
            while i + run < n and data[i + run] == data[i] and run < 128:
                run += 1
            if run >= 3:
                total += 2
                i += run
            else:
                j = i
                while j < n and j - i < 128:
                    k = j + 1
                    while k < n and data[k] == data[j] and k - j < 3:
                        k += 1
                    if k - j >= 3:
                        break
                    j = k
                total += 1 + (j - i)
                i = j
        return total

    entries, total_raw, total_packed, total_src = [], 0, 0, 0
    for name in sorted(os.listdir(img_dir)):
        if not name.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
            continue
        path = os.path.join(img_dir, name)
        src_size = os.path.getsize(path)
        with Image.open(path) as im:
            orig = im.size
            im = im.convert("RGBA")
            scale = min(800 / im.width, 480 / im.height)
            w, h = max(1, int(im.width * scale)), max(1, int(im.height * scale))
            small = im.resize((w, h), Image.LANCZOS)
            lo, hi = small.getchannel("A").getextrema()
            one_bit = small.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
            px = one_bit.load()
            raw = bytearray()
            for y in range(h):
                byte = bit = 0
                for x in range(w):
                    if px[x, y]:
                        byte |= 0x80 >> bit
                    bit += 1
                    if bit == 8:
                        raw.append(byte)
                        byte = bit = 0
                if bit:
                    raw.append(byte)
            raw = bytes(raw)
            entries.append({
                "file": name,
                "source_px": f"{orig[0]}x{orig[1]}",
                "target_px": f"{w}x{h}",
                "source_bytes": src_size,
                "xtg_bytes": len(raw),
                "xtg_packed_bytes": packbits_len(raw),
                "has_alpha": lo < 255,
            })
            total_raw += len(raw)
            total_packed += entries[-1]["xtg_packed_bytes"]
            total_src += src_size

    return {"count": len(entries), "source_bytes": total_src, "xtg_bytes": total_raw,
            "xtg_packed_bytes": total_packed, "entries": entries}


def file_line_count(path):
    try:
        with open(path, "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("game_dir", help="path to a Ren'Py game/ directory")
    ap.add_argument("--json", help="write the full report as JSON here")
    ap.add_argument("--ignore", nargs="*", default=DEFAULT_IGNORE,
                    help="engine UI/config files that get replaced, not converted")
    args = ap.parse_args()

    game_dir = os.path.abspath(args.game_dir)
    rpy = sorted(f for f in os.listdir(game_dir) if f.endswith(".rpy"))
    if not rpy:
        sys.exit(f"no .rpy files in {game_dir} (a shipped .rpyc-only game needs unrpyc first)")

    replaced = [f for f in rpy if f in args.ignore]
    converted = [f for f in rpy if f not in args.ignore]

    counts = {SUPPORTED: 0, DEGRADED: 0, REFUSED: 0, CONFIG: 0}
    by_construct, examples, per_file = {}, {}, {}
    labels = say_lines = menus = choices = 0
    images, text_tags, interps, longest = set(), {}, 0, 0
    skipped_blocks = {}

    for name in converted:
        rows, skipped = analyse_script(os.path.join(game_dir, name))
        per_file[name] = len(rows)
        for kw, n in skipped.items():
            skipped_blocks[kw] = skipped_blocks.get(kw, 0) + n
        for lineno, kw, cat, note, detail, text in rows:
            counts[cat] += 1
            key = (kw, cat)
            by_construct[key] = by_construct.get(key, 0) + 1
            examples.setdefault(key, (f"{name}:{lineno}", text))
            if kw == "label":
                labels += 1
            if kw in ("say", "narrate"):
                say_lines += 1
                m = re.search(r'"(.*)"', text)
                if m:
                    body = m.group(1)
                    longest = max(longest, len(body))
                    for tag in TEXT_TAG_RE.findall(body):
                        name_tag = tag.lstrip("/").split("=")[0]
                        text_tags[name_tag] = text_tags.get(name_tag, 0) + 1
                    interps += len(INTERP_RE.findall(body))
            if kw == "menu":
                menus += 1
            if CHOICE_RE.match(text):
                choices += 1
            if kw in ("scene", "show", "hide"):
                m = re.match(r'^\s*(?:scene|show|hide)\s+(?:expression\s+)?([A-Za-z_]\w*(?:\s+[A-Za-z_]\w*)*)', text)
                if m:
                    images.add(m.group(1).strip())

    scored = counts[SUPPORTED] + counts[DEGRADED] + counts[REFUSED]
    assets = image_inventory(game_dir)

    print(f"Ren'Py subset report: {game_dir}\n")
    print(f"  converted (game script) : {', '.join(f'{f} ({per_file[f]} stmt)' for f in converted)}")
    for f in replaced:
        print(f"  replaced with our UI    : {f} ({file_line_count(os.path.join(game_dir, f))} lines)")
    print()
    print(f"  statements scored    : {scored}")
    if counts[CONFIG]:
        print(f"  engine config, dropped : {counts[CONFIG]}")
    print(f"  labels / say / menus : {labels} / {say_lines} / {menus}  ({choices} choices)")
    print(f"  longest say line     : {longest} chars")
    print(f"  distinct image keys  : {len(images)}")
    if text_tags:
        print(f"  inline text tags     : {', '.join(f'{k}x{v}' for k, v in sorted(text_tags.items(), key=lambda x: -x[1]))}")
    if interps:
        print(f"  [variable] interps   : {interps}")
    print()
    for cat in (SUPPORTED, DEGRADED, REFUSED):
        pct = 100.0 * counts[cat] / scored if scored else 0
        print(f"  {cat:11s} {counts[cat]:5d}  {pct:5.1f}%")
    if scored:
        conv = 100.0 * (counts[SUPPORTED] + counts[DEGRADED]) / scored
        print(f"\n  -> {conv:.1f}% of the game script converts (direct + degraded);"
              f" {100.0*counts[REFUSED]/scored:.1f}% needs rework or a no")
    print()
    print("  by construct (supported first):")
    for (kw, cat), n in sorted(by_construct.items(), key=lambda x: (x[0][1] != SUPPORTED, -x[1])):
        loc, text = examples[(kw, cat)]
        print(f"    {cat:11s} {kw:16s} {n:5d}   e.g. {loc}  {text[:50]}")
    if skipped_blocks:
        print()
        print("  refused block bodies not counted line-by-line:")
        for kw, n in sorted(skipped_blocks.items(), key=lambda x: -x[1]):
            print(f"    {kw:16s} {n:5d} lines inside")
    if assets and "error" not in assets:
        print()
        print("  art (images/ projected to 800x480 1-bit XTG, Floyd-Steinberg):")
        print(f"    {assets['count']} files, {assets['source_bytes']/1e6:.2f} MB source"
              f" -> {assets['xtg_bytes']/1024:.0f} KB raw XTG"
              f" -> {assets['xtg_packed_bytes']/1024:.0f} KB PackBits")
        sprites = [e for e in assets["entries"] if e["has_alpha"]]
        print(f"    {len(sprites)} carry alpha (mask, or pre-composite per scene)")
        for e in assets["entries"]:
            print(f"      {e['file']:32s} {e['source_px']:>10s} -> {e['target_px']:>9s}"
                  f"  {e['source_bytes']/1024:7.0f} KB -> {e['xtg_packed_bytes']/1024:5.0f} KB")
    elif assets:
        print(f"\n  art: {assets['error']}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump({
                "game_dir": game_dir,
                "converted_files": converted,
                "replaced_files": replaced,
                "statements_per_file": per_file,
                "counts": counts,
                "by_construct": {f"{k[0]}|{k[1]}": v for k, v in by_construct.items()},
                "refused_block_bodies": skipped_blocks,
                "labels": labels, "say_lines": say_lines, "menus": menus,
                "choices": choices, "longest_line": longest,
                "distinct_images": sorted(images),
                "text_tags": text_tags, "interpolations": interps,
                "assets": assets,
            }, fh, indent=2)
        print(f"\n  json -> {args.json}")


if __name__ == "__main__":
    main()
