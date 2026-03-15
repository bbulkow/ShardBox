"""Data models and JSONL I/O helpers."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterator

from config import SEVEN_ZIP_CMD


@dataclass
class FileEntry:
    """A single file in the source tree."""
    path: str   # relative path from source root, forward slashes
    size: int   # bytes
    ext: str    # lowercased extension including dot, or ""


@dataclass
class IndexHeader:
    """First line of index.jsonl."""
    source: str
    scanned_at: str
    total_files: int
    total_bytes: int


@dataclass
class TypeStats:
    """Aggregate stats for one file extension."""
    count: int
    total_bytes: int


@dataclass
class DiskPlan:
    """One disk's assignment in the packing plan."""
    disk_number: int
    paths: list[str]       # source-relative directory paths assigned to this disk
    estimated_bytes: int   # estimated compressed size


# --- JSONL I/O ---

def write_index(dest: Path, header: IndexHeader, entries: Iterator[FileEntry]) -> int:
    """Write index.jsonl. Returns the number of file entries written."""
    count = 0
    with open(dest, "w", encoding="utf-8") as f:
        header_dict = asdict(header)
        header_dict["_header"] = True
        f.write(json.dumps(header_dict, ensure_ascii=False) + "\n")
        for entry in entries:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
            count += 1
    return count


def read_index_header(index_path: Path) -> IndexHeader:
    """Read just the header from index.jsonl."""
    with open(index_path, "r", encoding="utf-8") as f:
        obj = json.loads(f.readline())
    obj.pop("_header", None)
    return IndexHeader(**obj)


def read_index_entries(index_path: Path) -> Iterator[FileEntry]:
    """Yield FileEntry objects from index.jsonl (skips the header line)."""
    with open(index_path, "r", encoding="utf-8") as f:
        first = True
        for line in f:
            if first:
                first = False
                continue
            line = line.strip()
            if line:
                obj = json.loads(line)
                yield FileEntry(**obj)


def write_json(dest: Path, data: object) -> None:
    """Write a JSON file with readable formatting."""
    with open(dest, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")


def fmt_bytes(n: int) -> str:
    """Format byte count in human-readable form."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} PB"


def read_json(src: Path) -> object:
    """Read a JSON file."""
    with open(src, "r", encoding="utf-8") as f:
        return json.load(f)


def list_archive_contents(archive_path: Path) -> list[dict]:
    """Run 7z l -slt on an archive and parse per-file Size and Packed Size.

    Returns a list of dicts: {"path": str, "size": int, "packed": int}.
    Directories are excluded. In solid archives (-ms=e), Packed Size is 0 for
    most files in a block and nonzero only at block boundaries; summing per
    extension still gives the correct total.
    """
    cmd = [SEVEN_ZIP_CMD, "l", "-slt", str(archive_path)]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise RuntimeError(f"7z l failed for {archive_path}: {result.stderr.strip()}")

    entries = []
    current: dict | None = None

    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith("Path = "):
            if current and "size" in current:
                entries.append(current)
            current = {"path": line[7:], "size": 0, "packed": 0}
        elif current is not None:
            if line.startswith("Size = "):
                try:
                    current["size"] = int(line[7:])
                except ValueError:
                    pass
            elif line.startswith("Packed Size = "):
                try:
                    current["packed"] = int(line[14:])
                except ValueError:
                    pass
            elif line.startswith("Folder = +"):
                current = None  # skip directories

    if current and "size" in current:
        entries.append(current)

    return entries
