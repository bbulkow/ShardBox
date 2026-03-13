"""shardbox-archive: Compress each disk's files into standalone .7z archives."""

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from shardbox.config import (
    DEFAULT_HARD_LIMIT, DISK_PLAN_FILENAME, INDEX_FILENAME,
    SEVEN_ZIP_CMD, SEVEN_ZIP_ARGS,
)
from shardbox.models import read_json


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-archive",
        description="Compress each disk plan entry into a standalone .7z archive",
    )
    parser.add_argument("--source", required=True, type=Path, help="Source directory")
    parser.add_argument("--output", required=True, type=Path, help="Output directory")
    parser.add_argument(
        "--hard-limit", type=int, default=DEFAULT_HARD_LIMIT,
        help=f"Maximum archive size in bytes (default: {DEFAULT_HARD_LIMIT / 1024**3:.0f} GB)",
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

        # Build the list of source paths to include
        source_paths = []
        for p in paths:
            if p == "":
                # Root-level files: add individual files (not subdirectories)
                for child in source.iterdir():
                    if child.is_file():
                        source_paths.append(str(child))
            else:
                full = source / p
                if full.exists():
                    source_paths.append(str(full))
                else:
                    print(f"  WARNING: path does not exist: {full}", file=sys.stderr)

        if not source_paths:
            print(f"  WARNING: no valid paths for disk {disk_num}, skipping")
            continue

        # Create a temp directory with the index file to include in the archive
        with tempfile.TemporaryDirectory() as tmpdir:
            index_copy = Path(tmpdir) / INDEX_FILENAME
            shutil.copy2(index_path, index_copy)

            # Build 7z command
            cmd = [SEVEN_ZIP_CMD, "a"] + SEVEN_ZIP_ARGS + [str(archive_path)]
            cmd.append(str(index_copy))
            cmd.extend(source_paths)

            print(f"  Compressing {len(source_paths)} paths...")
            result = subprocess.run(cmd, capture_output=True, text=True)

            if result.returncode != 0:
                print(f"  ERROR: 7z failed:\n{result.stderr}", file=sys.stderr)
                failed.append({"disk": disk_num, "error": "7z returned non-zero"})
                continue

        # Check size
        actual_size = archive_path.stat().st_size
        actual_gb = actual_size / 1024**3
        est_gb = disk["estimated_bytes"] / 1024**3

        if actual_size > hard_limit:
            limit_gb = hard_limit / 1024**3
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

    # Summary
    print(f"\n{'=' * 50}")
    print(f"Completed: {len(succeeded)} disks OK, {len(failed)} failed")

    if failed:
        print(f"\nFAILED DISKS:")
        for f in failed:
            if "actual_bytes" in f:
                print(f"  Disk {f['disk']}: {f['actual_bytes'] / 1024**3:.2f} GB — {f['error']}")
            else:
                print(f"  Disk {f['disk']}: {f['error']}")
        print("\nRun shardbox-reconcile to update estimates, then shardbox-archive again.")
        sys.exit(1)

    print("\nAll archives created successfully.")


if __name__ == "__main__":
    main()
