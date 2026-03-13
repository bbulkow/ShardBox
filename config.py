"""Shared constants and settings."""

import os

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
DEFAULT_RATIO = 0.5  # fallback compression ratio for unknown file types

# Working file names
INDEX_FILENAME = "index.jsonl"
TYPE_SUMMARY_FILENAME = "type_summary.json"
RATIO_TABLE_FILENAME = "ratio_table.json"
DISK_PLAN_FILENAME = "disk_plan.json"
