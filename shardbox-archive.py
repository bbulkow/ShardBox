"""shardbox-archive: Compress each disk's files into standalone .7z archives."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from config import (
    DEFAULT_HARD_LIMIT, DISK_PLAN_FILENAME, INDEX_FILENAME,
    SEVEN_ZIP_CMD, SEVEN_ZIP_ARGS,
)
from models import read_json


def _is_split_parent(path: str, all_plan_paths: set[str]) -> bool:
    """True if any other plan path is a child of this directory path."""
    prefix = path + "/"
    return any(p.startswith(prefix) for p in all_plan_paths)


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-archive",
        description="Compress each disk plan entry into a standalone .7z archive",
    )
    parser.add_argument("--data", "-d", required=True, type=Path,
                        help="Source directory to be archived")
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for plans, indexes, and output archives")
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

    plan_path = workspace / DISK_PLAN_FILENAME
    index_path = workspace / INDEX_FILENAME

    if not plan_path.exists():
        print(f"ERROR: {plan_path} not found. Run shardbox-pack first.", file=sys.stderr)
        sys.exit(1)
    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    plan = read_json(plan_path)
    resume: bool = args.resume

    # Build set of ALL paths across the entire plan so we can detect split
    # directories.  When _split_recursive splits "Video" into subdirectories,
    # the plan contains "Video" (loose files only) AND "Video/NN" etc.
    # We must NOT pass the bare "Video" directory to 7z because it would
    # recursively include subdirectories that belong on other disks.
    all_plan_paths: set[str] = set()
    for d in plan:
        for p in d["paths"]:
            all_plan_paths.add(p)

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

    for disk in plan:
        disk_num = disk["disk_number"]
        paths = disk["paths"]
        archive_name = f"disk_{disk_num:04d}.7z"
        archive_path = workspace / archive_name

        print(f"\n--- Disk {disk_num}: {archive_name} ({len(paths)} directories) ---")

        if resume and archive_path.exists():
            actual_gb = archive_path.stat().st_size / 1000**3
            print(f"  SKIPPED (already exists, {actual_gb:.2f} GB)")
            skipped.append({"disk": disk_num, "actual_bytes": archive_path.stat().st_size})
            continue

        # Build relative paths so archives store paths relative to source root.
        # Running 7z with cwd=source ensures "Photos/img.jpg" not "D:\takeout\Photos\img.jpg".
        # Extracting all archives into one directory reconstructs the original tree.
        rel_paths = []
        for p in paths:
            if p == "":
                # Root-level loose files — add each one by name
                for child in data.iterdir():
                    if child.is_file():
                        rel_paths.append(child.name)
            else:
                full = data / p
                if not full.exists():
                    print(f"  WARNING: path does not exist: {full}", file=sys.stderr)
                    continue
                if full.is_file():
                    rel_paths.append(p)
                elif _is_split_parent(p, all_plan_paths):
                    # This directory was split — only include its direct files,
                    # NOT subdirectories (those are on other disks).
                    direct_files = [
                        p + "/" + child.name
                        for child in full.iterdir()
                        if child.is_file()
                    ]
                    if direct_files:
                        print(f"  Split dir {p}: {len(direct_files)} loose files only")
                    rel_paths.extend(direct_files)
                else:
                    rel_paths.append(p)

        if not rel_paths:
            print(f"  WARNING: no valid paths for disk {disk_num}, skipping")
            continue

        # Compress with cwd=data so paths are stored relative to data root.
        # Use a list file (@file) to avoid Windows command-line length limits.
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as lf:
            lf.write("\n".join(rel_paths))
            list_file = lf.name

        cmd = [SEVEN_ZIP_CMD, "a"] + SEVEN_ZIP_ARGS + [str(archive_path), f"@{list_file}"]

        print(f"  Compressing {len(rel_paths)} paths...")
        try:
            result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True, cwd=str(data))
        finally:
            Path(list_file).unlink(missing_ok=True)

        if result.returncode != 0:
            print(f"  ERROR: 7z failed:\n{result.stderr}", file=sys.stderr)
            failed.append({"disk": disk_num, "error": "7z returned non-zero"})
            continue

        # Add master index at archive root — run from workspace dir so it's stored as "index.jsonl"
        idx_cmd = [SEVEN_ZIP_CMD, "a", str(archive_path), INDEX_FILENAME]
        idx_result = subprocess.run(idx_cmd, capture_output=True, text=True, cwd=str(workspace))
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
            print("  Stopping early — no point compressing further disks.")
            break
        else:
            print(f"  OK: {actual_gb:.2f} GB (estimated {est_gb:.2f} GB)")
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
