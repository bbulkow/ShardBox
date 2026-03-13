# How to Use ShardBox

## Prerequisites

```
uv sync
```

Ensure `7z` is on your PATH.

## Step 1: Scan

Build the master index of your source directory.

```
uv run shardbox-scan --source D:\takeout --output D:\shardbox-out
```

Produces:
- `index.jsonl` — every file with path, size, extension
- `type_summary.json` — bytes and count per extension

## Step 2: Estimate

Sample files and measure compression ratios.

```
uv run shardbox-estimate --output D:\shardbox-out
```

Produces:
- `ratio_table.json` — compression ratio per extension (0.0 = perfect compression, 1.0 = no compression)

This step compresses sample files and can take a while depending on how many distinct extensions you have.

## Step 3: Pack

Assign directories to disks.

```
uv run shardbox-pack --output D:\shardbox-out
```

Produces:
- `disk_plan.json` — which directories go on which disk

Default target is 48 GB per disk (2 GB buffer under the 50 GB hard limit). Override with `--target-size <bytes>`.

## Step 4: Archive

Compress everything.

```
uv run shardbox-archive --source D:\takeout --output D:\shardbox-out
```

This deletes any existing `.7z` files in the output directory and creates `disk_0001.7z`, `disk_0002.7z`, etc.

If any archive exceeds 50 GB, the command fails and tells you which disk went over. Proceed to Step 5.

Override the hard limit with `--hard-limit <bytes>`.

## Step 5: Reconcile (only if Step 4 failed)

Update estimates using the actual compressed sizes and re-plan.

```
uv run shardbox-reconcile --output D:\shardbox-out
```

This updates `ratio_table.json` and `disk_plan.json` but does not compress anything. Then re-run Step 4.

## Quick Reference

```
uv run shardbox-scan      --source D:\takeout --output D:\shardbox-out
uv run shardbox-estimate  --output D:\shardbox-out
uv run shardbox-pack      --output D:\shardbox-out
uv run shardbox-archive   --source D:\takeout --output D:\shardbox-out

# If over-limit:
uv run shardbox-reconcile --output D:\shardbox-out
uv run shardbox-archive   --source D:\takeout --output D:\shardbox-out
```

## Google Takeout Prep

If your source is Google Takeout:

1. Request a Takeout at [takeout.google.com](https://takeout.google.com), deliver to Google Drive
2. Edit and run `download-takeout.ps1` to pull the .zip files down via rclone
3. Edit and run `unpack-takeout.ps1` to extract all .zips into a single merged directory
4. Point `--source` at the unpacked directory for all ShardBox commands above
