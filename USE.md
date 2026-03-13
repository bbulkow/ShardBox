# How to Use ShardBox

## Prerequisites

- Python 3.12+
- `7z` on your PATH

All commands below assume you're running from the project root (`D:\dev\ShardBox`).

## Step 1: Scan

Build the master index of your source directory.

```
python shardbox-scan.py --source D:\takeout --output D:\shardbox-out
```

Produces:
- `index.jsonl` — every file with path, size, extension
- `type_summary.json` — bytes and count per extension

## Step 2: Estimate

Sample files and measure compression ratios.

```
python shardbox-estimate.py --output D:\shardbox-out
```

Produces:
- `ratio_table.json` — compression ratio per extension (0.0 = perfect compression, 1.0 = no compression)

This step compresses sample files and can take a while depending on how many distinct extensions you have.

## Step 3: Pack

Assign directories to disks.

```
python shardbox-pack.py --output D:\shardbox-out
```

Produces:
- `disk_plan.json` — which directories go on which disk

Default target is 48 GB per disk (2 GB buffer under the 50 GB hard limit). Override with `--target-size <bytes>`.

## Step 4: Archive

Compress everything.

```
python shardbox-archive.py --source D:\takeout --output D:\shardbox-out
```

This deletes any existing `.7z` files in the output directory and creates `disk_0001.7z`, `disk_0002.7z`, etc.

If any archive exceeds 50 GB, the command fails and tells you which disk went over. Proceed to Step 5.

Override the hard limit with `--hard-limit <bytes>`.

## Step 5: Reconcile (only if Step 4 failed)

Update estimates using the actual compressed sizes and re-plan.

```
python shardbox-reconcile.py --output D:\shardbox-out
```

This updates `ratio_table.json` and `disk_plan.json` but does not compress anything. Then re-run Step 4.

## Quick Reference

```
python shardbox-scan.py      --source D:\takeout --output D:\shardbox-out
python shardbox-estimate.py  --output D:\shardbox-out
python shardbox-pack.py      --output D:\shardbox-out
python shardbox-archive.py   --source D:\takeout --output D:\shardbox-out

# If over-limit:
python shardbox-reconcile.py --output D:\shardbox-out
python shardbox-archive.py   --source D:\takeout --output D:\shardbox-out
```

## Google Takeout Prep

If your source is Google Takeout:

1. Request a Takeout at [takeout.google.com](https://takeout.google.com), deliver to Google Drive
2. Edit and run `download-takeout.ps1` to pull the .zip files down via rclone
3. Edit and run `unpack-takeout.ps1` to extract all .zips into a single merged directory
4. Point `--source` at the unpacked directory for all ShardBox commands above
