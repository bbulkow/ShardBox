"""shardbox-scan: Walk a source directory and produce an index + type summary."""

import argparse
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from config import INDEX_FILENAME, TYPE_SUMMARY_FILENAME
from models import FileEntry, IndexHeader, write_index, write_json


def scan_source(source: Path):
    """Yield FileEntry for every file under source."""
    for p in sorted(source.rglob("*")):
        if p.is_file():
            try:
                size = p.stat().st_size
            except OSError as e:
                print(f"WARNING: skipping {p}: {e}", file=sys.stderr)
                continue
            rel = p.relative_to(source).as_posix()
            ext = p.suffix.lower()
            yield FileEntry(path=rel, size=size, ext=ext)


def _fmt_bytes(n: int) -> str:
    """Format byte count in human-readable form."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} PB"


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-scan",
        description="Scan a source directory and produce index.jsonl + type_summary.json",
    )
    parser.add_argument("--data", "-d", required=True, type=Path,
                        help="Source directory to be archived")
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory for plans, indexes, and output archives")
    args = parser.parse_args()

    data: Path = args.data.resolve()
    workspace: Path = args.workspace.resolve()

    if not data.is_dir():
        print(f"ERROR: source directory does not exist: {data}", file=sys.stderr)
        sys.exit(1)

    workspace.mkdir(parents=True, exist_ok=True)

    entries: list[FileEntry] = []
    type_stats: dict[str, dict] = defaultdict(lambda: {"count": 0, "total_bytes": 0})
    total_bytes = 0

    print(f"Scanning {data} ...")
    for entry in scan_source(data):
        entries.append(entry)
        type_stats[entry.ext]["count"] += 1
        type_stats[entry.ext]["total_bytes"] += entry.size
        total_bytes += entry.size

    total_files = len(entries)

    header = IndexHeader(
        source=str(data),
        scanned_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        total_files=total_files,
        total_bytes=total_bytes,
    )
    index_path = workspace / INDEX_FILENAME
    write_index(index_path, header, iter(entries))

    summary_path = workspace / TYPE_SUMMARY_FILENAME
    write_json(summary_path, dict(sorted(type_stats.items())))

    print(f"\n{'Extension':<12} {'Count':>10} {'Total Size':>15} {'Avg Size':>12}")
    print("-" * 53)
    sorted_types = sorted(type_stats.items(), key=lambda kv: kv[1]["total_bytes"], reverse=True)
    for ext, stats in sorted_types:
        ext_label = ext if ext else "(none)"
        avg = stats["total_bytes"] // stats["count"] if stats["count"] else 0
        print(f"{ext_label:<12} {stats['count']:>10,} {_fmt_bytes(stats['total_bytes']):>15} {_fmt_bytes(avg):>12}")

    print("-" * 53)
    print(f"{'TOTAL':<12} {total_files:>10,} {_fmt_bytes(total_bytes):>15}")
    print(f"\nWrote {index_path}")
    print(f"Wrote {summary_path}")


if __name__ == "__main__":
    main()
