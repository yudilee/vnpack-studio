#!/usr/bin/env python3
"""rpa.py - read Ren'Py .rpa asset archives.

Distributed Ren'Py games normally pack game/images/ into game/archive.rpa. Without
a reader, a converter finds the script and no art at all.

Supported: RPA-1.0, RPA-2.0, RPA-3.0, RPA-3.2.

The index is a zlib-compressed Python pickle, so it is read with a restricted
unpickler that refuses every class: an archive from a stranger must not be able to
run code on the machine doing the conversion.
"""

from __future__ import annotations

import io
import os
import pickle
import re
import struct
import zlib

HEADER_RE = re.compile(rb"^RPA-(\d)\.(\d)\s+([0-9a-fA-F]+)(?:\s+([0-9a-fA-F]+))?\r?\n")


class RpaError(Exception):
    pass


class _SafeUnpickler(pickle.Unpickler):
    """Only plain containers and scalars; no class loading, no reduce."""

    ALLOWED = (dict, list, tuple, str, bytes, int, float, bool, type(None))

    def find_class(self, module, name):
        raise RpaError(f"archive index tried to load {module}.{name}; refusing")

    def persistent_load(self, pid):
        raise RpaError("archive index used a persistent id; refusing")


def read_index(blob: bytes) -> dict:
    obj = _SafeUnpickler(io.BytesIO(blob)).load()
    if not isinstance(obj, dict):
        raise RpaError(f"archive index is {type(obj).__name__}, expected dict")
    return obj


class RpaArchive:
    def __init__(self, path: str):
        self.path = path
        self.file_size = os.path.getsize(path)
        self._fh = open(path, "rb")
        head = self._fh.read(80)
        m = HEADER_RE.match(head)
        if not m:
            self._fh.close()
            raise RpaError(f"{path}: not an RPA archive (bad header)")
        major, minor = int(m.group(1)), int(m.group(2))
        self.version = f"{major}.{minor}"
        offset = int(m.group(3), 16)
        self.key = int(m.group(4), 16) if m.group(4) else 0
        if offset >= self.file_size:
            self._fh.close()
            raise RpaError(f"{path}: index offset {offset} past end of file")
        self._fh.seek(offset)
        try:
            index = read_index(zlib.decompress(self._fh.read()))
        except zlib.error as exc:
            self._fh.close()
            raise RpaError(f"{path}: index is not valid zlib ({exc})") from exc
        self.index: dict[str, list[tuple[int, int, bytes]]] = {}
        for name, segments in index.items():
            if not isinstance(name, str):
                continue
            fixed = []
            for seg in segments:
                if not isinstance(seg, (list, tuple)) or len(seg) not in (2, 3):
                    self._fh.close()
                    raise RpaError(f"{path}: malformed segment for {name!r}")
                off, length = int(seg[0]), int(seg[1])
                prefix = b""
                if len(seg) == 3 and seg[2]:
                    prefix = seg[2].encode("latin1") if isinstance(seg[2], str) else bytes(seg[2])
                if self.key:
                    off ^= self.key
                    length ^= self.key
                if off < 0 or length < 0 or off + length > self.file_size:
                    self._fh.close()
                    raise RpaError(f"{path}: {name!r} segment out of bounds")
                fixed.append((off, length, prefix))
            self.index[name] = fixed

    def close(self) -> None:
        if getattr(self, "_fh", None) and not self._fh.closed:
            self._fh.close()

    def __del__(self):
        self.close()

    # -- access
    def names(self) -> list[str]:
        return sorted(self.index)

    def read(self, name: str) -> bytes:
        segments = self.index[name]
        chunks = []
        for off, length, prefix in segments:
            if prefix:
                chunks.append(prefix)
            if length > 0:
                self._fh.seek(off)
                chunks.append(self._fh.read(length))
        return b"".join(chunks)

    def get(self, name: str) -> bytes | None:
        return self.read(name) if name in self.index else None

    def find(self, suffix: str) -> str | None:
        """Match by suffix, e.g. 'images/bg uni.jpg' or 'bg uni.jpg'."""
        suffix = suffix.replace("\\", "/").lstrip("/")
        for name in self.index:
            norm = name.replace("\\", "/")
            if norm == suffix or norm.endswith("/" + suffix):
                return name
        return None

    def extract(self, dest_dir: str, prefix: str = "") -> list[str]:
        import os
        written = []
        for name in self.names():
            if prefix and not name.replace("\\", "/").startswith(prefix):
                continue
            target = os.path.join(dest_dir, name.replace("\\", "/"))
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(self.read(name))
            written.append(name)
        return written


def write_archive(path: str, files: dict[str, bytes], version: str = "3.0") -> None:
    """Build an archive. Used by the tests, and by anyone packing a fan translation."""
    key = 0xDEADBEEF if version.startswith("3") else 0
    body = bytearray()
    entries: dict[str, list[tuple[int, int]]] = {}
    # header placeholder, filled once the index offset is known
    header_len = 34 if version in ("3.0", "3.2") else 24
    body.extend(b"\0" * header_len)
    for name in sorted(files):
        data = files[name]
        off = len(body)
        body.extend(data)
        entries[name] = [(off ^ key, len(data) ^ key)]
    index_off = len(body)
    body.extend(zlib.compress(pickle.dumps(entries, protocol=2)))
    if version == "3.0":
        header = b"RPA-3.0 %016x %08x\n" % (index_off, key)
    elif version == "3.2":
        header = b"RPA-3.2 %016x %08x\n" % (index_off, key)
    elif version == "2.0":
        header = b"RPA-2.0 %016x\n" % index_off
    else:
        header = b"RPA-1.0 %016x\n" % index_off
    header = header.ljust(header_len, b"\0")
    body[:header_len] = header[:header_len]
    with open(path, "wb") as fh:
        fh.write(bytes(body))


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        sys.exit("usage: rpa.py <archive.rpa> [--extract DIR]")
    ar = RpaArchive(sys.argv[1])
    print(f"{sys.argv[1]}: RPA-{ar.version}, {len(ar.index)} files")
    total = 0
    for name in ar.names():
        size = sum(len(pfx) + l for _o, l, pfx in ar.index[name])
        total += size
        print(f"  {size:9d}  {name}")
    print(f"  {total/1024:.1f} KB total")
    if "--extract" in sys.argv:
        dest = sys.argv[sys.argv.index("--extract") + 1]
        written = ar.extract(dest)
        print(f"extracted {len(written)} files to {dest}")
