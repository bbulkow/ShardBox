"""shardbox-pack: Bin-pack source directories into disk-sized bins."""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from shardbox.config import (
    DEFAULT_RATIO, DEFAULT_TARGET_SIZE,
    INDEX_FILENAME, RATIO_TABLE_FILENAME, DISK_PLAN_FILENAME,
)
from shardbox.models import read_index_entries, read_json, write_json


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
    # We gather stats at first-level directory granularity.
    # Files at the root (no directory) go under "".
    dir_stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        if len(parts) == 1:
            # File at source root
            dir_key = ""
        else:
            dir_key = parts[0]
        dir_stats[dir_key][entry.ext] += entry.size

    return dict(dir_stats)


def build_subdir_stats(index_path: Path, parent_dir: str) -> dict[str, dict[str, int]]:
    """Build stats for second-level subdirectories within a first-level directory."""
    subdir_stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        if len(parts) < 2 or parts[0] != parent_dir:
            continue
        if len(parts) == 2:
            # File directly in the first-level dir
            sub_key = parent_dir
        else:
            sub_key = f"{parts[0]}/{parts[1]}"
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


def pack(index_path: Path, ratio_table: dict, target_size: int) -> list[dict]:
    """Produce a disk plan. Returns list of DiskPlan dicts."""
    dir_stats = build_dir_stats(index_path)
    ratio_default = ratio_table.get("_default", DEFAULT_RATIO)

    # Compute estimated compressed size per first-level directory
    items: list[tuple[str, int]] = []
    oversized: list[str] = []

    for dir_path, ext_bytes in dir_stats.items():
        est = estimate_compressed_size(ext_bytes, ratio_table)
        if est > target_size:
            oversized.append(dir_path)
        else:
            items.append((dir_path, est))

    # Handle oversized directories: split into second-level subdirs
    for parent in oversized:
        subdir_stats = build_subdir_stats(index_path, parent)
        for sub_path, ext_bytes in subdir_stats.items():
            est = estimate_compressed_size(ext_bytes, ratio_table)
            if est > target_size:
                print(
                    f"WARNING: subdirectory {sub_path} estimated at {est / 1024**3:.1f} GB "
                    f"exceeds target {target_size / 1024**3:.1f} GB — it will get its own disk",
                    file=sys.stderr,
                )
            items.append((sub_path, est))

    # Bin pack
    bins = first_fit_decreasing(items, target_size)

    # Build plan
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


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-pack",
        description="Bin-pack source directories into disk-sized bins",
    )
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    parser.add_argument(
        "--target-size", type=int, default=DEFAULT_TARGET_SIZE,
        help=f"Target compressed size per disk in bytes (default: {DEFAULT_TARGET_SIZE / 1024**3:.0f} GB)",
    )
    args = parser.parse_args()

    output: Path = args.output.resolve()
    index_path = output / INDEX_FILENAME
    ratio_path = output / RATIO_TABLE_FILENAME

    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)
    if not ratio_path.exists():
        print(f"ERROR: {ratio_path} not found. Run shardbox-estimate first.", file=sys.stderr)
        sys.exit(1)

    ratio_table = read_json(ratio_path)
    plan = pack(index_path, ratio_table, args.target_size)

    # Write plan
    plan_path = output / DISK_PLAN_FILENAME
    write_json(plan_path, plan)

    # Print summary
    print(f"Disk plan: {len(plan)} disks\n")
    print(f"{'Disk':>6} {'Dirs':>6} {'Est. Size':>12}")
    print("-" * 28)
    for disk in plan:
        est_gb = disk["estimated_bytes"] / 1024**3
        print(f"{disk['disk_number']:>6} {len(disk['paths']):>6} {est_gb:>11.2f} GB")

    total_est = sum(d["estimated_bytes"] for d in plan)
    print("-" * 28)
    print(f"{'Total':<6} {'':>6} {total_est / 1024**3:>11.2f} GB")
    print(f"\nWrote {plan_path}")


if __name__ == "__main__":
    main()
