#!/usr/bin/env python3
"""vnplay.py - run a .vnpack.

    # headless: walk the story, honour a scripted choice list, dump frames
    python3 vnplay.py question.vnpack --choose 0,0 --shots reports/screens

    # headless with an ASCII dump of selected pages (usable over ssh)
    python3 vnplay.py question.vnpack --choose 1 --ascii 2

    # interactive window (tkinter, 800x480 1-bit, no extra deps)
    python3 vnplay.py question.vnpack --window
"""

from __future__ import annotations

import argparse
import os
import sys

from vnvm import Pack, Renderer, VM, ascii_preview, open_pack


class Player:
    """Holds the VM plus the presentation state (page within a say, selection)."""

    def __init__(self, pack: Pack, renderer: Renderer | None = None):
        self.pack = pack
        self.renderer = renderer or Renderer()
        self.vm = VM(pack)
        self.event = {"kind": "say", "who": "", "text": "", "frame": None}
        self.pages: list[list[str]] = [[]]
        self.page = 0
        self.selected = 0
        self.log: list[str] = []
        self.finished = False

    # -- flow
    def advance(self, choice: int | None = None):
        if self.event["kind"] == "menu":
            pick = self.selected if choice is None else choice
            if not self.event["choices"]:
                raise SystemExit("menu with no visible choices")
            self.vm.choose(min(pick, len(self.event["choices"]) - 1), self.event)
        elif self.event["kind"] == "say" and self.page + 1 < len(self.pages):
            self.page += 1
            return
        self._next_event()

    def _next_event(self):
        ev = self.vm.step()
        self.event = ev
        self.page = 0
        self.selected = 0
        if ev["kind"] == "say":
            self.log.append(f"{ev['who']}: {ev['text']}" if ev["who"] else ev["text"])
            self.pages = self.renderer.pages(
                ev["text"], self.pack.screen[0] - 2 * self.renderer.margin,
                self.renderer.max_lines(self.pack))
        elif ev["kind"] == "menu":
            self.log.append("[menu] " + " | ".join(t for _i, t in ev["choices"]))
            self.pages = [[]]
        elif ev["kind"] == "end":
            self.finished = True
            self.pages = [[]]

    # -- presentation
    def image(self):
        if self.event["kind"] == "menu":
            return self.renderer.compose(self.pack, self.event["frame"], "", [],
                                         choices=self.event, selected=self.selected)
        who = self.event.get("who", "")
        lines = self.pages[self.page] if self.pages else []
        return self.renderer.compose(self.pack, self.event.get("frame"), who, lines)


def run_headless(pack: Pack, choices: list[int], shots: str | None,
                 ascii_n: int = 0, quiet: bool = False) -> Player:
    player = Player(pack)
    player._next_event()
    picks = list(choices)
    shot_i, ascii_left = 0, ascii_n

    if shots:
        os.makedirs(shots, exist_ok=True)

    guard = 0
    while not player.finished:
        guard += 1
        if guard > 5000:
            raise SystemExit("story did not terminate")

        if player.event["kind"] == "menu":
            pick = picks.pop(0) if picks else 0
            if pick >= len(player.event["choices"]):
                pick = 0
            player.selected = pick
            if shots:
                player.image().save(os.path.join(shots, f"{shot_i:03d}_menu.png"))
                shot_i += 1
            if ascii_left:
                print(ascii_preview(player.image()))
                ascii_left -= 1
            player.advance(pick)
            continue

        # a say event: dump every page, then move on
        while True:
            if shots:
                who = player.event.get("who") or "narration"
                slug = "".join(c if c.isalnum() else "_" for c in who)[:12]
                player.image().save(os.path.join(shots, f"{shot_i:03d}_{slug}.png"))
                shot_i += 1
            if ascii_left:
                print(ascii_preview(player.image()))
                ascii_left -= 1
            if not quiet:
                print(f"  {player.event.get('who') or '.'}: {player.event.get('text','')[:90]}")
            if player.page + 1 < len(player.pages):
                player.page += 1
            else:
                break
        player.advance()

    return player


def run_window(pack: Pack):
    import tkinter as tk
    from PIL import ImageTk

    player = Player(pack)
    player._next_event()

    root = tk.Tk()
    root.title(f"vnpack preview - {pack.meta.get('title', '')}")
    canvas = tk.Canvas(root, width=pack.screen[0], height=pack.screen[1],
                       highlightthickness=0, bg="white")
    canvas.pack()
    status = tk.Label(root, anchor="w", font=("TkDefaultFont", 9))
    status.pack(fill="x")
    photo = {"img": None}

    def redraw():
        img = player.image()
        photo["img"] = ImageTk.PhotoImage(img)
        canvas.delete("all")
        canvas.create_image(0, 0, anchor="nw", image=photo["img"])
        if player.event["kind"] == "menu":
            where = f"choice {player.selected + 1}/{len(player.event['choices'])}"
        elif player.event["kind"] == "say":
            where = f"page {player.page + 1}/{len(player.pages)}"
        else:
            where = "end"
        status.config(text=f"{where}   pc={player.vm.pc}   spc=next  up/down=select  esc=quit")

    def on_next(_e=None):
        player.advance()
        redraw()

    def on_up(_e=None):
        if player.event["kind"] == "menu":
            player.selected = (player.selected - 1) % max(1, len(player.event["choices"]))
            redraw()

    def on_down(_e=None):
        if player.event["kind"] == "menu":
            player.selected = (player.selected + 1) % max(1, len(player.event["choices"]))
            redraw()

    root.bind("<space>", on_next)
    root.bind("<Return>", on_next)
    root.bind("<Right>", on_next)
    root.bind("<Up>", on_up)
    root.bind("<Down>", on_down)
    root.bind("<Escape>", lambda _e: root.destroy())
    redraw()
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("pack")
    ap.add_argument("--choose", default="", help="comma-separated choice indices, in order")
    ap.add_argument("--shots", help="directory for PNG frames")
    ap.add_argument("--ascii", type=int, default=0, help="print N frames as ASCII")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--window", action="store_true")
    args = ap.parse_args()

    pack = open_pack(args.pack)
    if args.window:
        run_window(pack)
        return

    picks = [int(x) for x in args.choose.split(",") if x.strip() != ""]
    player = run_headless(pack, picks, args.shots, args.ascii, args.quiet)
    print(f"\n  {len(player.log)} lines shown, {len(player.vm.choices_log)} choices taken,"
          f" final frame #{player.event.get('frame')}")
    if player.vm.choices_log:
        print("  choice path:", player.vm.choices_log)


if __name__ == "__main__":
    main()
