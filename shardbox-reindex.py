"""shardbox-reindex: One-time migration to fold disc numbers into the index.

Older workspaces kept disc assignment in a separate `disk_plan.json`. ShardBox
now stores it in the index itself (each entry's `disk`), so any single disc can
locate every file. This reads the existing index + plan and rewrites the index
with disc numbers — using the *existing* plan, so the result matches the discs
you already burned. Burn the rewritten index onto a disc (or keep it alongside
your archives) and future restores need only that one file.

    python shardbox-reindex.py --workspace D:\\shardbox-out
"""

import argparse
import sys
from pathlib import Path

from config import DISK_PLAN_FILENAME, INDEX_FILENAME
from models import read_json

# write_disks_into_index lives in the pack script (hyphenated module name).
from importlib import import_module
write_disks_into_index = import_module("shardbox-pack").write_disks_into_index


def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-reindex",
        description="Fold disc numbers from disk_plan.json into the index (one-time migration)",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Working directory containing index.jsonl and disk_plan.json")
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    index_path = workspace / INDEX_FILENAME
    plan_path = workspace / DISK_PLAN_FILENAME

    if not index_path.exists():
        print(f"ERROR: {index_path} not found.", file=sys.stderr)
        sys.exit(1)
    if not plan_path.exists():
        print(f"ERROR: {plan_path} not found. Nothing to migrate from.\n"
              f"(If you don't have the plan, re-run shardbox-pack to regenerate "
              f"disc assignments from the index.)", file=sys.stderr)
        sys.exit(1)

    plan = read_json(plan_path)
    unmapped = write_disks_into_index(index_path, plan)

    print(f"Stamped disc numbers into {index_path} from {plan_path.name} "
          f"({len(plan)} discs).")
    if unmapped:
        print(f"WARNING: {unmapped} file(s) could not be matched to a disc.")
    print("\nThe index now records where every file lives. Burn it onto a disc "
          "(or keep it with your archives) — it's the only file restore needs.")


if __name__ == "__main__":
    main()
