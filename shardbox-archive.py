"""shardbox-archive: Compress each disk's files into standalone .7z archives.

Disc assignment lives in the index (each entry's `disk` field), written by
shardbox-pack. This script groups the index by disc and compresses each group;
there is no separate plan file.
"""

import argparse
import subprocess
import sys
import tempfile
from collections import defaultdict
from importlib import import_module
from pathlib import Path

from config import (
    DEFAULT_HARD_LIMIT, INDEX_FILENAME, RATIO_TABLE_FILENAME,
    SEVEN_ZIP_CMD, SEVEN_ZIP_ARGS,
)
from models import read_index_entries, read_json

# estimate_compressed_size lives in the pack script (hyphenated module name).
estimate_compressed_size = import_module("shardbox-pack").estimate_compressed_size


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-archive",
        description="Compress each disc's files (per the index) into a standalone .7z archive",
    )
    parser.add_argument("--data", "-d", required=True, type=Path,
                        help="Source directory to be archived")
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for the index and output archives")
    parser.add_argument(
        "--hard-limit", type=int, default=DEFAULT_HARD_LIMIT,
        help=f"Maximum archive size in bytes (default: {DEFAULT_HARD_LIMIT / 1000**3:.0f} GB)",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="Skip disks whose .7z archives already exist instead of erasing everything and starting fresh",
    )
    args = parser.parse_args()

    data: Path = args.data.resolve()
    workspace: Path = args.workspace.resolve()
    hard_limit: int = args.hard_limit

    index_path = workspace / INDEX_FILENAME
    ratio_path = workspace / RATIO_TABLE_FILENAME

    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    entries = list(read_index_entries(index_path))
    if not entries:
        print(f"ERROR: index is empty: {index_path}", file=sys.stderr)
        sys.exit(1)
    if any(e.disk is None for e in entries):
        n = sum(1 for e in entries if e.disk is None)
        print(f"ERROR: {n} index entr(ies) have no disc assignment. "
              f"Run shardbox-pack first.", file=sys.stderr)
        sys.exit(1)

    ratio_table = read_json(ratio_path) if ratio_path.exists() else {}

    # Group the index by disc: each disc gets the explicit list of file paths it
    # holds, plus per-extension byte totals for the size estimate.
    paths_by_disk: dict[int, list[str]] = defaultdict(list)
    ext_bytes_by_disk: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for e in entries:
        paths_by_disk[e.disk].append(e.path)
        ext_bytes_by_disk[e.disk][e.ext] += e.size
    disks = sorted(paths_by_disk)

    resume: bool = args.resume
    if resume:
        print("Resuming: existing archives will be kept.")
    else:
        existing = list(workspace.glob("*.7z"))
        if existing:
            print(f"Removing {len(existing)} existing .7z file(s)...")
            for f in existing:
                f.unlink()

    failed = []
    succeeded = []
    skipped = []

    for disk_num in disks:
        paths = paths_by_disk[disk_num]
        archive_name = f"disk_{disk_num:04d}.7z"
        archive_path = workspace / archive_name

        print(f"\n--- Disk {disk_num}: {archive_name} ({len(paths)} files) ---")

        if resume and archive_path.exists():
            actual_gb = archive_path.stat().st_size / 1000**3
            print(f"  SKIPPED (already exists, {actual_gb:.2f} GB)")
            skipped.append({"disk": disk_num, "actual_bytes": archive_path.stat().st_size})
            continue

        # Compress with cwd=data so paths are stored relative to the source root
        # ("Photos/img.jpg", not an absolute path). Extracting all archives into
        # one directory reconstructs the original tree. Use a list file (@file)
        # to avoid command-line length limits — one source file path per line.
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as lf:
            lf.write("\n".join(paths))
            list_file = lf.name

        cmd = [SEVEN_ZIP_CMD, "a"] + SEVEN_ZIP_ARGS + [str(archive_path), f"@{list_file}"]

        print(f"  Compressing {len(paths)} files...")
        try:
            result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, cwd=str(data))
        finally:
            Path(list_file).unlink(missing_ok=True)

        if result.returncode != 0:
            print(f"  ERROR: 7z failed:\n{result.stderr}", file=sys.stderr)
            failed.append({"disk": disk_num, "error": "7z returned non-zero"})
            continue

        # Add the master index at archive root so any single disc locates the
        # whole set — run from workspace so it's stored as "index.jsonl".
        idx_cmd = [SEVEN_ZIP_CMD, "a", str(archive_path), INDEX_FILENAME]
        idx_result = subprocess.run(idx_cmd, capture_output=True, text=True, cwd=str(workspace))
        if idx_result.returncode != 0:
            print(f"  WARNING: failed to add index to archive: {idx_result.stderr.strip()}", file=sys.stderr)

        actual_size = archive_path.stat().st_size
        actual_gb = actual_size / 1000**3
        est_bytes = estimate_compressed_size(ext_bytes_by_disk[disk_num], ratio_table) if ratio_table else 0
        est_gb = est_bytes / 1000**3

        if actual_size > hard_limit:
            limit_gb = hard_limit / 1000**3
            print(f"  FAILED: {actual_gb:.2f} GB exceeds hard limit of {limit_gb:.2f} GB")
            if est_bytes:
                print(f"  Estimated was {est_gb:.2f} GB")
            failed.append({
                "disk": disk_num,
                "actual_bytes": actual_size,
                "estimated_bytes": est_bytes,
                "error": "over hard limit",
            })
            print("  Stopping early — no point compressing further disks.")
            break
        else:
            est_str = f" (estimated {est_gb:.2f} GB)" if est_bytes else ""
            print(f"  OK: {actual_gb:.2f} GB{est_str}")
            succeeded.append({"disk": disk_num, "actual_bytes": actual_size})

    print(f"\n{'=' * 50}")
    skip_msg = f", {len(skipped)} skipped" if skipped else ""
    print(f"Completed: {len(succeeded)} disks OK, {len(failed)} failed{skip_msg}")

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
