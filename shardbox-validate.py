"""shardbox-validate: Verify every source file is in exactly one archive and the index is correct."""

import argparse
import sys
from collections import defaultdict
from pathlib import Path

from config import INDEX_FILENAME
from models import list_archive_contents, read_index_entries, read_index_header


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-validate",
        description="Verify archives and index against the source directory",
    )
    parser.add_argument("--data", "-d", required=True, type=Path,
                        help="Source directory that was archived")
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory containing archives and index")
    args = parser.parse_args()

    data: Path = args.data.resolve()
    workspace: Path = args.workspace.resolve()
    index_path = workspace / INDEX_FILENAME

    if not data.is_dir():
        print(f"ERROR: source directory does not exist: {data}", file=sys.stderr)
        sys.exit(1)
    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    errors = 0

    # --- 1. Scan the source directory ---
    print(f"Scanning source directory: {data}")
    source_files: dict[str, int] = {}  # relative path -> size
    for p in sorted(data.rglob("*")):
        if p.is_file():
            try:
                rel = p.relative_to(data).as_posix()
                source_files[rel] = p.stat().st_size
            except OSError as e:
                print(f"  WARNING: cannot stat {p}: {e}", file=sys.stderr)
    print(f"  {len(source_files)} files on disk")

    # --- 2. Read the index ---
    print(f"\nReading index: {index_path}")
    header = read_index_header(index_path)

    if str(data) != header.source:
        print(f"  WARNING: index was built from {header.source}, validating against {data}")

    index_files: dict[str, int] = {}  # relative path -> size
    index_disk: dict[str, int | None] = {}  # relative path -> disc number
    for entry in read_index_entries(index_path):
        index_files[entry.path] = entry.size
        index_disk[entry.path] = entry.disk
    print(f"  {len(index_files)} files in index (header says {header.total_files})")

    if len(index_files) != header.total_files:
        print(f"  ERROR: index header claims {header.total_files} files but contains {len(index_files)}")
        errors += 1

    # --- 3. Read all archives ---
    archives = sorted(workspace.glob("disk_*.7z"))
    if not archives:
        print(f"\nERROR: no disk_*.7z archives found in {workspace}")
        sys.exit(1)

    print(f"\nReading {len(archives)} archive(s) (this may take a while for large archives)...")
    # Track which archive(s) each file appears in
    archive_files: dict[str, list[str]] = defaultdict(list)  # path -> [archive_name, ...]
    archive_sizes: dict[str, dict[str, int]] = {}  # path -> {archive_name: size}

    for archive_path in archives:
        name = archive_path.name
        print(f"  {name}...", end="", flush=True)
        try:
            entries = list_archive_contents(archive_path)
        except RuntimeError as e:
            print(f" ERROR: {e}")
            errors += 1
            continue

        # Exclude the embedded index.jsonl
        entries = [e for e in entries if e["path"] != INDEX_FILENAME]
        print(f" {len(entries)} files")

        for entry in entries:
            # Normalize backslashes to forward slashes (7z on Windows may use either)
            path = entry["path"].replace("\\", "/")
            archive_files[path].append(name)
            if path not in archive_sizes:
                archive_sizes[path] = {}
            archive_sizes[path][name] = entry["size"]

    total_archived = len(archive_files)
    print(f"  {total_archived} unique files across all archives")

    # --- 4. Cross-check: source vs index ---
    print(f"\n--- Index vs Source ---")
    in_source_not_index = sorted(set(source_files) - set(index_files))
    in_index_not_source = sorted(set(index_files) - set(source_files))

    if in_source_not_index:
        errors += 1
        print(f"  ERROR: {len(in_source_not_index)} file(s) on disk but NOT in index:")
        for p in in_source_not_index[:20]:
            print(f"    {p}")
        if len(in_source_not_index) > 20:
            print(f"    ... and {len(in_source_not_index) - 20} more")
    else:
        print(f"  OK: every source file is in the index")

    if in_index_not_source:
        errors += 1
        print(f"  ERROR: {len(in_index_not_source)} file(s) in index but NOT on disk:")
        for p in in_index_not_source[:20]:
            print(f"    {p}")
        if len(in_index_not_source) > 20:
            print(f"    ... and {len(in_index_not_source) - 20} more")
    else:
        print(f"  OK: every index entry exists on disk")

    # Check sizes match
    size_mismatches = []
    for path in sorted(set(source_files) & set(index_files)):
        if source_files[path] != index_files[path]:
            size_mismatches.append((path, source_files[path], index_files[path]))
    if size_mismatches:
        errors += 1
        print(f"  ERROR: {len(size_mismatches)} file(s) have different sizes in index vs disk:")
        for p, disk_sz, idx_sz in size_mismatches[:20]:
            print(f"    {p}: disk={disk_sz}, index={idx_sz}")
        if len(size_mismatches) > 20:
            print(f"    ... and {len(size_mismatches) - 20} more")
    else:
        print(f"  OK: all sizes match")

    # --- 5. Cross-check: source vs archives ---
    print(f"\n--- Archives vs Source ---")
    in_source_not_archive = sorted(set(source_files) - set(archive_files))
    in_archive_not_source = sorted(set(archive_files) - set(source_files))

    if in_source_not_archive:
        errors += 1
        print(f"  ERROR: {len(in_source_not_archive)} file(s) on disk but NOT in any archive:")
        for p in in_source_not_archive[:20]:
            print(f"    {p}")
        if len(in_source_not_archive) > 20:
            print(f"    ... and {len(in_source_not_archive) - 20} more")
    else:
        print(f"  OK: every source file is in an archive")

    if in_archive_not_source:
        errors += 1
        print(f"  ERROR: {len(in_archive_not_source)} file(s) in archives but NOT on disk:")
        for p in in_archive_not_source[:20]:
            print(f"    {p}")
        if len(in_archive_not_source) > 20:
            print(f"    ... and {len(in_archive_not_source) - 20} more")
    else:
        print(f"  OK: every archived file exists on disk")

    # Check for duplicates across archives
    duplicates = {p: archs for p, archs in archive_files.items() if len(archs) > 1}
    if duplicates:
        errors += 1
        print(f"  ERROR: {len(duplicates)} file(s) appear in MULTIPLE archives:")
        for p in sorted(duplicates)[:20]:
            print(f"    {p}: {', '.join(duplicates[p])}")
        if len(duplicates) > 20:
            print(f"    ... and {len(duplicates) - 20} more")
    else:
        print(f"  OK: no files duplicated across archives")

    # --- 5b. Cross-check: index disc assignment vs where files actually are ---
    print(f"\n--- Index disc assignment vs archive location ---")
    disc_mismatches = []
    missing_disc = 0
    for path, disk in index_disk.items():
        if disk is None:
            missing_disc += 1
            continue
        expected = f"disk_{disk:04d}.7z"
        actual = archive_files.get(path, [])
        if actual != [expected]:
            disc_mismatches.append((path, expected, actual))
    if missing_disc:
        print(f"  NOTE: {missing_disc} index entr(ies) have no disc assigned "
              f"(run shardbox-pack to stamp them).")
    if disc_mismatches:
        errors += 1
        print(f"  ERROR: {len(disc_mismatches)} file(s) are not in the disc the index claims:")
        for p, exp, act in disc_mismatches[:20]:
            print(f"    {p}: index says {exp}, found in {act or 'none'}")
        if len(disc_mismatches) > 20:
            print(f"    ... and {len(disc_mismatches) - 20} more")
    elif not missing_disc:
        print(f"  OK: every file is in exactly the disc its index lists")

    # Check archived sizes match source
    archive_size_mismatches = []
    for path in sorted(set(source_files) & set(archive_sizes)):
        for arch_name, arch_size in archive_sizes[path].items():
            if arch_size != source_files[path]:
                archive_size_mismatches.append((path, arch_name, source_files[path], arch_size))
    if archive_size_mismatches:
        errors += 1
        print(f"  ERROR: {len(archive_size_mismatches)} file(s) have different sizes in archive vs disk:")
        for p, arch, disk_sz, arch_sz in archive_size_mismatches[:20]:
            print(f"    {p} ({arch}): disk={disk_sz}, archive={arch_sz}")
        if len(archive_size_mismatches) > 20:
            print(f"    ... and {len(archive_size_mismatches) - 20} more")
    else:
        print(f"  OK: all archived file sizes match disk")

    # --- Summary ---
    print(f"\n{'=' * 50}")
    if errors == 0:
        print(f"PASSED: {len(source_files)} files, {len(archives)} archives, everything checks out.")
    else:
        print(f"FAILED: {errors} error(s) found.")
        sys.exit(1)


if __name__ == "__main__":
    main()
