"""shardbox-estimate: Sample files by extension and measure compression ratios."""

import argparse
import os
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path
from config import (
    DEFAULT_RATIO, INCOMPRESSIBLE_EXTENSIONS, INDEX_FILENAME,
    MAX_SAMPLE_SIZE, MIN_SAMPLE_SIZE, RATIO_TABLE_FILENAME,
    SEED_RATIO_TABLE, SEVEN_ZIP_CMD, SEVEN_ZIP_ARGS,
)
from models import (
    merge_ratio_tables, read_index_entries, read_index_header, read_json, write_json,
)


def _select_samples(files: list[dict], max_samples: int = 5) -> list[dict]:
    """Pick files spread across the size distribution for representative sampling."""
    if len(files) <= max_samples:
        return files
    files_sorted = sorted(files, key=lambda f: f["size"])
    n = len(files_sorted)
    indices = [0, n // 4, n // 2, 3 * n // 4, n - 1]
    seen = set()
    unique = []
    for i in indices:
        if i not in seen:
            seen.add(i)
            unique.append(i)
    return [files_sorted[i] for i in unique[:max_samples]]


def _compress_and_measure(source_file: Path) -> float | None:
    """Compress a single file with our 7z settings and return compressed/original ratio."""
    original_size = source_file.stat().st_size
    if original_size == 0:
        return 0.0

    with tempfile.TemporaryDirectory() as tmpdir:
        archive_path = os.path.join(tmpdir, "test.7z")
        cmd = [SEVEN_ZIP_CMD, "a"] + SEVEN_ZIP_ARGS + [archive_path, str(source_file)]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=300,
            )
            if result.returncode != 0:
                print(f"  WARNING: 7z failed for {source_file}: {result.stderr.strip()}", file=sys.stderr)
                return None
        except subprocess.TimeoutExpired:
            print(f"  WARNING: 7z timed out for {source_file}", file=sys.stderr)
            return None

        compressed_size = os.path.getsize(archive_path)
        return compressed_size / original_size


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-estimate",
        description="Estimate compression ratios by sampling files per extension",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for plans, indexes, and output archives")
    parser.add_argument("--max-samples", type=int, default=5, help="Max files to sample per extension (default: 5)")
    parser.add_argument("--min-sample-size", type=int, default=MIN_SAMPLE_SIZE, help=f"Skip files smaller than this for sampling (default: {MIN_SAMPLE_SIZE // 1000} KB)")
    parser.add_argument("--max-sample-size", type=int, default=MAX_SAMPLE_SIZE, help=f"Skip files larger than this for sampling (default: {MAX_SAMPLE_SIZE // 1_000_000} MB)")
    parser.add_argument("--save-seed", action="store_true",
                        help=f"Also write the accumulated table back to the checked-in seed ({SEED_RATIO_TABLE.name} at repo root)")
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    index_path = workspace / INDEX_FILENAME

    if not index_path.exists():
        print(f"ERROR: {index_path} not found. Run shardbox-scan first.", file=sys.stderr)
        sys.exit(1)

    header = read_index_header(index_path)
    source = Path(header.source)

    by_ext: dict[str, list[dict]] = defaultdict(list)
    for entry in read_index_entries(index_path):
        by_ext[entry.ext].append({"path": entry.path, "size": entry.size})

    print(f"Found {len(by_ext)} distinct extensions. Estimating ratios...\n")

    measured: dict[str, float] = {}
    total_extensions = len(by_ext)

    skipped = 0
    for i, (ext, files) in enumerate(sorted(by_ext.items()), 1):
        ext_label = ext if ext else "(none)"

        if ext in INCOMPRESSIBLE_EXTENSIONS:
            measured[ext] = 1.0
            skipped += 1
            print(f"[{i}/{total_extensions}] {ext_label}: skipped (known incompressible, ratio 1.0)")
            continue

        sampleable = [f for f in files if args.min_sample_size <= f["size"] <= args.max_sample_size]
        if not sampleable:
            measured[ext] = DEFAULT_RATIO
            print(f"[{i}/{total_extensions}] {ext_label}: all {len(files)} files exceed {args.max_sample_size / 1e6:.0f} MB, using default ratio {DEFAULT_RATIO}")
            continue
        samples = _select_samples(sampleable, args.max_samples)
        print(f"[{i}/{total_extensions}] {ext_label}: sampling {len(samples)} of {len(files)} files (max sample size {args.max_sample_size / 1e6:.0f} MB)")

        measurements = []  # (ratio, original_size)
        for sample in samples:
            full_path = source / sample["path"]
            if not full_path.exists():
                print(f"  WARNING: file missing: {full_path}", file=sys.stderr)
                continue
            ratio = _compress_and_measure(full_path)
            if ratio is not None:
                measurements.append((ratio, sample["size"]))
                print(f"  {sample['path']}: {ratio:.3f} ({sample['size'] / 1000:.0f} KB)")

        if measurements:
            # Size-weighted average: larger files contribute proportionally more
            # because they represent more of the actual bytes to be compressed.
            total_weight = sum(size for _, size in measurements)
            avg = sum(r * s for r, s in measurements) / total_weight
            measured[ext] = round(avg, 4)
            print(f"  -> size-weighted ratio: {avg:.4f}")
        else:
            measured[ext] = DEFAULT_RATIO
            print(f"  -> using default ratio: {DEFAULT_RATIO}")

    if skipped:
        print(f"\nSkipped {skipped} known-incompressible extension(s)")

    measured["_default"] = DEFAULT_RATIO

    # Accumulate onto the checked-in seed: this run's measurements win, but any
    # extensions the seed already knew (and we didn't see here) are preserved.
    seed_base = read_json(SEED_RATIO_TABLE) if SEED_RATIO_TABLE.exists() else {}
    final = merge_ratio_tables(seed_base, measured)

    ratio_path = workspace / RATIO_TABLE_FILENAME
    write_json(ratio_path, final)

    print(f"\n{'Extension':<12} {'Ratio':>8} {'Meaning':>20}")
    print("-" * 42)
    for ext, ratio in sorted(measured.items()):
        if ext == "_default":
            continue
        ext_label = ext if ext else "(none)"
        pct = f"{(1 - ratio) * 100:.0f}% smaller"
        print(f"{ext_label:<12} {ratio:>8.4f} {pct:>20}")

    new_exts = sum(1 for e in measured if e != "_default")
    if seed_base:
        print(f"\nMeasured {new_exts} extension(s) this run; merged with "
              f"{len([e for e in seed_base if e != '_default'])} from the seed "
              f"-> {len([e for e in final if e != '_default'])} total.")
    print(f"Wrote {ratio_path}")

    if args.save_seed:
        write_json(SEED_RATIO_TABLE, final)
        print(f"Updated seed (check this in): {SEED_RATIO_TABLE}")
    elif not SEED_RATIO_TABLE.exists():
        print(f"(No seed yet. Re-run with --save-seed to create {SEED_RATIO_TABLE.name} "
              f"at the repo root for future runs.)")


if __name__ == "__main__":
    main()
