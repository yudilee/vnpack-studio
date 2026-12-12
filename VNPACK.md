# .vnpack — visual novel pack format, version 1

A compiled, seekable story pack for e-ink readers (target: Xteink X4, ESP32-C3,
800x480 1-bit, ~380 KB RAM, no audio). Everything is little-endian.

Design rules:

1. **Seekable, never fully loaded.** The runtime reads the header, then jumps
   straight to the instruction it needs. On a locked device there is no spare
   flash partition to mmap from, so SD random access is the only option.
2. **No post-init allocation.** Section sizes are known up front.
3. **Pre-composited frames.** Each distinct (background + visible sprites) state
   is compiled into one full-screen 1-bit bitmap. The runtime blits and refreshes;
   it never layers images.
4. **Text is not in the pack.** Glyphs come from the firmware's font engine, so a
   pack stays language- and font-independent.
5. **Refuse, don't crash.** Every offset/length is bounds-checked against the file
   before use.

## Header (64 bytes)

    off  type  field
      0  4s    magic = "VNPK"
      4  u16   version = 1
      6  u16   flags   (bit0: pack has audio references that were dropped)
      8  u32   strtab_off
     12  u32   strtab_len
     16  u32   script_off
     20  u32   script_len
     24  u32   asset_off
     28  u32   asset_len
     32  u32   asset_count
     36  u32   choice_off
     40  u32   choice_len
     44  u32   choice_count
     48  u32   meta_off
     52  u32   meta_len
     56  u16   screen_w        (800)
     58  u16   screen_h        (480)
     60  u16   band_y          (top of the text band, e.g. 340)
     62  u16   band_h          (band height, e.g. 140)

## String table

    u32 count
    count x { u32 offset, u32 length }   # offset relative to data start
    data bytes (UTF-8, not NUL-terminated)

String 0 is reserved and always the empty string.

## Script: instructions, 7 bytes each

    u8  op
    u16 a
    u32 b

| op | name | a | b | effect |
|---|---|---|---|---|
| 1 | SAY | who string id | text string id | present one dialogue page; wait for input |
| 2 | FRAME | 0 | asset id | blit a pre-composited frame (full refresh) |
| 3 | SET | var id | value | var = value |
| 4 | ADD | var id | value | var += value |
| 5 | JUMP | 0 | target pc | unconditional |
| 6 | JZ | var id | target pc | if var == 0 |
| 7 | JNZ | var id | target pc | if var != 0 |
| 8 | MENU | prompt string id or 0xFFFF | (first_choice << 16) \| count | present choices |
| 9 | HALT | 0 | 0 | end of story; back to the engine's menu |
| 10 | NOP | 0 | 0 | label anchor, debug aid |
| 11 | JEQ | var id | (target pc << 16) \| value | jump if var == value |
| 12 | JNE | var id | (target pc << 16) \| value | jump if var != value |
| 13 | CALL | 0 | target pc | push the return pc, jump |
| 14 | RET | 0 | 0 | pop and return; halts when the stack is empty |
| 15 | JLT | var id | (target pc << 16) \| value | jump if var < value |
| 16 | JGE | var id | (target pc << 16) \| value | jump if var >= value |
| 17 | JGT | var id | (target pc << 16) \| value | jump if var > value |
| 18 | JLE | var id | (target pc << 16) \| value | jump if var <= value |

`pc` is an instruction index, not a byte offset. Instruction 0 is the entry point.
Comparison values are 16-bit; the call stack is 16 deep, which is far more than any
branching novel uses. A `return` outside a call ends the story, which is why the same
opcode serves both cases.

## Choice table: 16 bytes per entry

    u32 text string id
    u16 condition var id, 0xFFFF = shown always
    u8  condition op         # 0 none, 1 ==, 2 !=, 3 <, 4 >=, 5 >, 6 <=
    u8  reserved
    i16 condition value
    u32 target pc

## Asset table: 32 bytes per entry

    u32 name string id        # stable key, e.g. "bg lecturehall|sylvie green normal"
    u8  kind                  # 0 = full frame; 1..255 reserved
    u16 w
    u16 h
    u8  format                # 0 = raw 1bpp row-major MSB-first; 1 = PackBits
    u32 data_off              # absolute file offset
    u32 data_len
    u32 mask_off              # 0 when unused (reserved: kind 1 sprites)
    u32 mask_len
    u8  flags
    u8  reserved
    u32 pad

A frame is **full-bleed**: the compiler does not paint the text band. The runtime fills
`band_y .. band_y+band_h` white before drawing glyphs, which is why a frame's band rows
are still dithered art in the pack.

Raw layout matches XTG: rows top to bottom, 8 pixels per byte, MSB = leftmost, and bit 1
is WHITE (the panel clears bits to draw black). Getting that polarity backwards produces
a file that looks right as a thumbnail and inverted on the panel.
`data_len` for a full 800x480 frame is 48000 bytes raw.

PackBits streams may end with one run that spills past the last row (measured 28-89
bytes on every frame of the reference pack; vncc's own Python decoder overshoots to
48071 and crops). A strict decoder that rejects the overshoot rejects every pack this
compiler produces: fill up to the frame, crop the rest, and only treat a large spill
as corruption.

## Meta section: UTF-8 JSON

    {
      "title": "...",
      "generator": "vncc 0.1",
      "vars":   [{"id":0,"name":"book"}],
      "who":    [{"id":0,"name":"Sylvie","source":"script.rpy:2"}],
      "labels": {"start":0,"marry":57},
      "source": [{"pc":0,"file":"script.rpy","line":10}],
      "dropped": ["with fade (script.rpy:16)", "play music (script.rpy:13)"],
      "refused": []
    }

`source` and `labels` exist so the device can print where it is when something
goes wrong, and so a save file can name the node it resumes at.

## Save file (sidecar, not part of the pack)

    u32 magic "VNsv"
    u32 pc
    u32 page          # dialogue page within the current SAY
    u32 var_count, then var_count x i32
    u32 frame_asset   # currently displayed frame
    u32 choice_count, then selected indices (for a log view)
    u32 depth, then depth x u32 return addresses (the call stack)

## Versioning

A reader must refuse a pack whose `version` it does not implement, and refuse a
pack whose `screen_w/screen_h` differ from the panel it is running on. Both are
one-line checks; both prevent the failure mode where a Pro-authored pack is
played at the wrong geometry on a C3.
