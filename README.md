# ShardBox

Split a large directory tree into multiple standalone `.7z` archives sized for fixed-capacity media (default: 50 GB disks).

Retain for each directory a JSON index file, covering all the files to be burned onto every disk, to aid
finding and decompressing individual files and directories. New programs will be written for browsing and decompressing.

## Why

You have a large source directory — hundreds of gigabytes or more — that you need to archive onto fixed-size media. You want each disk to be independently readable, directories to stay intact, and compression to be as aggressive as possible.

Disks are expensive, but compute is not. Scripts can run overnight.

That source directory is likely in Google Drive, and is already compressed on download, although the compressed files are too large to fit on your media (usually 51G when 50G requested).

The core challenge: you don't know the compressed size of anything until you compress it. ShardBox handles this by estimating compression ratios per file type, bin-packing directories into disk-sized bins, compressing, and refining estimates if anything comes out too large.

## What It Does

**Five CLI commands**, each doing one thing:

| Command | Purpose |
|---------|---------|
| `shardbox-scan` | Walk source tree, produce a master file index (`index.jsonl`) and type summary |
| `shardbox-estimate` | Sample files per extension, measure actual compression ratios |
| `shardbox-pack` | Bin-pack directories into disk-sized groups; stamp each file's disc number into the index |
| `shardbox-archive` | Compress each disc's files into a standalone `.7z` (fails hard if over-limit) |
| `shardbox-reconcile` | After a failure: update ratios from actual data, re-pack (no compression) |

Plus `shardbox-validate` (three-way source/index/archive check) and `shardbox-restore` (browse the index and pull files back, one disc at a time).

Each archive embeds the master index, and the index records each file's disc number — so any single disc tells you where everything is across the full set, and restoring a file means inserting just the one disc that holds it.

## Design Decisions

- **No directory splitting** — a source directory stays on one disk. Exception: if a first-level directory is too large, it splits by second-level subdirectories. These are expected to always be less than a storage volume (and an error will occur if splitting is required).
- **Maximum compression** — LZMA2 solid archives with ultra settings. Time is not a concern.
- **Fail, don't retry** — if an archive exceeds the limit, it stops. You run `reconcile` to learn from the actual sizes, delete the `.7z` files, then `archive` again.
- **Fresh runs** — `archive` deletes all prior `.7z` files before starting. No partial state.

## The Packing Problem

Assigning directories to disks is the [bin packing problem](https://en.wikipedia.org/wiki/Bin_packing_problem) — given a set of items with known sizes and bins of fixed capacity, minimize the number of bins used. This is NP-hard: finding the provably optimal solution is computationally intractable for large inputs.

ShardBox uses **First Fit Decreasing (FFD)**, a well-studied heuristic:

1. Sort all directories by estimated compressed size, largest first.
2. For each directory, place it in the first bin that has enough remaining space.
3. If no bin fits, open a new bin.

FFD is guaranteed to use no more than (11/9)OPT + 6/9 bins, where OPT is the theoretical minimum. In practice it is usually much closer to optimal — often within one bin — especially when item sizes vary widely relative to the bin capacity, which is typical for directory trees.

**Why not optimal?** An exact solution (e.g. via integer linear programming) is possible for small inputs but scales poorly. With ~100 first-level directories and a single overnight run, FFD produces a good-enough result in milliseconds. The real uncertainty is in the size estimates, not the packing.

**The estimation problem is harder than the packing problem.** We don't know compressed sizes until we compress. ShardBox addresses this with a feedback loop:

1. **Estimate** — sample files per extension, measure compression ratios.
2. **Pack** — apply FFD using estimated sizes, targeting 48 GB (a 2 GB buffer under the 50 GB limit).
3. **Compress** — run 7z on each planned disk.
4. **Reconcile** (if needed) — compare actual vs. estimated sizes, update the ratio table, re-pack, and compress again.

The buffer absorbs most estimation error. For archives that still exceed the limit, the reconcile step feeds actual compression data back into the estimates, making the second pass more accurate.

## A Note on Gigabytes

ShardBox uses **decimal (SI) gigabytes** throughout: 1 GB = 1,000,000,000 bytes.

This is the correct unit for storage media. A "50 GB" Blu-ray disc holds 50,000,000,000 bytes. Drive manufacturers, media manufacturers, and the SI system all agree: kilo = 1,000, mega = 1,000,000, giga = 1,000,000,000.

The **binary** units — where 1 GiB = 1,073,741,824 bytes (1024³) — are what operating systems and programming languages traditionally report as "GB". This is wrong, but entrenched. The IEC introduced unambiguous names in 1998: KiB, MiB, GiB, TiB. Most software still ignores them.

The practical difference is ~7% at the gigabyte scale. A 50 GB disc holds 50.00 GB but only 46.57 GiB. If you size your archives using 1024³ "gigabytes", you'll think you have 3.4 GB of headroom that doesn't exist. ShardBox avoids this by using SI units everywhere: config constants, size calculations, display output, and the 2 GB packing buffer.

When in doubt: if it's a file size reported by your OS or a programming API, it's probably binary bytes displayed with a decimal label. If it's printed on a box or a disc, it's decimal. ShardBox targets the disc, so it uses decimal.

## Index Format

`index.jsonl` — [JSON Lines](https://jsonlines.org/), one object per line. Header line with totals, then one line per file with `path`, `size`, `ext`, and `disk` (the disc number the file is archived on).

The index is the **single source of truth for where every file lives**. It is `null` for `disk` after `scan` (before packing decides) and filled in by `pack`. A copy of the index is embedded in every archive, so any one disc — or just the index file — can locate every file across the whole set, and a selective restore knows exactly which discs it needs without scanning or a separate plan file.

## 7z Settings

```
7z a -t7z -mx=9 -m0=lzma2 -mfb=273 -md=64m -ms=on
```

Ultra LZMA2, 64 MB dictionary, solid archive.

### Customizing Compression

The compression command and arguments are controlled by two environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `SHARDBOX_7Z_CMD` | `7z` | The compression executable |
| `SHARDBOX_7Z_ARGS` | `-t7z -mx=9 -m0=lzma2 -mfb=273 -md=64m -ms=on` | Arguments passed after `a` and before the output path |

The command ShardBox runs is: `<CMD> a <ARGS> <output_archive> <input_paths...>`

**Examples:**

Faster compression (less aggressive, useful for testing):
```
set SHARDBOX_7Z_ARGS=-t7z -mx=5
```

Use a different 7z binary:
```
set SHARDBOX_7Z_CMD=C:\Program Files\7-Zip\7z.exe
```

To change the compression method entirely (e.g. tar.gz, zstd), you would also edit `src/shardbox/config.py` directly — the archive file extension is currently hardcoded to `.7z` in `archive.py`. This is a straightforward change: modify `SEVEN_ZIP_CMD`, `SEVEN_ZIP_ARGS`, and the archive filename pattern in `archive.py`.

## Google Takeout Scripts

ShardBox includes two PowerShell helper scripts for the common case where the source data is a Google Takeout export. The workflow is:

1. **Request a Takeout** via [takeout.google.com](https://takeout.google.com), choosing "Add to Google Drive" as the delivery method. Google produces a set of `.zip` files in your Drive.

2. **`download-takeout.ps1`** — Download those `.zip` files from Google Drive to a local directory using [rclone](https://rclone.org/). Edit the variables at the top of the script to set your rclone remote name and local destination. Handles retries, rate limiting, and logging.

3. **`unpack-takeout.ps1`** — Extract all `.zip` files from the download directory into a single merged output directory. Google Takeout splits exports across multiple zips; this script unpacks them all into one tree, which becomes the source directory for ShardBox.

After unpacking, point `shardbox-scan --data` at the unpacked directory and proceed with the normal workflow.

### Prerequisites for Takeout scripts

- [rclone](https://rclone.org/) configured with a Google Drive remote (for `download-takeout.ps1`)
- PowerShell 5.1+ (ships with Windows)

## Requirements

- Python 3.12+
- [7-Zip](https://www.7-zip.org/) (`7z` on PATH)
- No Python package dependencies — stdlib only, no virtual environment needed

## Setup

No installation required. Run the scripts directly:

```
python shardbox-scan.py --data D:\takeout --workspace D:\shardbox-out
```

See [USE.md](USE.md) for step-by-step instructions.
