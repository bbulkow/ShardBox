# AGENTS.md

Orientation and working notes for AI coding agents (and humans) in this repo.

## ⚠️ Memory directive — read first

**Never store agent memory, notes, scratch state, or persistent context in a
hidden directory.** Do not write to `.claude/`, `.cursor/`, `.github/copilot`,
`.aider*`, or any dotfile/dot-directory for this purpose.

**All persistent agent memory lives in `AGENTS.md` at the repository root** (this
file). If something is worth remembering across sessions — a decision, a gotcha,
a convention, a TODO — append it to the [Working notes](#working-notes) section
below. One visible, version-controlled file. No hidden state, ever.

## What ShardBox is

ShardBox splits a large directory tree (hundreds of GB — e.g. an unpacked Google
Takeout) into multiple standalone `.7z` archives sized for fixed-capacity media
(default 50 GB Blu-ray discs). The core difficulty is that compressed size is
unknown until you compress, so the pipeline **estimates** per-extension
compression ratios, **bin-packs** directories into disk-sized bins (First Fit
Decreasing), **compresses**, and **reconciles** estimates from real data if
anything comes out over-limit. Each archive embeds the master index, so any
single disk can locate every file across the whole set. Files are then browsed
and pulled back out with **restore**.

See `README.md` for the design rationale and `USE.md` for the full workflow.

## Entry points

Each tool is a standalone script run directly with `python <script>.py`. Shared
code lives in two modules.

| Script | Role |
|--------|------|
| `shardbox-scan.py` | Walk source tree → `index.jsonl` + `type_summary.json` |
| `shardbox-estimate.py` | Sample files per extension → `ratio_table.json` |
| `shardbox-pack.py` | Bin-pack directories (FFD); stamp each file's `disk` into `index.jsonl` |
| `shardbox-archive.py` | Group the index by `disk`, compress each disc → `disk_NNNN.7z` (fails hard if over-limit) |
| `shardbox-reconcile.py` | Learn real ratios from archives, re-pack, re-stamp the index (no compression) |
| `shardbox-validate.py` | 3-way check: source ↔ index ↔ archives, incl. disc-assignment match |
| `shardbox-restore.py` | tkinter GUI to browse the index, then restore selected files one disc at a time |
| `shardbox-reindex.py` | One-time migration: fold an old `disk_plan.json` into the index |
| `config.py` | Shared constants: 7z command/args, disk limits, extension lists, filenames |
| `models.py` | `FileEntry` (incl. `disk`) / index header, JSONL & JSON I/O, disc resolution, 7z helpers |

PowerShell helpers `download-takeout.ps1` / `unpack-takeout.ps1` prep a Google
Takeout export into a single source directory.

## Conventions & constraints

- **Python 3.12+.** Uses modern syntax (`X | Y` unions, `dict[...]`).
- **Standard library only — no third-party dependencies, no virtualenv.** Keep
  it that way; adding a dependency is a deliberate decision, not a convenience.
- **7z must be on PATH.** Default command is `7z`; override with the
  `SHARDBOX_7Z_CMD` env var, and args with `SHARDBOX_7Z_ARGS` (see `config.py`).
- **Index paths are relative, forward-slash** (`papers finance/2023/foo.pdf`),
  regardless of OS. Don't introduce backslashes into stored paths.
- **The index is the single source of truth for where files live.** Each entry
  carries a `disk` number (null until `pack` assigns it). There is no separate
  plan file — `disk_plan.json` was removed. A copy of the index is embedded in
  every archive, so any one disc locates the whole set and restore needs only
  the index, never the full stack.
- **Ratio table is seeded, not required.** `config.SEED_RATIO_TABLE` is the
  checked-in repo-root `ratio_table.json`. `load_ratio_table()` resolves
  workspace → seed → built-in `DEFAULT_RATIO`, so `pack` never errors on a
  missing table and `estimate` is optional. `estimate`/`reconcile` merge their
  measurements over the seed and, with `--save-seed`, accumulate back into the
  repo-root baseline for check-in.
- **Decimal (SI) gigabytes** everywhere: 1 GB = 1,000,000,000 bytes (media
  units). Never size archives in 1024³ "GB". See README "A Note on Gigabytes".
- **No build system.** Run scripts directly; there is nothing to compile.
- The `restore` GUI uses tkinter and is **desktop-only (Mac/PC)**. The CLI
  engine itself is portable (e.g. Termux on Android with `p7zip`); tkinter is
  the only piece that won't run there.

## How to run

```
python shardbox-scan.py      --data D:\takeout --workspace D:\shardbox-out
python shardbox-estimate.py  --workspace D:\shardbox-out
python shardbox-pack.py      --workspace D:\shardbox-out
python shardbox-archive.py   --data D:\takeout --workspace D:\shardbox-out
python shardbox-validate.py  --data D:\takeout --workspace D:\shardbox-out

# Restore (GUI):
python shardbox-restore.py   --workspace D:\shardbox-out --output D:\restored

# If an archive came out over-limit, reconcile and re-archive:
python shardbox-reconcile.py --workspace D:\shardbox-out
python shardbox-archive.py   --data D:\takeout --workspace D:\shardbox-out
```

`--workspace` (`-w`) holds plans/indexes/archives and is required everywhere.
`--data` (`-d`) is the source tree, needed only by **scan** and **archive**.

## Working notes

Append durable, cross-session context here (newest first).

- 2026-06-01: **Ratio table is now seeded from a checked-in baseline.** The
  repo-root `ratio_table.json` (`config.SEED_RATIO_TABLE`) is the default;
  `models.load_ratio_table` falls back workspace → seed → defaults so `pack`
  never errors and `estimate` is optional. `estimate`/`reconcile` merge over the
  seed (`models.merge_ratio_tables`) and `--save-seed` writes the accumulated
  table back to the repo root to commit. The restore GUI also shows a live
  "Discs needed" indicator derived from each selected file's index `disk`.
- 2026-06-01: **Unified the index — disc location now lives in `index.jsonl`,
  `disk_plan.json` is gone.** `FileEntry` gained a `disk` field; `pack` stamps
  it (via `write_disks_into_index`); `archive` groups the index by `disk` and
  compresses explicit file lists (this removed the split-directory special-case
  and the prefix-matching `resolve_disk` guesswork from restore); `restore`
  reads `disk` straight from the index and asks for only the needed discs, one
  at a time; `reconcile` re-stamps the index; `validate` cross-checks that each
  file sits in the disc its index claims. `shardbox-reindex.py` migrates older
  workspaces (existing index + plan → unified index). NOTE: archive/reconcile
  were logic-reviewed and unit-tested on the data layer but NOT run end-to-end
  with real 7z + data — verify a small archive→validate→restore cycle.
- 2026-06-01: `shardbox-restore.py` selection UX modernized to standard
  file-picker semantics — plain click selects only that row (replace),
  Ctrl/Cmd-click additively toggles one row, Shift-click selects the
  anchor..clicked range (replace), clicking empty space clears. Right-click
  context menu and spacebar-toggle also present. The row highlight is driven by
  `_sync_highlight` to always equal the fully-selected (☑) rows. Selection of
  record is `RestoreBrowser.selected` (a set of paths); `selectmode="none"` so
  tkinter never manages its own highlight.
