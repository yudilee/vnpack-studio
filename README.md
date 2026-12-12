# vnpack-studio

Desktop GUI & converter toolkit for packing **Ren'Py** and **ChoiceScript** games into `.vnpack` (v1 & v2) format for [**InkQuest**](https://github.com/yudilee/InkQuest) / CrossInk e-ink readers (**Xteink X3 & X4**).

---

## Screenshots

| Convert Tab (Ren'Py & ChoiceScript) | Inspect `.vnpack` v2 | 4-Grayscale Image Preview |
| :---: | :---: | :---: |
| <img src="docs/screenshots/studio_convert.png" width="320" alt="Convert Tab" /> | <img src="docs/screenshots/studio_inspect_v2.png" width="320" alt="Inspect v2" /> | <img src="docs/screenshots/studio_inspect_gray.png" width="320" alt="4-Grayscale Preview" /> |

---

## Features

- **GUI Converter (`eframe` / `egui`):**
  - Convert **Ren'Py** games (`.rpa` archives or extracted `game/` folders) into `.vnpack` v1 (`vncc.py`, `rpa.py`, `rpyparse.py`, `ks2vnpack.py`).
  - Convert **ChoiceScript** games (including compiled HTML or `scenes/` + `*image` assets + `choicescript_stats`) into `.vnpack` v2 (`cs2/cscc2.py`).
- **Built-in `.vnpack` Inspector:** Browse scenes, labels, images (with 4-level e-ink grayscale preview), and verify packs before copying to your SD card.

---

## Requirements

- **Python 3.10+** with **Pillow** (`pip install pillow`) for image dithering/scaling during conversion.
- Keep `vnpack-studio` (or `vnpack-studio.exe`) in the same folder as `vncc.py` and `cs2/` (the release archives already bundle them together).

## Building from Source

```bash
cargo build --release
./target/release/vnpack-studio
```

---

## Credits

Companion tool for [InkQuest](https://github.com/yudilee/InkQuest).  
Built using **Antigravity** and other AI agent.
