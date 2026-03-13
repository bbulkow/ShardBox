"""shardbox-archive: Compress each disk's files into standalone .7z archives."""

import argparse
import subprocess
import sys
from pathlib import Path

from config import (
    DEFAULT_HARD_LIMIT, DISK_PLAN_FILENAME, INDEX_FILENAME,
    SEVEN_ZIP_CMD, SEVEN_ZIP_ARGS,
)
from models import read_json


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-archive",
        description="Compress each disk plan entry into a standalone .7z archive",
    )
    parser.add_argument("--source", required=True, type=Path,
                        help="Original data directory (the files to compress)")
    parser.add_argument("--output", required=True, type=Path,
                        help="Working directory (reads disk_plan.json + index.jsonl, writes .7z archives)")
    parser.add_argument(
        "--hard-limit", type=int, default=DEFAULT_HARD_LIMIT,
        help=f"Maximum archive size in bytes (default: {DEFAULT_HARD_LIMIT / 1000**3:.0f} GB)",
    )
    args = parser.parse_args()

    source: Path = args.source.resolve()
    output: Path = args.output.resolve()
    hard_limit: int = args.hard_limit

    plan_path = output / DISK_PLAN_FILENAME
    index_path = output / INDEX_FILENAME

    if not plan_path.exists():
        print(f"ERROR: {plan_path} not found. Run shardbox-pack first.", file=sys.stderr)
        sys.exit(1)
    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    plan = read_json(plan_path)

    # Delete all existing .7z files in output (fresh run)
    existing = list(output.glob("*.7z"))
    if existing:
        print(f"Removing {len(existing)} existing .7z file(s)...")
        for f in existing:
            f.unlink()

    failed = []
    succeeded = []

    for disk in plan:
        disk_num = disk["disk_number"]
        paths = disk["paths"]
        archive_name = f"disk_{disk_num:04d}.7z"
        archive_path = output / archive_name

        print(f"\n--- Disk {disk_num}: {archive_name} ({len(paths)} directories) ---")

        # Build relative paths so archives store paths relative to source root.
        # Running 7z with cwd=source ensures "Photos/img.jpg" not "D:\takeout\Photos\img.jpg".
        # Extracting all archives into one directory reconstructs the original tree.
        rel_paths = []
        for p in paths:
            if p == "":
                # Root-level loose files — add each one by name
                for child in source.iterdir():
                    if child.is_file():
                        rel_paths.append(child.name)
            else:
                full = source / p
                if full.exists():
                    rel_paths.append(p)
                else:
                    print(f"  WARNING: path does not exist: {full}", file=sys.stderr)

        if not rel_paths:
            print(f"  WARNING: no valid paths for disk {disk_num}, skipping")
            continue

        # Compress source files with cwd=source so paths are stored relative to source root
        cmd = [SEVEN_ZIP_CMD, "a"] + SEVEN_ZIP_ARGS + [str(archive_path)]
        cmd.extend(rel_paths)

        print(f"  Compressing {len(rel_paths)} paths...")
        result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, cwd=str(source))

        if result.returncode != 0:
            print(f"  ERROR: 7z failed:\n{result.stderr}", file=sys.stderr)
            failed.append({"disk": disk_num, "error": "7z returned non-zero"})
            continue

        # Add master index at archive root — run from output dir so it's stored as "index.jsonl"
        idx_cmd = [SEVEN_ZIP_CMD, "a", str(archive_path), INDEX_FILENAME]
        idx_result = subprocess.run(idx_cmd, capture_output=True, text=True, cwd=str(output))
        if idx_result.returncode != 0:
            print(f"  WARNING: failed to add index to archive: {idx_result.stderr.strip()}", file=sys.stderr)

        actual_size = archive_path.stat().st_size
        actual_gb = actual_size / 1000**3
        est_gb = disk["estimated_bytes"] / 1000**3

        if actual_size > hard_limit:
            limit_gb = hard_limit / 1000**3
            print(f"  FAILED: {actual_gb:.2f} GB exceeds hard limit of {limit_gb:.2f} GB")
            print(f"  Estimated was {est_gb:.2f} GB")
            print(f"  Paths: {paths}")
            failed.append({
                "disk": disk_num,
                "actual_bytes": actual_size,
                "estimated_bytes": disk["estimated_bytes"],
                "paths": paths,
                "error": "over hard limit",
            })
        else:
            print(f"  OK: {actual_gb:.2f} GB (estimated {est_gb:.2f} GB)")
            succeeded.append({"disk": disk_num, "actual_bytes": actual_size})

    print(f"\n{'=' * 50}")
    print(f"Completed: {len(succeeded)} disks OK, {len(failed)} failed")

    if failed:
        print(f"\nFAILED DISKS:")
        for f in failed:
            if "actual_bytes" in f:
                print(f"  Disk {f['disk']}: {f['actual_bytes'] / 1000**3:.2f} GB — {f['error']}")
            else:
                print(f"  Disk {f['disk']}: {f['error']}")
        print("\nRun shardbox-reconcile to update estimates, then shardbox-archive again.")
        sys.exit(1)

    print("\nAll archives created successfully.")


if __name__ == "__main__":
    main()
