# How to Use ShardBox

## Prerequisites

- Python 3.12+
- `7z` on your PATH

All commands below assume you're running from the project root (`D:\dev\ShardBox`).

## Directory Options

Every command takes one or both option.

Here's how to remember the correct options and get them right.

- **`--workspace` (`-w`)** — Working directory for plans, indexes, and output `.7z` archives. Required for every step.
- **`--data` (`-d`)** — The source directory to be archived (e.g. extracted Google Takeout TARs). Only needed when ShardBox touches original files: **scan** and **archive**.

## Step 0: Get the uncompressed data into a single location

In order to help for doing Google Takeout, two scripts are at the root: download-takeout and unpack-takeout.

Download takes a directory and credential to google drive, and downloads the large tar files.

Unpack will take a set of google takeout tar files and uncompress them into one place

## Step 1: Scan

Build the master index of your source directory.

```
python shardbox-scan.py --data D:\takeout --workspace D:\shardbox-out
```

Produces:
- `index.jsonl` — every file with path, size, extension
- `type_summary.json` — bytes and count per extension

## Step 2: Estimate

Sample files and measure compression ratios.

```
python shardbox-estimate.py --workspace D:\shardbox-out
```

Produces:
- `ratio_table.json` — compression ratio per extension (0.0 = perfect compression, 1.0 = no compression)

Ratios are size-weighted: larger sampled files contribute proportionally more to the average, so a few large incompressible files won't be drowned out by many tiny compressible ones.

This step compresses sample files and can take a while depending on how many distinct extensions you have.

## Step 3: Pack

Assign directories to disks.

```
python shardbox-pack.py --workspace D:\shardbox-out
```

Produces:
- `disk_plan.json` — which directories go on which disk

Default target is 48 GB per disk (2 GB buffer under the 50 GB hard limit). Override with `--target-size <bytes>`.

## Step 4: Archive

Compress everything.

```
python shardbox-archive.py --data D:\takeout --workspace D:\shardbox-out
```

By default this deletes any existing `.7z` files in the workspace directory and creates `disk_0001.7z`, `disk_0002.7z`, etc.

To pick up where you left off (e.g. after a crash or error), pass `--resume`. This keeps existing archives and only compresses disks that don't already have a `.7z` file:

```
python shardbox-archive.py --data D:\takeout --workspace D:\shardbox-out --resume
```

If any archive exceeds 50 GB, the command fails and tells you which disk went over. Proceed to Step 5.

Override the hard limit with `--hard-limit <bytes>`.

## Step 5: Reconcile

Improve compression ratios using real data from completed archives. Works in two scenarios:

- **Archives too large** — estimates were too optimistic. Reconcile learns the real ratios, re-plans with smaller bins, and you re-run Step 4.
- **Archives too small** — estimates were too pessimistic. Reconcile tightens the ratios so future runs pack disks more efficiently.

```
python shardbox-reconcile.py --workspace D:\shardbox-out
```

This opens every `.7z` archive in the workspace and reads per-file compressed sizes (this can take a while for large archives). It computes actual compression ratios per extension, rewrites `ratio_table.json`, and re-runs bin packing to produce an updated `disk_plan.json`. It does not compress anything.

To preview changes without writing files:

```
python shardbox-reconcile.py --workspace D:\shardbox-out --dry-run
```

After reconciling, re-run Step 4 to compress with the new plan.

## Step 6: Validate

Verify that every source file is in exactly one archive and the index is correct.

```
python shardbox-validate.py --data D:\takeout --workspace D:\shardbox-out
```

This reads every archive's contents (this can take a while for large archives) and checks:

- Every file on disk is in the index, and vice versa
- Every file on disk is in exactly one archive (not missing, not duplicated)
- File sizes match between disk, index, and archives

Run this after archiving to confirm nothing was lost or duplicated before deleting the source files.

## Restoring Files

Browse the archived file tree and selectively restore files. Opens a graphical file browser (tkinter) where you can navigate directories, select files and folders with checkboxes, then extract them.

```
python shardbox-restore.py --workspace D:\shardbox-out --output D:\restored
```

The browser shows the full directory hierarchy with file counts and sizes. Click to toggle selection. After confirming, the tool determines which archives are needed, prompts for any that aren't in the workspace, extracts the files, and verifies sizes.

If `index.jsonl` is not in the workspace, the tool extracts it from the first available archive automatically. If `disk_plan.json` is missing, it falls back to scanning all available archives (slower).

To override the disk space check:

```
python shardbox-restore.py --workspace D:\shardbox-out --output D:\restored --force
```

## Quick Reference

```
python shardbox-scan.py      --data D:\takeout --workspace D:\shardbox-out
python shardbox-estimate.py  --workspace D:\shardbox-out
python shardbox-pack.py      --workspace D:\shardbox-out
python shardbox-archive.py   --data D:\takeout --workspace D:\shardbox-out
python shardbox-validate.py  --data D:\takeout --workspace D:\shardbox-out

# Restore:
python shardbox-restore.py  --workspace D:\shardbox-out --output D:\restored

# If over-limit:
python shardbox-reconcile.py --workspace D:\shardbox-out
python shardbox-archive.py   --data D:\takeout --workspace D:\shardbox-out
```

## Google Takeout Prep

If your source is Google Takeout:

1. Request a Takeout at [takeout.google.com](https://takeout.google.com), deliver to Google Drive
2. Edit and run `download-takeout.ps1` to pull the .zip files down via rclone
3. Edit and run `unpack-takeout.ps1` to extract all .zips into a single merged directory
4. Point `--data` at the unpacked directory for all ShardBox commands above
