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

## Step 2: Estimate (optional)

Sample files and measure compression ratios.

```
python shardbox-estimate.py --workspace D:\shardbox-out
```

Produces `ratio_table.json` in the workspace — compression ratio per extension (0.0 = perfect compression, 1.0 = no compression). Ratios are size-weighted: larger sampled files contribute proportionally more to the average, so a few large incompressible files won't be drowned out by many tiny compressible ones.

This step compresses sample files and can take a while depending on how many distinct extensions you have.

### The ratio-table seed

Compression ratios are largely project-independent (a `.jpg` is incompressible no matter whose archive it's in), so ShardBox keeps a **checked-in baseline** at the repo root, `ratio_table.json`. It's used as the default when a workspace has no table of its own, which means:

- **You can skip estimate entirely** — `pack` falls back to the seed, and if there's no seed either, to a built-in default ratio (it never errors on a missing table).
- When you *do* run estimate (or reconcile), this run's measurements are **merged over the seed**: extensions you measured win, extensions the seed already knew are kept. The result lands in the workspace.
- To grow the shared baseline, add `--save-seed` to `estimate` or `reconcile`. That accumulates the merged table back into the repo-root `ratio_table.json` so you can commit an ever-improving default for future jobs.

```
# refine ratios from this project and update the checked-in baseline:
python shardbox-estimate.py  --workspace D:\shardbox-out --save-seed
```

> **Migrating an older workspace?** If you have archives that were packed before the index carried disc numbers (you'll have a `disk_plan.json`), run `python shardbox-reindex.py --workspace D:\shardbox-out` once. It folds the disc numbers from the plan into the index so a single disc can locate everything. Burn the updated index onto a disc, or keep it with your archives.

## Step 3: Pack

Assign directories to disks.

```
python shardbox-pack.py --workspace D:\shardbox-out
```

This stamps a `disk` number into every entry of `index.jsonl` — the index becomes the single record of which disc each file lives on. There is no separate plan file.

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

This opens every `.7z` archive in the workspace and reads per-file compressed sizes (this can take a while for large archives). It computes actual compression ratios per extension, rewrites the workspace `ratio_table.json`, and re-runs bin packing to re-stamp the disc numbers in `index.jsonl`. It does not compress anything. These are the most accurate ratios you can get (measured from real archives), so this is the best moment to update the shared baseline — add `--save-seed` to accumulate them into the checked-in repo-root `ratio_table.json`.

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

Browse the archived file tree and selectively restore files. Opens a graphical file browser (tkinter) where you navigate directories and select files/folders (file-picker style: click to select, Ctrl/Cmd-click to add, Shift-click for a range, right-click for a menu), then restore them.

```
python shardbox-restore.py --workspace D:\shardbox-out --output D:\restored
```

You only need the **index** to browse — point `--workspace` at the folder holding `index.jsonl` (a copy is on every disc). `--output` is where files land (defaults to the current directory; you can also set it with the **Set Output…** button).

Because the index records each file's disc number, the tool figures out exactly which discs your selection needs and asks for them **one at a time**. If an archive isn't already in the workspace, it prompts you to insert that disc and browse to it. It extracts only the files you selected straight from each disc — it never copies a whole disc — and verifies sizes. Insert only the discs it asks for; it stops once everything is restored.

If `index.jsonl` isn't in the workspace, the tool extracts it from the first available archive automatically.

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
