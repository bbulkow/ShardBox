"""Compare 7z solid modes: -ms=on vs -ms=e on a test directory."""

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


SEVEN_ZIP_CMD = "7z"
BASE_ARGS = ["-t7z", "-mx=9", "-m0=lzma2", "-mfb=273", "-md=64m"]

MODES = {
    "solid-on":  BASE_ARGS + ["-ms=on"],
    "solid-ext": BASE_ARGS + ["-ms=e"],
    "no-solid":  BASE_ARGS + ["-ms=off"],
}


def get_dir_size(path: Path) -> int:
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            total += f.stat().st_size
    return total


def count_files(path: Path) -> dict[str, int]:
    by_ext: dict[str, int] = {}
    for f in path.rglob("*"):
        if f.is_file():
            ext = f.suffix.lower() or "(none)"
            by_ext[ext] = by_ext.get(ext, 0) + 1
    return by_ext


def run_test(source: Path, mode_name: str, args: list[str], tmpdir: str) -> dict:
    archive_path = os.path.join(tmpdir, f"test_{mode_name}.7z")
    cmd = [SEVEN_ZIP_CMD, "a"] + args + [archive_path, str(source)]

    start = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True)
    elapsed = time.time() - start

    if result.returncode != 0:
        print(f"  ERROR: {result.stderr.strip()}", file=sys.stderr)
        return {"mode": mode_name, "error": True}

    size = os.path.getsize(archive_path)
    return {
        "mode": mode_name,
        "size": size,
        "seconds": elapsed,
        "error": False,
    }


def main():
    parser = argparse.ArgumentParser(
        description="Compare 7z solid modes on a test directory",
    )
    parser.add_argument("--source", required=True, type=Path, help="Directory to compress")
    args = parser.parse_args()

    source = args.source.resolve()
    if not source.is_dir():
        print(f"ERROR: {source} is not a directory", file=sys.stderr)
        sys.exit(1)

    original_size = get_dir_size(source)
    file_counts = count_files(source)
    total_files = sum(file_counts.values())

    print(f"Source: {source}")
    print(f"Original size: {original_size / 1e6:.1f} MB ({total_files} files)")
    print(f"Top extensions: {', '.join(f'{ext} ({n})' for ext, n in sorted(file_counts.items(), key=lambda x: -x[1])[:10])}")
    print()

    results = []
    with tempfile.TemporaryDirectory() as tmpdir:
        for mode_name, mode_args in MODES.items():
            print(f"Testing {mode_name}...", end=" ", flush=True)
            r = run_test(source, mode_name, mode_args, tmpdir)
            if not r["error"]:
                ratio = r["size"] / original_size
                print(f"{r['size'] / 1e6:.1f} MB  (ratio {ratio:.4f})  {r['seconds']:.1f}s")
                results.append(r)
            else:
                print("FAILED")

    if len(results) < 2:
        return

    print(f"\n{'Mode':<12} {'Size (MB)':>10} {'Ratio':>8} {'Time':>8} {'vs best':>10}")
    print("-" * 52)
    best_size = min(r["size"] for r in results)
    for r in sorted(results, key=lambda x: x["size"]):
        ratio = r["size"] / original_size
        diff = ((r["size"] - best_size) / best_size) * 100
        print(f"{r['mode']:<12} {r['size'] / 1e6:>10.1f} {ratio:>8.4f} {r['seconds']:>7.1f}s {diff:>+9.2f}%")


if __name__ == "__main__":
    main()
