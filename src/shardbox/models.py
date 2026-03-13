"""Data models and JSONL I/O helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterator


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


def read_json(src: Path) -> object:
    """Read a JSON file."""
    with open(src, "r", encoding="utf-8") as f:
        return json.load(f)
