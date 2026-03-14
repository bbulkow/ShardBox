"""shardbox-restore: Browse archived files and restore selected items."""

import argparse
import shutil
import subprocess
import sys
import tempfile
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from config import DISK_PLAN_FILENAME, INDEX_FILENAME, SEVEN_ZIP_CMD
from models import (
    FileEntry, fmt_bytes, list_archive_contents,
    read_index_entries, read_index_header, read_json,
)


# ---------------------------------------------------------------------------
# Directory tree built from the flat index
# ---------------------------------------------------------------------------

@dataclass
class DirNode:
    """A node in the virtual directory tree."""
    name: str
    files: dict[str, FileEntry] = field(default_factory=dict)
    dirs: dict[str, "DirNode"] = field(default_factory=dict)
    total_size: int = 0
    total_count: int = 0


def build_tree(index_path: Path) -> DirNode:
    """Parse the index into a navigable directory tree."""
    root = DirNode(name="")

    for entry in read_index_entries(index_path):
        parts = entry.path.split("/")
        node = root
        # Walk/create intermediate directories
        for dirname in parts[:-1]:
            if dirname not in node.dirs:
                node.dirs[dirname] = DirNode(name=dirname)
            node = node.dirs[dirname]
        # Insert file at leaf
        node.files[parts[-1]] = entry

    _aggregate(root)
    return root


def _aggregate(node: DirNode) -> None:
    """Bottom-up aggregation of size and count."""
    size = sum(f.size for f in node.files.values())
    count = len(node.files)
    for child in node.dirs.values():
        _aggregate(child)
        size += child.total_size
        count += child.total_count
    node.total_size = size
    node.total_count = count


# ---------------------------------------------------------------------------
# Archive mapping: file path -> disk number
# ---------------------------------------------------------------------------

def build_archive_map_from_plan(plan: list[dict]) -> dict[str, int]:
    """Build prefix -> disk_number map from disk_plan.json."""
    mapping: dict[str, int] = {}
    for disk in plan:
        for p in disk["paths"]:
            mapping[p] = disk["disk_number"]
    return mapping


def resolve_disk(file_path: str, archive_map: dict[str, int]) -> int | None:
    """Find which disk holds a file by longest prefix match."""
    parts = file_path.split("/")
    # Try longest prefix first, then shorter
    for depth in range(len(parts) - 1, 0, -1):
        prefix = "/".join(parts[:depth])
        if prefix in archive_map:
            return archive_map[prefix]
    # Root-level files
    if "" in archive_map:
        return archive_map[""]
    return None


def build_archive_map_by_scanning(workspace: Path) -> dict[str, int]:
    """Fallback: scan all archives to build a direct file -> disk map."""
    mapping: dict[str, int] = {}
    archives = sorted(workspace.glob("disk_*.7z"))
    if not archives:
        return mapping
    print(f"No disk plan found. Scanning {len(archives)} archive(s) to build file map...")
    print("(This may take a while for large archives.)")
    for archive_path in archives:
        stem = archive_path.stem
        try:
            disk_num = int(stem.split("_")[1])
        except (IndexError, ValueError):
            continue
        print(f"  Scanning {archive_path.name}...", end="", flush=True)
        try:
            entries = list_archive_contents(archive_path)
            entries = [e for e in entries if e["path"] != INDEX_FILENAME]
            for e in entries:
                path = e["path"].replace("\\", "/")
                mapping[path] = disk_num
            print(f" {len(entries)} files")
        except RuntimeError as ex:
            print(f" ERROR: {ex}")
    return mapping


# ---------------------------------------------------------------------------
# Selection helpers
# ---------------------------------------------------------------------------

def expand_selected(root: DirNode, selected: set[str]) -> list[FileEntry]:
    """Flatten the selection set into a list of individual FileEntry objects."""
    result: list[FileEntry] = []
    _expand_node(root, "", selected, result)
    return result


def _expand_node(node: DirNode, path_prefix: str, selected: set[str],
                 result: list[FileEntry]) -> None:
    for fname, entry in node.files.items():
        if entry.path in selected:
            result.append(entry)
        elif path_prefix in selected and path_prefix != "":
            result.append(entry)
        else:
            # Check if any ancestor directory is selected
            parts = entry.path.split("/")
            for depth in range(1, len(parts)):
                if "/".join(parts[:depth]) in selected:
                    result.append(entry)
                    break
    for dname, child in node.dirs.items():
        child_path = f"{path_prefix}/{dname}".lstrip("/") if path_prefix else dname
        _expand_node(child, child_path, selected, result)


# ---------------------------------------------------------------------------
# Tkinter tree browser
# ---------------------------------------------------------------------------

class RestoreBrowser:
    """Tkinter-based file tree browser with checkbox selection."""

    CHECK_NONE = "\u2610"    # ☐
    CHECK_PARTIAL = "\u25A3"  # ▣
    CHECK_FULL = "\u2611"    # ☑

    def __init__(self, root_node: DirNode):
        self.root_node = root_node
        self.selected: set[str] = set()
        self.result: set[str] | None = None  # None = cancelled
        self._node_map: dict[str, DirNode | FileEntry] = {}  # tree item id -> node
        self._path_map: dict[str, str] = {}  # tree item id -> full path
        self._children_loaded: set[str] = set()

        self.win = tk.Tk()
        self.win.title("ShardBox Restore — Select files to restore")
        self.win.geometry("900x600")
        self.win.minsize(700, 400)

        self._build_ui()
        self._populate_root()

    def _build_ui(self) -> None:
        # Top frame with info
        top = ttk.Frame(self.win, padding=5)
        top.pack(fill=tk.X)

        ttk.Label(top, text=f"Total: {self.root_node.total_count:,} files, "
                  f"{fmt_bytes(self.root_node.total_size)}").pack(side=tk.LEFT)

        self.selected_label = ttk.Label(top, text="Selected: 0 files, 0 B")
        self.selected_label.pack(side=tk.RIGHT)

        # Tree frame
        tree_frame = ttk.Frame(self.win)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.tree = ttk.Treeview(
            tree_frame,
            columns=("check", "size", "count"),
            selectmode="none",
        )
        self.tree.heading("#0", text="Name", anchor=tk.W)
        self.tree.heading("check", text="", anchor=tk.CENTER)
        self.tree.heading("size", text="Size", anchor=tk.E)
        self.tree.heading("count", text="Files", anchor=tk.E)

        self.tree.column("#0", width=450, stretch=True)
        self.tree.column("check", width=30, stretch=False, anchor=tk.CENTER)
        self.tree.column("size", width=100, stretch=False, anchor=tk.E)
        self.tree.column("count", width=80, stretch=False, anchor=tk.E)

        scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<<TreeviewOpen>>", self._on_expand)

        # Button frame
        btn_frame = ttk.Frame(self.win, padding=5)
        btn_frame.pack(fill=tk.X)

        ttk.Button(btn_frame, text="Select All", command=self._select_all).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text="Select None", command=self._select_none).pack(side=tk.LEFT, padx=2)
        ttk.Button(btn_frame, text="Cancel", command=self._cancel).pack(side=tk.RIGHT, padx=2)
        self.restore_btn = ttk.Button(btn_frame, text="Restore Selected", command=self._restore)
        self.restore_btn.pack(side=tk.RIGHT, padx=2)

    def _populate_root(self) -> None:
        """Add top-level directories and files to the tree."""
        for dname in sorted(self.root_node.dirs):
            child = self.root_node.dirs[dname]
            iid = self._insert_dir("", dname, child)
            # Add a dummy child so the expand arrow appears
            self.tree.insert(iid, "end", text="")

        for fname in sorted(self.root_node.files):
            entry = self.root_node.files[fname]
            self._insert_file("", fname, entry)

    def _insert_dir(self, parent_iid: str, name: str, node: DirNode) -> str:
        path = f"{self._path_map.get(parent_iid, '')}/{name}".lstrip("/") if parent_iid else name
        iid = self.tree.insert(
            parent_iid, "end",
            text=f"\U0001F4C1 {name}",
            values=(self.CHECK_NONE, fmt_bytes(node.total_size), f"{node.total_count:,}"),
        )
        self._node_map[iid] = node
        self._path_map[iid] = path
        return iid

    def _insert_file(self, parent_iid: str, name: str, entry: FileEntry) -> str:
        iid = self.tree.insert(
            parent_iid, "end",
            text=f"  {name}",
            values=(self.CHECK_NONE, fmt_bytes(entry.size), ""),
        )
        self._node_map[iid] = entry
        self._path_map[iid] = entry.path
        return iid

    def _on_expand(self, event) -> None:
        """Lazy-load children when a directory is expanded."""
        iid = self.tree.focus()
        if iid in self._children_loaded:
            return
        self._children_loaded.add(iid)

        # Remove dummy children
        for child in self.tree.get_children(iid):
            if self.tree.item(child, "text") == "":
                self.tree.delete(child)

        node = self._node_map.get(iid)
        if not isinstance(node, DirNode):
            return

        for dname in sorted(node.dirs):
            child_node = node.dirs[dname]
            child_iid = self._insert_dir(iid, dname, child_node)
            # Add dummy for further expansion
            if child_node.dirs or child_node.files:
                self.tree.insert(child_iid, "end", text="")
            # If this path is selected, mark children too
            child_path = self._path_map[child_iid]
            if self._is_ancestor_selected(child_path):
                self._update_check(child_iid, self.CHECK_FULL)

        for fname in sorted(node.files):
            entry = node.files[fname]
            child_iid = self._insert_file(iid, fname, entry)
            if self._is_ancestor_selected(entry.path):
                self._update_check(child_iid, self.CHECK_FULL)

    def _on_click(self, event) -> None:
        """Toggle selection on click."""
        region = self.tree.identify_region(event.x, event.y)
        if region not in ("tree", "cell"):
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        # Only toggle if clicking on the check column or the tree column
        col = self.tree.identify_column(event.x)
        # #0 is tree column, #1 is check column
        if col not in ("#0", "#1"):
            return

        self._toggle(iid)

    def _toggle(self, iid: str) -> None:
        """Toggle selection state of an item."""
        path = self._path_map.get(iid, "")
        node = self._node_map.get(iid)

        if isinstance(node, DirNode):
            if path in self.selected:
                # Deselect this dir and any descendants
                self.selected.discard(path)
                self._remove_descendants(path)
                self._update_check(iid, self.CHECK_NONE)
                self._update_children_check(iid, self.CHECK_NONE)
            else:
                # Select entire directory
                self._remove_descendants(path)
                self.selected.add(path)
                self._update_check(iid, self.CHECK_FULL)
                self._update_children_check(iid, self.CHECK_FULL)
        elif isinstance(node, FileEntry):
            if path in self.selected:
                self.selected.discard(path)
                self._update_check(iid, self.CHECK_NONE)
            elif self._is_ancestor_selected(path):
                # Already included via parent — do nothing visible but could deselect
                # For simplicity, ignore (user should deselect parent first)
                return
            else:
                self.selected.add(path)
                self._update_check(iid, self.CHECK_FULL)

        # Update parent check states
        self._update_parent_checks(iid)
        self._update_selected_label()

    def _remove_descendants(self, path: str) -> None:
        """Remove any selected paths that are descendants of the given path."""
        prefix = path + "/"
        to_remove = {p for p in self.selected if p.startswith(prefix)}
        self.selected -= to_remove

    def _is_ancestor_selected(self, path: str) -> bool:
        """Check if any ancestor directory of this path is selected."""
        parts = path.split("/")
        for depth in range(1, len(parts)):
            if "/".join(parts[:depth]) in self.selected:
                return True
        return False

    def _update_check(self, iid: str, mark: str) -> None:
        self.tree.set(iid, "check", mark)

    def _update_children_check(self, iid: str, mark: str) -> None:
        """Recursively update check marks on loaded children."""
        for child in self.tree.get_children(iid):
            if self.tree.item(child, "text") == "":
                continue  # dummy
            self._update_check(child, mark)
            self._update_children_check(child, mark)

    def _update_parent_checks(self, iid: str) -> None:
        """Walk up the tree updating parent check indicators."""
        parent = self.tree.parent(iid)
        while parent:
            parent_path = self._path_map.get(parent, "")
            if parent_path in self.selected:
                break  # Parent is fully selected already

            children = self.tree.get_children(parent)
            real_children = [c for c in children if self.tree.item(c, "text") != ""]
            if not real_children:
                break

            all_checked = all(
                self.tree.set(c, "check") == self.CHECK_FULL for c in real_children
            )
            any_checked = any(
                self.tree.set(c, "check") in (self.CHECK_FULL, self.CHECK_PARTIAL)
                for c in real_children
            )

            if all_checked:
                self._update_check(parent, self.CHECK_FULL)
            elif any_checked:
                self._update_check(parent, self.CHECK_PARTIAL)
            else:
                self._update_check(parent, self.CHECK_NONE)

            parent = self.tree.parent(parent)

    def _count_selected(self) -> tuple[int, int]:
        """Count total selected files and bytes."""
        files = expand_selected(self.root_node, self.selected)
        total_bytes = sum(f.size for f in files)
        return len(files), total_bytes

    def _update_selected_label(self) -> None:
        count, nbytes = self._count_selected()
        self.selected_label.config(text=f"Selected: {count:,} files, {fmt_bytes(nbytes)}")

    def _select_all(self) -> None:
        # Select all top-level dirs and root files
        self.selected.clear()
        for dname in self.root_node.dirs:
            self.selected.add(dname)
        for fname, entry in self.root_node.files.items():
            self.selected.add(entry.path)
        # Update all visible checkmarks
        for iid in self.tree.get_children(""):
            self._update_check(iid, self.CHECK_FULL)
            self._update_children_check(iid, self.CHECK_FULL)
        self._update_selected_label()

    def _select_none(self) -> None:
        self.selected.clear()
        for iid in self.tree.get_children(""):
            self._update_check(iid, self.CHECK_NONE)
            self._update_children_check(iid, self.CHECK_NONE)
        self._update_selected_label()

    def _cancel(self) -> None:
        self.result = None
        self.win.destroy()

    def _restore(self) -> None:
        if not self.selected:
            messagebox.showinfo("Nothing selected", "Please select files or directories to restore.")
            return
        count, nbytes = self._count_selected()
        if not messagebox.askyesno(
            "Confirm restore",
            f"Restore {count:,} files ({fmt_bytes(nbytes)})?"
        ):
            return
        self.result = set(self.selected)
        self.win.destroy()

    def run(self) -> set[str] | None:
        """Show the browser and return the selected paths, or None if cancelled."""
        self.win.mainloop()
        return self.result


# ---------------------------------------------------------------------------
# Extraction workflow (terminal-based)
# ---------------------------------------------------------------------------

def find_or_extract_index(workspace: Path) -> Path:
    """Find index.jsonl in workspace, or extract it from the first archive."""
    index_path = workspace / INDEX_FILENAME
    if index_path.exists():
        return index_path

    archives = sorted(workspace.glob("disk_*.7z"))
    if not archives:
        print(f"ERROR: no {INDEX_FILENAME} and no archives found in {workspace}", file=sys.stderr)
        sys.exit(1)

    print(f"{INDEX_FILENAME} not found in workspace. Extracting from {archives[0].name}...")
    cmd = [SEVEN_ZIP_CMD, "e", str(archives[0]), f"-o{workspace}", INDEX_FILENAME, "-y"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0 or not index_path.exists():
        print(f"ERROR: failed to extract {INDEX_FILENAME}: {result.stderr.strip()}", file=sys.stderr)
        sys.exit(1)

    print(f"Extracted {INDEX_FILENAME}")
    return index_path


def locate_archive(workspace: Path, disk_num: int) -> Path | None:
    """Find an archive file, prompting the user if not in workspace."""
    name = f"disk_{disk_num:04d}.7z"
    path = workspace / name
    if path.exists():
        return path

    print(f"\n  Archive {name} not found in workspace.")
    while True:
        try:
            user_input = input(f"  Enter path to {name} (or 'skip' to skip this archive): ").strip()
        except (EOFError, KeyboardInterrupt):
            return None

        if user_input.lower() == "skip":
            return None

        candidate = Path(user_input)
        # Accept a directory containing the file, or the file itself
        if candidate.is_dir():
            candidate = candidate / name
        if candidate.is_file():
            return candidate

        print(f"  Not found: {candidate}")


def execute_restore(
    selected_files: list[FileEntry],
    archive_map: dict[str, int],
    is_direct_map: bool,
    workspace: Path,
    output_dir: Path,
    force: bool,
) -> None:
    """Group files by archive and extract them."""

    # Group by disk
    files_by_disk: dict[int, list[FileEntry]] = defaultdict(list)
    unmapped: list[FileEntry] = []

    for entry in selected_files:
        if is_direct_map:
            # Direct file->disk mapping (from scanning archives)
            disk = archive_map.get(entry.path)
        else:
            disk = resolve_disk(entry.path, archive_map)

        if disk is not None:
            files_by_disk[disk].append(entry)
        else:
            unmapped.append(entry)

    if unmapped:
        print(f"\nWARNING: {len(unmapped)} file(s) could not be mapped to any archive:")
        for f in unmapped[:10]:
            print(f"  {f.path}")
        if len(unmapped) > 10:
            print(f"  ... and {len(unmapped) - 10} more")

    total_size = sum(f.size for f in selected_files)
    total_files = len(selected_files)
    disks_needed = sorted(files_by_disk.keys())

    print(f"\nRestore summary:")
    print(f"  {total_files:,} files, {fmt_bytes(total_size)}")
    print(f"  Archives needed: {', '.join(f'disk_{d:04d}.7z' for d in disks_needed)}")
    print(f"  Output: {output_dir}")

    # Check disk space
    output_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(output_dir)
    print(f"  Available space: {fmt_bytes(usage.free)}")
    print(f"  Required space:  {fmt_bytes(total_size)}")

    if total_size > usage.free:
        if force:
            print(f"  WARNING: insufficient space, proceeding anyway (--force)")
        else:
            print(f"\n  ERROR: not enough disk space. Use --force to override.")
            sys.exit(1)

    # Extract from each archive
    errors: list[str] = []
    restored_count = 0

    for disk_num in disks_needed:
        files = files_by_disk[disk_num]
        archive_name = f"disk_{disk_num:04d}.7z"
        print(f"\n--- {archive_name}: {len(files)} files ---")

        archive_path = locate_archive(workspace, disk_num)
        if archive_path is None:
            errors.append(f"{archive_name}: skipped (not available)")
            print(f"  Skipped.")
            continue

        # Write file list to temp file (7z @listfile pattern)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".txt", delete=False, encoding="utf-8"
        ) as lf:
            lf.write("\n".join(f.path for f in files))
            list_file = lf.name

        cmd = [SEVEN_ZIP_CMD, "x", str(archive_path), f"-o{output_dir}", f"@{list_file}", "-y"]
        print(f"  Extracting...")

        try:
            result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True)
        finally:
            Path(list_file).unlink(missing_ok=True)

        if result.returncode != 0:
            err_msg = result.stderr.strip() if result.stderr else f"exit code {result.returncode}"
            errors.append(f"{archive_name}: 7z failed: {err_msg}")
            print(f"  ERROR: {err_msg}")
            continue

        # Verify extracted files
        disk_errors = 0
        for f in files:
            extracted = output_dir / f.path
            if not extracted.exists():
                disk_errors += 1
                if disk_errors <= 5:
                    print(f"  MISSING: {f.path}")
            elif extracted.stat().st_size != f.size:
                disk_errors += 1
                if disk_errors <= 5:
                    print(f"  SIZE MISMATCH: {f.path} "
                          f"(expected {f.size}, got {extracted.stat().st_size})")

        if disk_errors > 5:
            print(f"  ... and {disk_errors - 5} more errors")

        if disk_errors > 0:
            errors.append(f"{archive_name}: {disk_errors} verification error(s)")
        else:
            print(f"  OK: {len(files)} files verified")

        restored_count += len(files) - disk_errors

    # Summary
    print(f"\n{'=' * 50}")
    if errors:
        print(f"Restored {restored_count:,} of {total_files:,} files to {output_dir}")
        print(f"\nErrors:")
        for e in errors:
            print(f"  {e}")
    else:
        print(f"Restored {restored_count:,} files ({fmt_bytes(total_size)}) to {output_dir}")
        print("All files verified.")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        prog="shardbox-restore",
        description="Browse archived files and restore selected items",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Directory containing archives and/or index.jsonl")
    parser.add_argument("--output", "-o", type=Path, default=None,
                        help="Output directory for restored files (default: ./restored)")
    parser.add_argument("--force", action="store_true",
                        help="Proceed even if disk space appears insufficient")
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    output_dir: Path = (args.output or Path("./restored")).resolve()

    if not workspace.is_dir():
        print(f"ERROR: workspace directory does not exist: {workspace}", file=sys.stderr)
        sys.exit(1)

    # Step 1: Find or extract index
    index_path = find_or_extract_index(workspace)
    header = read_index_header(index_path)
    print(f"Index: {header.total_files:,} files, {fmt_bytes(header.total_bytes)}")
    print(f"Source was: {header.source}")

    # Step 2: Build directory tree
    print("Building file tree...")
    root = build_tree(index_path)
    print(f"Tree: {root.total_count:,} files in {len(root.dirs)} top-level directories")

    # Step 3: Load archive map
    plan_path = workspace / DISK_PLAN_FILENAME
    is_direct_map = False
    if plan_path.exists():
        plan = read_json(plan_path)
        archive_map = build_archive_map_from_plan(plan)
        print(f"Disk plan: {len(plan)} disks")
    else:
        archive_map = build_archive_map_by_scanning(workspace)
        is_direct_map = True
        if not archive_map:
            print("WARNING: no archive map available. File-to-disk mapping may fail.",
                  file=sys.stderr)

    # Step 4: Browse and select
    print("\nOpening file browser...")
    browser = RestoreBrowser(root)
    selected = browser.run()

    if selected is None:
        print("Cancelled.")
        sys.exit(0)

    if not selected:
        print("Nothing selected.")
        sys.exit(0)

    # Step 5: Expand selections and extract
    selected_files = expand_selected(root, selected)
    if not selected_files:
        print("No files matched the selection.")
        sys.exit(0)

    execute_restore(selected_files, archive_map, is_direct_map, workspace, output_dir, args.force)


if __name__ == "__main__":
    main()
