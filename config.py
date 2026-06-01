"""Shared constants and settings."""

import os
from pathlib import Path

# 7-Zip executable and arguments — override via environment variables
SEVEN_ZIP_CMD = os.environ.get("SHARDBOX_7Z_CMD", "7z")
# solid mode on: creates a single stream. Can't set per-file compressoin
# SEVEN_ZIP_ARGS = os.environ.get("SHARDBOX_7Z_ARGS", "-t7z -mx=9 -m0=lzma2 -mfb=273 -md=64m -ms=on").split()
# Solid mode by extension - group files by extension for best dictionary efficiency
SEVEN_ZIP_ARGS = os.environ.get("SHARDBOX_7Z_ARGS", "-t7z -mx=9 -m0=lzma2 -mfb=273 -md=64m -ms=e").split()
# solid mode off - makes decompress random, but each file starts fresh
# SEVEN_ZIP_ARGS = os.environ.get("SHARDBOX_7Z_ARGS", "-t7z -mx=9 -m0=lzma2 -mfb=273 -md=64m -ms=off").split()

# Disk sizing (decimal GB — media capacity uses SI units: 1 GB = 1,000,000,000 bytes)
DEFAULT_HARD_LIMIT = 50 * 1000**3       # 50 GB — absolute max per archive
DEFAULT_TARGET_SIZE = 48 * 1000**3       # 48 GB — packing target (2 GB buffer)

# Estimation defaults
DEFAULT_RATIO = 0.5       # fallback compression ratio for unknown file types
MIN_SAMPLE_SIZE = 1_000   # 1 KB — files smaller than this are skipped for sampling
MAX_SAMPLE_SIZE = 100_000_000  # 100 MB — files larger than this are skipped for sampling

# Extensions that are already compressed — skip sampling, assume ratio 1.0
# These formats use internal compression (lossy or lossless) and won't benefit
# from LZMA2. Add or remove entries as needed.
INCOMPRESSIBLE_EXTENSIONS = {
    # Video
    ".mp4", ".m4v", ".mkv", ".avi", ".mov", ".wmv", ".webm", ".flv", ".ts", ".vob", ".3gp", ".cr2",
    # Audio
    ".mp3", ".m4a", ".m4b", ".aac", ".ogg", ".opus", ".wma", ".flac", ".alac",
    # Images (lossy)
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".avif",
    # Compressed archives
    ".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".zst", ".lz4", ".lzma",
    ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst",
    # Other compressed formats
    ".woff2", ".woff", ".br",
    # Container formats (internally compressed)
    ".jar", ".apk", ".ipa",
    # these are less obviously compressed
    # ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub",
    ".msb", ".swf",
}

# Working file names
INDEX_FILENAME = "index.jsonl"
TYPE_SUMMARY_FILENAME = "type_summary.json"
RATIO_TABLE_FILENAME = "ratio_table.json"

# Baseline ratio table checked into the repo (next to the scripts). It seeds new
# workspaces — compression ratios per extension are largely project-independent,
# so a table learned from one archive job is a good default for the next. Used
# when a workspace has no ratio_table yet, and the target that `--save-seed`
# accumulates refined ratios into for check-in. May not exist; that's fine.
SEED_RATIO_TABLE = Path(__file__).resolve().parent / RATIO_TABLE_FILENAME
# Legacy: disc assignment now lives in the index (FileEntry.disk). This name is
# only referenced by shardbox-reindex.py to migrate older workspaces.
DISK_PLAN_FILENAME = "disk_plan.json"
