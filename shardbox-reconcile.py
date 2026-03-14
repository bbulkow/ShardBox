"""shardbox-reconcile: Update compression ratios from actual archive contents and re-plan."""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from config import (
    DEFAULT_RATIO, DEFAULT_TARGET_SIZE, DISK_PLAN_FILENAME,
    INDEX_FILENAME, RATIO_TABLE_FILENAME,
)
from models import list_archive_contents, read_json, write_json

# Import pack() from the pack script
from importlib import import_module
_pack_mod = import_module("shardbox-pack")
pack = _pack_mod.pack


def _ext_from_path(path: str) -> str:
    """Extract lowercased extension from a file path."""
    dot = path.rfind(".")
    if dot == -1:
        return ""
    # Handle paths with directory separators after the dot
    rest = path[dot:]
    if "/" in rest or "\\" in rest:
        return ""
    return rest.lower()


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-reconcile",
        description="Update compression ratios from actual archive contents and re-plan",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for plans, indexes, and output archives")
    parser.add_argument(
        "--target-size", type=int, default=DEFAULT_TARGET_SIZE,
        help=f"Target compressed size per disk in bytes (default: {DEFAULT_TARGET_SIZE / 1000**3:.0f} GB)",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Show what would change without writing any files",
    )
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    index_path = workspace / INDEX_FILENAME
    ratio_path = workspace / RATIO_TABLE_FILENAME
    plan_path = workspace / DISK_PLAN_FILENAME

    for path in [index_path, ratio_path, plan_path]:
        if not path.exists():
            print(f"ERROR: {path} not found.", file=sys.stderr)
            sys.exit(1)

    old_ratio_table = read_json(ratio_path)
    plan = read_json(plan_path)

    # Find all archives in workspace
    archives = sorted(workspace.glob("disk_*.7z"))
    if not archives:
        print("No archives found in workspace. Nothing to reconcile.")
        sys.exit(1)

    print(f"Found {len(archives)} archive(s). Listing contents of each (this may take a while)...\n")

    # Accumulate per-extension original and compressed bytes across ALL archives
    ext_original: dict[str, int] = defaultdict(int)
    ext_packed: dict[str, int] = defaultdict(int)

    # Build a lookup from disk number to plan entry for estimate comparison
    plan_by_num = {d["disk_number"]: d for d in plan}

    for archive_path in archives:
        # Extract disk number from filename
        stem = archive_path.stem  # e.g. "disk_0003"
        try:
            disk_num = int(stem.split("_")[1])
        except (IndexError, ValueError):
            print(f"  Skipping {archive_path.name} (unexpected name format)")
            continue

        actual_size = archive_path.stat().st_size
        actual_gb = actual_size / 1000**3

        plan_entry = plan_by_num.get(disk_num)
        if plan_entry:
            est_gb = plan_entry["estimated_bytes"] / 1000**3
            delta_pct = ((actual_size - plan_entry["estimated_bytes"]) / plan_entry["estimated_bytes"] * 100
                         if plan_entry["estimated_bytes"] > 0 else 0)
            est_str = f"estimated {est_gb:.2f} GB ({delta_pct:+.0f}%)"
        else:
            est_str = "no plan entry"

        print(f"  Disk {disk_num}: {actual_gb:.2f} GB actual, {est_str}")
        print(f"    Reading archive contents...")

        try:
            entries = list_archive_contents(archive_path)
        except RuntimeError as e:
            print(f"    WARNING: {e}", file=sys.stderr)
            continue

        # Skip the index.jsonl that we embed in each archive
        entries = [e for e in entries if e["path"] != INDEX_FILENAME]

        disk_original = 0
        disk_packed = 0
        for entry in entries:
            ext = _ext_from_path(entry["path"])
            ext_original[ext] += entry["size"]
            ext_packed[ext] += entry["packed"]
            disk_original += entry["size"]
            disk_packed += entry["packed"]

        print(f"    {len(entries)} files, {disk_original / 1000**3:.2f} GB original, "
              f"{disk_packed / 1000**3:.2f} GB packed")

    # Compute new per-extension ratios
    new_ratio_table: dict[str, float] = {}
    all_exts = sorted(set(list(ext_original.keys()) + [k for k in old_ratio_table if k != "_default"]))

    print(f"\n{'Extension':<12} {'Old Ratio':>10} {'New Ratio':>10} {'Change':>10} {'Original':>12} {'Packed':>12}")
    print("-" * 70)

    for ext in all_exts:
        old = old_ratio_table.get(ext, old_ratio_table.get("_default", DEFAULT_RATIO))

        if ext in ext_original and ext_original[ext] > 0 and ext_packed[ext] > 0:
            new = ext_packed[ext] / ext_original[ext]
            new = round(new, 4)
        else:
            new = old

        new_ratio_table[ext] = new
        change = new - old
        ext_label = ext if ext else "(none)"
        orig_mb = ext_original.get(ext, 0) / 1000**2
        packed_mb = ext_packed.get(ext, 0) / 1000**2
        print(f"{ext_label:<12} {old:>10.4f} {new:>10.4f} {change:>+10.4f} {orig_mb:>10.1f} MB {packed_mb:>10.1f} MB")

    new_ratio_table["_default"] = DEFAULT_RATIO

    total_orig = sum(ext_original.values())
    total_packed = sum(ext_packed.values())
    if total_orig > 0:
        overall = total_packed / total_orig
        print(f"\nOverall compression ratio: {overall:.4f} "
              f"({total_orig / 1000**3:.2f} GB -> {total_packed / 1000**3:.2f} GB)")

    if args.dry_run:
        print("\n--dry-run: no files written.")
        print("\nRe-running bin packing with updated ratios (preview)...")
        new_plan = pack(index_path, new_ratio_table, args.target_size)
        print(f"\nNew disk plan would have {len(new_plan)} disks (currently {len(plan)})\n")
        print(f"{'Disk':>6} {'Dirs':>6} {'Est. Size':>12}")
        print("-" * 28)
        for disk in new_plan:
            est_gb = disk["estimated_bytes"] / 1000**3
            print(f"{disk['disk_number']:>6} {len(disk['paths']):>6} {est_gb:>11.2f} GB")
        total_est = sum(d["estimated_bytes"] for d in new_plan)
        print("-" * 28)
        print(f"{'Total':<6} {'':>6} {total_est / 1000**3:>11.2f} GB")
        return

    write_json(ratio_path, new_ratio_table)
    print(f"\nWrote updated {ratio_path}")

    print(f"\nRe-running bin packing with updated ratios...")
    new_plan = pack(index_path, new_ratio_table, args.target_size)
    write_json(plan_path, new_plan)

    print(f"\nNew disk plan: {len(new_plan)} disks (was {len(plan)})\n")
    print(f"{'Disk':>6} {'Dirs':>6} {'Est. Size':>12}")
    print("-" * 28)
    for disk in new_plan:
        est_gb = disk["estimated_bytes"] / 1000**3
        print(f"{disk['disk_number']:>6} {len(disk['paths']):>6} {est_gb:>11.2f} GB")

    total_est = sum(d["estimated_bytes"] for d in new_plan)
    print("-" * 28)
    print(f"{'Total':<6} {'':>6} {total_est / 1000**3:>11.2f} GB")
    print(f"\nWrote updated {plan_path}")
    print(f"\nRun shardbox-archive to compress with the new plan.")


if __name__ == "__main__":
    main()
