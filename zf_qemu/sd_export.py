"""Read-only DCIM capture listing/export for the Zf virtual SD cards.

Adapted from WonderLantern/Z50II-QEMU tools/sd_export.py
(SPDX-License-Identifier: GPL-2.0-or-later). The FAT32 walker only reads
the active table and never modifies the card image. qcow2 overlays are
converted to a temporary raw copy with the configured qemu-img.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import tempfile

MEDIA = re.compile(r".*\.(?:JPG|NEF|MOV|MP4|HIF|HEIC)$", re.IGNORECASE | re.ASCII)
RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³])", re.IGNORECASE)
FAT32_PARTITIONS = {0x0B, 0x0C, 0x1B, 0x1C}
MAX_READ_BYTES = 512 * 1024 * 1024
MAX_EXPORT_BYTES = 2 * 1024 ** 3


def u16(data, offset):
    return struct.unpack_from("<H", data, offset)[0]


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def safe_name(name):
    if (not name or name[-1] in " ." or any(ch in '<>:"/\\|?*' or ord(ch) < 32 for ch in name)
            or RESERVED.fullmatch(name.split(".")[0].rstrip())):
        raise ValueError(f"unsafe FAT name: {name!r}")
    return name


def check_relative(relative):
    """Return a canonical DCIM-relative path or raise ValueError."""
    if not isinstance(relative, str) or not relative:
        raise ValueError("missing card path")
    normalized = relative.replace("\\", "/")
    parts = PurePosixPath(normalized).parts
    if (not parts or any(part in ("", ".", "..") or "/" in part or "\\" in part or "\x00" in part
                         for part in parts)
            or parts[0].casefold() != "dcim"):
        raise ValueError("unsafe or non-DCIM card path")
    for part in parts:
        safe_name(part)
    return "/".join(parts)


def long_name(slots, short):
    """Use a long name only when its slots belong to this short entry."""
    checksum = 0
    for byte in short:
        checksum = (((checksum & 1) << 7) + (checksum >> 1) + byte) & 255
    count = len(slots)
    if not 1 <= count <= 20 or slots[0][0] != count | 0x40:
        return None
    for index, slot in enumerate(reversed(slots), 1):
        expected = index | (0x40 if index == count else 0)
        if slot[0] != expected or slot[12] or slot[13] != checksum or u16(slot, 26):
            return None
    encoded = b"".join(slot[1:11] + slot[14:26] + slot[28:32] for slot in reversed(slots))
    units = struct.unpack(f"<{len(encoded) // 2}H", encoded)
    if 0 in units:
        end = units.index(0)
        if not all(unit == 0xFFFF for unit in units[end + 1:]):
            return None
        encoded = encoded[:end * 2]
    if not 0 < len(encoded) <= 510:
        return None
    try:
        return encoded.decode("utf-16-le")
    except UnicodeDecodeError:
        return None


@dataclass(frozen=True)
class Entry:
    name: str
    cluster: int
    size: int
    directory: bool


class Fat32:
    def __init__(self, stream):
        self.stream = stream
        image_size = stream.seek(0, os.SEEK_END)
        sector = self.read(0, 512)
        self.start = 0
        limit = image_size
        if not self.is_boot_sector(sector):
            if sector[510:512] != b"\x55\xaa":
                raise ValueError("missing FAT32 boot sector or MBR")
            partitions = []
            for index in range(446, 510, 16):
                if sector[index + 4] in FAT32_PARTITIONS:
                    partitions.append((u32(sector, index + 8), u32(sector, index + 12)))
            if len(partitions) != 1:
                raise ValueError("expected one FAT32 primary partition in MBR")
            lba, length = partitions[0]
            self.start, limit = lba * 512, (lba + length) * 512
            if not lba or not length or limit > image_size:
                raise ValueError("FAT32 partition lies outside the image")
            sector = self.read(self.start, 512)
            if not self.is_boot_sector(sector):
                raise ValueError("invalid FAT32 partition boot sector")

        sector_bytes, sectors_per_cluster = u16(sector, 11), sector[13]
        reserved, fats, fat_sectors = u16(sector, 14), sector[16], u32(sector, 36)
        total_sectors = u32(sector, 32)
        metadata = reserved + fats * fat_sectors
        if (not reserved or not fats or total_sectors <= metadata
                or self.start + total_sectors * sector_bytes > limit):
            raise ValueError("invalid FAT32 volume bounds")
        self.cluster_bytes = sector_bytes * sectors_per_cluster
        self.last_cluster = 1 + (total_sectors - metadata) // sectors_per_cluster
        if self.last_cluster >= 0x0FFFFFF0 or (self.last_cluster + 1) * 4 > fat_sectors * sector_bytes:
            raise ValueError("FAT32 table cannot describe the data area")
        flags = u16(sector, 40)
        active_fat = flags & 15 if flags & 0x80 else 0
        if active_fat >= fats:
            raise ValueError("FAT32 active table index is invalid")
        self.fat = self.start + (reserved + active_fat * fat_sectors) * sector_bytes
        self.data = self.start + metadata * sector_bytes
        self.root = u32(sector, 44) & 0x0FFFFFFF

    @staticmethod
    def is_boot_sector(sector):
        return (sector[0] in (0xE9, 0xEB) and sector[510:512] == b"\x55\xaa"
                and u16(sector, 11) in (512, 1024, 2048, 4096)
                and sector[13] in (1, 2, 4, 8, 16, 32, 64, 128)
                and not u16(sector, 17) and not u16(sector, 19) and not u16(sector, 22)
                and u32(sector, 36) > 0 and not u16(sector, 42))

    def read(self, offset, size):
        self.stream.seek(offset)
        data = self.stream.read(size)
        if len(data) != size:
            raise ValueError("truncated SD image")
        return data

    def chain(self, cluster):
        seen = set()
        while True:
            if not 2 <= cluster <= self.last_cluster or cluster in seen:
                raise ValueError(f"invalid or cyclic FAT32 cluster chain at {cluster:#x}")
            seen.add(cluster)
            yield cluster
            cluster = u32(self.read(self.fat + cluster * 4, 4), 0) & 0x0FFFFFFF
            if cluster >= 0x0FFFFFF8:
                break

    def read_cluster(self, cluster, size):
        return self.read(self.data + (cluster - 2) * self.cluster_bytes, size)

    def entries(self, start):
        slots = []
        for cluster in self.chain(start):
            data = self.read_cluster(cluster, self.cluster_bytes)
            for offset in range(0, len(data), 32):
                entry = data[offset:offset + 32]
                first, attrs = entry[0], entry[11]
                if first == 0:
                    return
                if first == 0xE5:
                    slots.clear()
                    continue
                if attrs == 0x0F:
                    if first & 0x40 or len(slots) >= 20:
                        slots.clear()
                    slots.append(entry)
                    continue
                if not attrs & 8:
                    short = entry[:11]
                    base = short[:8].rstrip(b" ")
                    if base not in (b".", b".."):
                        if base.startswith(b"\x05"):
                            base = b"\xe5" + base[1:]
                        ext = short[8:].rstrip(b" ")
                        name = long_name(slots, short)
                        if name is None:
                            if entry[12] & 8:
                                base = base.lower()
                            if entry[12] & 16:
                                ext = ext.lower()
                            name = (base + (b"." + ext if ext else b"")).decode("cp437")
                        cluster = ((u16(entry, 20) << 16) | u16(entry, 26)) & 0x0FFFFFFF
                        yield Entry(name, cluster, u32(entry, 28), bool(attrs & 16))
                slots.clear()

    def captures(self):
        roots = [entry for entry in self.entries(self.root)
                 if entry.directory and entry.name.casefold() == "dcim"]
        if not roots:
            return
        if len(roots) != 1:
            raise ValueError("multiple DCIM directory entries")
        pending = [(PurePosixPath("DCIM"), roots[0].cluster)]
        seen = {self.root}
        names = {"dcim"}
        while pending:
            parent, cluster = pending.pop()
            if cluster in seen:
                raise ValueError("reused or cyclic FAT32 directory")
            seen.add(cluster)
            for entry in self.entries(cluster):
                if not entry.directory and not MEDIA.fullmatch(entry.name):
                    continue
                path = parent / safe_name(entry.name)
                key = path.as_posix().casefold()
                if key in names:
                    raise ValueError(f"duplicate FAT32 path: {path}")
                names.add(key)
                if entry.directory:
                    pending.append((path, entry.cluster))
                else:
                    yield path, entry

    def payload(self, entry):
        remaining = entry.size
        if not remaining and not entry.cluster:
            return
        for cluster in self.chain(entry.cluster):
            if not remaining:
                raise ValueError("file cluster chain exceeds declared size")
            size = min(remaining, self.cluster_bytes)
            yield self.read_cluster(cluster, size)
            remaining -= size
        if remaining:
            raise ValueError("file cluster chain ends before declared size")


@contextmanager
def open_image(image, qemu_img="qemu-img"):
    image = Path(image).resolve(strict=True)
    if not image.is_file():
        raise ValueError("expected a regular virtual SD image file")
    with image.open("rb") as stream:
        qcow2 = stream.read(4) == b"QFI\xfb"
        if not qcow2:
            if image.suffix.lower() == ".qcow2":
                raise ValueError("missing qcow2 image signature")
            yield stream
            return
    with tempfile.TemporaryDirectory(prefix="zf-sd-export-") as directory:
        raw = Path(directory) / "card.img"
        try:
            result = subprocess.run(
                [str(qemu_img), "convert", "-f", "qcow2", "-O", "raw", str(image), str(raw)],
                capture_output=True, text=True, errors="replace",
            )
        except FileNotFoundError as exc:
            raise ValueError("qcow2 requires qemu-img on PATH or qemu-img configuration") from exc
        if result.returncode:
            raise ValueError(f"qemu-img convert failed ({result.returncode}): {result.stderr.strip()}")
        with raw.open("rb") as stream:
            yield stream


def list_captures(image, qemu_img="qemu-img"):
    with open_image(image, qemu_img) as stream:
        volume = Fat32(stream)
        rows = [{"path": path.as_posix(), "size": entry.size, "kind": file_kind(path)}
                for path, entry in sorted(volume.captures())]
    return classify_captures(rows)


def read_capture(image, relative, qemu_img="qemu-img"):
    checked = check_relative(relative)
    with open_image(image, qemu_img) as stream:
        volume = Fat32(stream)
        for path, entry in volume.captures():
            if path.as_posix().casefold() != checked.casefold():
                continue
            if entry.size > MAX_READ_BYTES:
                raise ValueError("card file exceeds the in-memory download limit")
            chunks = []
            total = 0
            for chunk in volume.payload(entry):
                total += len(chunk)
                if total > MAX_READ_BYTES:
                    raise ValueError("card file exceeds the in-memory download limit")
                chunks.append(chunk)
            if total != entry.size:
                raise ValueError("card file size mismatch")
            return path.name, b"".join(chunks)
    raise ValueError("unknown card file")


def file_kind(name):
    """Classify a DCIM capture by suffix (jpg/nef/mov/mp4/hif/heic/other)."""
    suffix = PurePosixPath(str(name)).suffix.lower()
    return {".jpg": "jpg", ".jpeg": "jpg", ".nef": "nef", ".mov": "mov",
            ".mp4": "mp4", ".hif": "hif", ".heic": "heic"}.get(suffix, "other")


def classify_captures(rows):
    """Add kind and JPEG/NEF pairing flags without changing the input rows."""
    rows = [dict(row) for row in rows]
    for row in rows:
        row.setdefault("kind", file_kind(row["path"]))
    stems = {}
    for row in rows:
        stems.setdefault(row["path"].rsplit(".", 1)[0].casefold(), set()).add(row["kind"])
    for row in rows:
        pair = {"jpg", "nef"} <= stems[row["path"].rsplit(".", 1)[0].casefold()]
        row["paired"] = bool(row["kind"] in ("jpg", "nef") and pair)
    return rows


def export(image, output=None, qemu_img="qemu-img"):
    target = Path(output).absolute() if output is not None else None
    files = []
    total_all = 0
    with open_image(image, qemu_img) as stream:
        volume = Fat32(stream)
        for path, entry in sorted(volume.captures()):
            digest = hashlib.sha256()
            total = 0
            destination = None
            if target is not None:
                destination = target.joinpath(*path.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination = destination.open("xb")
            try:
                for chunk in volume.payload(entry):
                    digest.update(chunk)
                    total += len(chunk)
                    total_all += len(chunk)
                    if total > entry.size or total_all > MAX_EXPORT_BYTES:
                        raise ValueError("card export exceeds size limit")
                    if destination is not None:
                        destination.write(chunk)
            finally:
                if destination is not None:
                    destination.close()
            if total != entry.size:
                raise ValueError("card file size mismatch")
            files.append({"path": path.as_posix(), "size": entry.size,
                          "sha256": digest.hexdigest(), "kind": file_kind(path)})
    files = classify_captures(files)
    return {"files": files,
            "jpg_count": sum(row["kind"] == "jpg" for row in files),
            "nef_count": sum(row["kind"] == "nef" for row in files),
            "mov_count": sum(row["kind"] == "mov" for row in files),
            "mp4_count": sum(row["kind"] == "mp4" for row in files),
            "hif_count": sum(row["kind"] in ("hif", "heic") for row in files),
            "other_count": sum(row["kind"] == "other" for row in files),
            "paired_count": sum(bool(row["paired"]) for row in files),
            "total_bytes": sum(row["size"] for row in files)}
