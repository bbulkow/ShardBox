"""shardbox-pack: Bin-pack source directories into disk-sized bins."""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from config import (
    DEFAULT_RATIO, DEFAULT_TARGET_SIZE,
    INDEX_FILENAME, RATIO_TABLE_FILENAME, SEED_RATIO_TABLE,
)
from models import (
    disk_map_from_plan, load_ratio_table, read_index_entries, read_index_header,
    resolve_disk, write_index,
)


def estimate_compressed_size(total_bytes_by_ext: dict[str, int], ratio_table: dict) -> int:
    """Estimate compressed size given bytes-per-extension and a ratio table."""
    default = ratio_table.get("_default", DEFAULT_RATIO)
    total = 0
    for ext, nbytes in total_bytes_by_ext.items():
        ratio = ratio_table.get(ext, default)
        total += int(nbytes * ratio)
    return total


def build_dir_stats(index_path: Path) -> dict[str, dict[str, int]]:
    """Build per-directory stats: {dir_path: {ext: total_bytes}}."""
    dir_stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        if len(parts) == 1:
            dir_key = ""
        else:
            dir_key = parts[0]
        dir_stats[dir_key][entry.ext] += entry.size

    return dict(dir_stats)


def build_subdir_stats(index_path: Path, parent_dir: str) -> dict[str, dict[str, int]]:
    """Build stats for immediate children of parent_dir.

    Files directly in parent_dir are grouped under parent_dir itself.
    Subdirectories get their own key: "parent_dir/child".
    """
    subdir_stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    prefix_parts = parent_dir.split("/") if parent_dir else []
    depth = len(prefix_parts)

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        # Must be under parent_dir
        if parts[:depth] != prefix_parts:
            continue
        if len(parts) <= depth:
            continue
        if len(parts) == depth + 1:
            # File directly in parent_dir — group under parent_dir
            sub_key = parent_dir
        else:
            # File in a subdirectory — group by next level
            sub_key = "/".join(parts[:depth + 1])
        subdir_stats[sub_key][entry.ext] += entry.size

    return dict(subdir_stats)


def first_fit_decreasing(items: list[tuple[str, int]], bin_capacity: int) -> list[list[tuple[str, int]]]:
    """First Fit Decreasing bin packing. Returns list of bins, each a list of (name, size)."""
    sorted_items = sorted(items, key=lambda x: x[1], reverse=True)
    bins: list[list[tuple[str, int]]] = []
    bin_remaining: list[int] = []

    for name, size in sorted_items:
        placed = False
        for i in range(len(bins)):
            if bin_remaining[i] >= size:
                bins[i].append((name, size))
                bin_remaining[i] -= size
                placed = True
                break
        if not placed:
            bins.append([(name, size)])
            bin_remaining.append(bin_capacity - size)

    return bins


def _list_files_in_dir(index_path: Path, dir_path: str) -> list[tuple[str, int, str]]:
    """List individual files directly in dir_path. Returns [(file_path, size, ext), ...]."""
    prefix_parts = dir_path.split("/") if dir_path else []
    depth = len(prefix_parts)
    files = []

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        if parts[:depth] != prefix_parts:
            continue
        if len(parts) == depth + 1:
            # File directly in this directory
            files.append((entry.path, entry.size, entry.ext))

    return files


def _split_by_files(
    index_path: Path, dir_path: str, est: int,
    ratio_table: dict, target_size: int,
    items: list[tuple[str, int]],
):
    """Split a flat directory by individual files."""
    files = _list_files_in_dir(index_path, dir_path)
    default = ratio_table.get("_default", DEFAULT_RATIO)

    file_items = []
    for fpath, size, ext in files:
        ratio = ratio_table.get(ext, default)
        file_items.append((fpath, int(size * ratio)))

    if not file_items:
        # Shouldn't happen, but just in case
        items.append((dir_path, est))
        return

    print(
        f"  Splitting {dir_path or '(root)'} ({est / 1000**3:.1f} GB) "
        f"by {len(file_items)} individual files",
    )
    items.extend(file_items)


def _split_recursive(
    index_path: Path, dir_path: str, est: int,
    ratio_table: dict, target_size: int,
    items: list[tuple[str, int]],
):
    """Recursively split a directory until all pieces fit within target_size."""
    subdir_stats = build_subdir_stats(index_path, dir_path)

    if len(subdir_stats) <= 1:
        # Can't split by subdirectories — try splitting by individual files
        _split_by_files(index_path, dir_path, est, ratio_table, target_size, items)
        return

    print(
        f"  Splitting {dir_path or '(root)'} ({est / 1000**3:.1f} GB) "
        f"into {len(subdir_stats)} subdirectories",
    )

    for sub_path, ext_bytes in subdir_stats.items():
        sub_est = estimate_compressed_size(ext_bytes, ratio_table)
        if sub_est > target_size:
            _split_recursive(index_path, sub_path, sub_est, ratio_table, target_size, items)
        else:
            items.append((sub_path, sub_est))


def pack(index_path: Path, ratio_table: dict, target_size: int) -> list[dict]:
    """Produce a disk plan. Returns list of DiskPlan dicts."""
    dir_stats = build_dir_stats(index_path)

    items: list[tuple[str, int]] = []

    for dir_path, ext_bytes in dir_stats.items():
        est = estimate_compressed_size(ext_bytes, ratio_table)
        if est > target_size:
            _split_recursive(index_path, dir_path, est, ratio_table, target_size, items)
        else:
            items.append((dir_path, est))

    bins = first_fit_decreasing(items, target_size)

    plan = []
    for i, bin_items in enumerate(bins, 1):
        paths = [name for name, _ in bin_items]
        estimated = sum(size for _, size in bin_items)
        plan.append({
            "disk_number": i,
            "paths": paths,
            "estimated_bytes": estimated,
        })

    return plan


def write_disks_into_index(index_path: Path, plan: list[dict]) -> int:
    """Stamp each index entry with its disc number from the plan, in place.

    The index becomes the single source of truth for where every file lives.
    Returns the number of files that could not be mapped to a disc.
    """
    prefix_to_disk = disk_map_from_plan(plan)
    header = read_index_header(index_path)
    # Materialize first — we're rewriting the same file we're reading.
    entries = list(read_index_entries(index_path))
    unmapped = 0
    for e in entries:
        e.disk = resolve_disk(e.path, prefix_to_disk)
        if e.disk is None:
            unmapped += 1
    write_index(index_path, header, iter(entries))
    return unmapped


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-pack",
        description="Bin-pack source directories into disk-sized bins",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for plans, indexes, and output archives")
    parser.add_argument(
        "--target-size", type=int, default=DEFAULT_TARGET_SIZE,
        help=f"Target compressed size per disk in bytes (default: {DEFAULT_TARGET_SIZE / 1000**3:.0f} GB)",
    )
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    index_path = workspace / INDEX_FILENAME
    ratio_path = workspace / RATIO_TABLE_FILENAME

    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    # Compression ratios: prefer the workspace's own table, then the checked-in
    # seed, then built-in defaults — so estimate is optional.
    ratio_table, ratio_src = load_ratio_table(ratio_path, SEED_RATIO_TABLE)
    print(f"Compression ratios from: {ratio_src}")
    if ratio_src == "built-in defaults":
        print(f"  (no ratio table found; using {DEFAULT_RATIO} for every extension. "
              f"Run shardbox-estimate for better packing.)")

    plan = pack(index_path, ratio_table, args.target_size)

    # Stamp disc numbers into the index — the single source of truth.
    unmapped = write_disks_into_index(index_path, plan)

    print(f"Disk plan: {len(plan)} disks\n")
    print(f"{'Disk':>6} {'Dirs':>6} {'Est. Size':>12}")
    print("-" * 28)
    for disk in plan:
        est_gb = disk["estimated_bytes"] / 1000**3
        print(f"{disk['disk_number']:>6} {len(disk['paths']):>6} {est_gb:>11.2f} GB")

    total_est = sum(d["estimated_bytes"] for d in plan)
    print("-" * 28)
    print(f"{'Total':<6} {'':>6} {total_est / 1000**3:>11.2f} GB")
    if unmapped:
        print(f"\nWARNING: {unmapped} file(s) could not be assigned to a disc.")
    print(f"\nStamped disc numbers into {index_path}")


if __name__ == "__main__":
    main()
