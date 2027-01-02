"""Unit tests for the WebUI scanout-live reader (no QEMU required)."""
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from zf_qemu import gui_server


def make_live(path, seq=2, width=2, height=2, pixels=None, note=b"", capacity=1024 * 1024):
    header = bytearray(4096)
    header[:8] = gui_server.LIVE_MAGIC
    struct.pack_into("<IIQIIQq200s", header, 8, 4096, capacity, seq, width, height, 5, 123, note)
    path.write_bytes(bytes(header) + (pixels or b""))


def decode_png(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    idat = bytearray()
    ihdr = None
    while pos < len(png):
        length = struct.unpack(">I", png[pos:pos + 4])[0]
        kind = png[pos + 4:pos + 8]
        payload = png[pos + 8:pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", payload)
        elif kind == b"IDAT":
            idat.extend(payload)
        elif kind == b"IEND":
            break
    return ihdr, zlib.decompress(bytes(idat))


class LiveFrameTests(unittest.TestCase):
    def test_even_frame_converts_bgr_to_rgb_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.lcd"
            # 2x2 pixels stored as little-endian 0x00RRGGBB: bytes B,G,R,0.
            pixels = bytes([0, 0, 255, 0]) * 4
            make_live(path, seq=2, pixels=pixels)
            png, meta = gui_server.live_read(path)
            self.assertEqual(meta["seq"], 2)
            self.assertEqual(meta["note"], "")
            ihdr, raw = decode_png(png)
            self.assertEqual(ihdr[:2], (2, 2))
            self.assertEqual(ihdr[2], 8)
            self.assertEqual(ihdr[3], 2)  # RGB
            rows = [raw[i:i + 7] for i in range(0, len(raw), 7)]
            for row in rows:
                self.assertEqual(row, b"\x00\xff\x00\x00\xff\x00\x00")

    def test_odd_sequence_is_unstable(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.lcd"
            make_live(path, seq=3, pixels=b"\x00" * 16)
            png, meta = gui_server.live_read(path)
            self.assertEqual(png, b"")
            self.assertTrue(meta.get("unstable"))

    def test_note_returns_blank_png_with_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.evf"
            make_live(path, seq=4, note=b"inactive output")
            png, meta = gui_server.live_read(path)
            self.assertEqual(meta["note"], "inactive output")
            ihdr, raw = decode_png(png)
            self.assertEqual(ihdr[:2], (2, 2))
            self.assertEqual(set(raw), {0})

    def test_bad_magic_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.lcd"
            header = bytearray(4096)
            header[:8] = b"BADMAGIC"
            path.write_bytes(bytes(header) + b"\x00" * 16)
            png, meta = gui_server.live_read(path)
            self.assertEqual(png, b"")
            self.assertIn("not a Z63LIVE1 file", meta.get("error", ""))

    def test_zero_size_header_returns_empty_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.lcd"
            make_live(path, seq=0, width=0, height=0)
            png, meta = gui_server.live_read(path)
            self.assertEqual(png, b"")
            self.assertEqual((meta["width"], meta["height"], meta["seq"]), (0, 0, 0))
            self.assertNotIn("unstable", meta)


if __name__ == "__main__":
    unittest.main()
