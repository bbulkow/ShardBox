"""Data models and JSONL I/O helpers."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Iterator

from config import DEFAULT_RATIO, SEVEN_ZIP_CMD


@dataclass
class FileEntry:
    """A single file in the source tree.

    `disk` is the disc number this file is archived on. It is None after `scan`
    (before packing decides) and an int after `pack` assigns it. The index is
    the single source of truth for where every file lives — no separate plan.
    """
    path: str   # relative path from source root, forward slashes
    size: int   # bytes
    ext: str    # lowercased extension including dot, or ""
    disk: int | None = None  # disc number, filled in by pack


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


# --- Ratio table (per-extension compression ratios) ---

def merge_ratio_tables(base: dict, new: dict) -> dict:
    """Overlay `new` ratios onto `base` and return a fresh dict.

    `new` wins per extension; extensions only in `base` are kept, so the table
    accumulates coverage across runs rather than losing what it already knew.
    """
    merged = dict(base)
    merged.update(new)
    merged.setdefault("_default", DEFAULT_RATIO)
    return merged


def load_ratio_table(workspace_ratio: Path, seed: Path | None = None) -> tuple[dict, str]:
    """Load compression ratios, preferring the workspace copy, then the seed.

    Returns (table, source_description). Falls back to built-in defaults (an
    empty table that resolves every extension to DEFAULT_RATIO) so callers never
    need to require a ratio table to exist.
    """
    if workspace_ratio.exists():
        return read_json(workspace_ratio), str(workspace_ratio)
    if seed is not None and seed.exists():
        return read_json(seed), f"{seed} (seed)"
    return {"_default": DEFAULT_RATIO}, "built-in defaults"


# --- Disk assignment (path -> disc number) ---

def disk_map_from_plan(plan: list[dict]) -> dict[str, int]:
    """Build a {path_prefix: disk_number} map from a bin-packing plan.

    Plan entries look like {"disk_number": int, "paths": [str, ...]}, where each
    path is a directory (or, for a split directory, an individual file).
    """
    mapping: dict[str, int] = {}
    for disk in plan:
        for p in disk["paths"]:
            mapping[p] = disk["disk_number"]
    return mapping


def resolve_disk(path: str, prefix_to_disk: dict[str, int]) -> int | None:
    """Find the disc for a file by longest-prefix match (full path first).

    Checking the full path first handles split-by-file plan entries where the
    plan key is the file itself; shorter prefixes handle the normal
    directory-level assignment. Root-level loose files match the "" prefix.
    """
    parts = path.split("/")
    for depth in range(len(parts), 0, -1):
        prefix = "/".join(parts[:depth])
        if prefix in prefix_to_disk:
            return prefix_to_disk[prefix]
    if "" in prefix_to_disk:
        return prefix_to_disk[""]
    return None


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
