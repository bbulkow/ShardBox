"""shardbox-reconcile: Update compression ratios from actual archive sizes and re-plan."""

import argparse
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

from shardbox.config import (
    DEFAULT_RATIO, DEFAULT_TARGET_SIZE, DISK_PLAN_FILENAME,
    INDEX_FILENAME, RATIO_TABLE_FILENAME, SEVEN_ZIP_CMD,
)
from shardbox.models import read_index_entries, read_json, write_json
from shardbox.pack import pack


def _get_archive_size(archive_path: Path) -> int:
    """Get the size of a .7z archive."""
    return archive_path.stat().st_size


def _get_original_sizes_by_ext(index_path: Path, dir_paths: list[str]) -> dict[str, int]:
    """Sum original file sizes by extension for the given directory paths."""
    by_ext: dict[str, int] = defaultdict(int)
    dir_set = set(dir_paths)

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        if len(parts) == 1:
            dir_key = ""
        else:
            dir_key = parts[0]

        # Check both first-level and second-level dir keys
        second_level_key = f"{parts[0]}/{parts[1]}" if len(parts) >= 3 else None

        if dir_key in dir_set or (second_level_key and second_level_key in dir_set):
            by_ext[entry.ext] += entry.size

    return dict(by_ext)


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-reconcile",
        description="Update compression ratios from actual archive sizes and re-plan",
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
    plan_path = output / DISK_PLAN_FILENAME

    for path, name in [(index_path, "index.jsonl"), (ratio_path, "ratio_table.json"), (plan_path, "disk_plan.json")]:
        if not path.exists():
            print(f"ERROR: {path} not found.", file=sys.stderr)
            sys.exit(1)

    old_ratio_table = read_json(ratio_path)
    plan = read_json(plan_path)

    # Collect actual compressed sizes from existing archives
    # and the original sizes by extension for each disk
    print("Analyzing completed archives...\n")

    # Aggregate: for each extension, total original bytes and total "share" of compressed bytes
    ext_original_total: dict[str, int] = defaultdict(int)
    ext_compressed_share: dict[str, float] = defaultdict(float)
    analyzed_disks = 0

    for disk in plan:
        disk_num = disk["disk_number"]
        archive_path = output / f"disk_{disk_num:04d}.7z"

        if not archive_path.exists():
            print(f"  Disk {disk_num}: archive not found, skipping")
            continue

        actual_size = _get_archive_size(archive_path)
        actual_gb = actual_size / 1024**3

        # Get original sizes by extension for this disk's paths
        orig_by_ext = _get_original_sizes_by_ext(index_path, disk["paths"])
        total_original = sum(orig_by_ext.values())

        if total_original == 0:
            continue

        analyzed_disks += 1
        overall_ratio = actual_size / total_original
        est_gb = disk["estimated_bytes"] / 1024**3

        print(f"  Disk {disk_num}: actual {actual_gb:.2f} GB, estimated {est_gb:.2f} GB, "
              f"overall ratio {overall_ratio:.4f}")

        # Distribute compressed bytes proportionally by extension's share of original
        # This gives us a per-extension estimate of compressed contribution
        for ext, orig_bytes in orig_by_ext.items():
            ext_original_total[ext] += orig_bytes
            # Proportional share of compressed output
            share = (orig_bytes / total_original) * actual_size
            ext_compressed_share[ext] += share

    if analyzed_disks == 0:
        print("\nNo completed archives found. Nothing to reconcile.")
        sys.exit(1)

    # Compute updated ratios
    new_ratio_table: dict[str, float] = {}
    print(f"\nUpdated compression ratios ({analyzed_disks} archives analyzed):\n")
    print(f"{'Extension':<12} {'Old Ratio':>10} {'New Ratio':>10} {'Change':>10}")
    print("-" * 44)

    for ext in sorted(set(list(ext_original_total.keys()) + [k for k in old_ratio_table if k != "_default"])):
        old = old_ratio_table.get(ext, old_ratio_table.get("_default", DEFAULT_RATIO))

        if ext in ext_original_total and ext_original_total[ext] > 0:
            new = ext_compressed_share[ext] / ext_original_total[ext]
            new = round(new, 4)
        else:
            new = old

        new_ratio_table[ext] = new
        change = new - old
        ext_label = ext if ext else "(none)"
        print(f"{ext_label:<12} {old:>10.4f} {new:>10.4f} {change:>+10.4f}")

    new_ratio_table["_default"] = DEFAULT_RATIO

    # Write updated ratio table
    write_json(ratio_path, new_ratio_table)
    print(f"\nWrote updated {ratio_path}")

    # Re-run packing with new ratios
    print(f"\nRe-running bin packing with updated ratios...")
    new_plan = pack(index_path, new_ratio_table, args.target_size)
    write_json(plan_path, new_plan)

    # Print new plan summary
    print(f"\nNew disk plan: {len(new_plan)} disks (was {len(plan)})\n")
    print(f"{'Disk':>6} {'Dirs':>6} {'Est. Size':>12}")
    print("-" * 28)
    for disk in new_plan:
        est_gb = disk["estimated_bytes"] / 1024**3
        print(f"{disk['disk_number']:>6} {len(disk['paths']):>6} {est_gb:>11.2f} GB")

    total_est = sum(d["estimated_bytes"] for d in new_plan)
    print("-" * 28)
    print(f"{'Total':<6} {'':>6} {total_est / 1024**3:>11.2f} GB")
    print(f"\nWrote updated {plan_path}")
    print(f"\nRun shardbox-archive to compress with the new plan.")


if __name__ == "__main__":
    main()
