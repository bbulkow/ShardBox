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

from config import INDEX_FILENAME, SEVEN_ZIP_CMD
from models import (
    FileEntry, fmt_bytes, read_index_entries, read_index_header,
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

    def __init__(self, root_node: DirNode, output_dir: Path | None = None,
                 default_output: Path | None = None):
        self.root_node = root_node
        self.selected: set[str] = set()
        self.result: set[str] | None = None  # None = cancelled
        # output_dir is None until the user (or --output) sets one; the effective
        # destination then falls back to default_output. main() reads output_dir
        # back after the window closes.
        self.output_dir: Path | None = output_dir
        self.default_output: Path = default_output or Path(".")
        self._node_map: dict[str, DirNode | FileEntry] = {}  # tree item id -> node
        self._path_map: dict[str, str] = {}  # tree item id -> full path
        self._children_loaded: set[str] = set()
        self._anchor_iid: str = ""  # last plain-clicked row, for shift-range select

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

        # Live indicator of which discs the current selection will require.
        disc_bar = ttk.Frame(self.win, padding=(5, 0))
        disc_bar.pack(fill=tk.X)
        self.discs_label = ttk.Label(disc_bar, text="Discs needed: none")
        self.discs_label.pack(side=tk.LEFT)

        # Tree frame
        tree_frame = ttk.Frame(self.win)
        tree_frame.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        self.tree = ttk.Treeview(
            tree_frame,
            columns=("check", "size", "count"),
            # "check" stays as an internal data column driving selection/partial
            # state, but is hidden via displaycolumns — the row highlight is the
            # visible selection indicator now. See _sync_highlight.
            displaycolumns=("size", "count"),
            # "none": we drive the row highlight ourselves so the colored rows
            # always match the real selection.
            selectmode="none",
        )
        self.tree.heading("#0", text="Name", anchor=tk.W)
        self.tree.heading("size", text="Size", anchor=tk.E)
        self.tree.heading("count", text="Files", anchor=tk.E)

        self.tree.column("#0", width=450, stretch=True)
        self.tree.column("size", width=100, stretch=False, anchor=tk.E)
        self.tree.column("count", width=80, stretch=False, anchor=tk.E)

        scrollbar = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # File-picker click semantics: plain = replace, Ctrl/Cmd = toggle one,
        # Shift = range. (On macOS, Control-click arrives as <Button-2> — the
        # secondary/context click — so Cmd is the additive modifier there.)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Control-Button-1>", self._on_ctrl_click)
        self.tree.bind("<Command-Button-1>", self._on_ctrl_click)  # mac
        self.tree.bind("<Shift-Button-1>", self._on_shift_click)
        self.tree.bind("<Button-3>", self._on_right_click)
        self.tree.bind("<Button-2>", self._on_right_click)  # mac context click
        self.tree.bind("<space>", self._on_space)
        self.tree.bind("<<TreeviewOpen>>", self._on_expand)

        # Right-click context menu (rebuilt per popup for the target row)
        self.menu = tk.Menu(self.win, tearoff=0)

        # Output destination row
        out_frame = ttk.Frame(self.win, padding=(5, 0))
        out_frame.pack(fill=tk.X)
        ttk.Button(out_frame, text="Set Output…",
                   command=self._set_output).pack(side=tk.RIGHT, padx=2)
        self.output_label = ttk.Label(out_frame, text="")
        self.output_label.pack(side=tk.LEFT)
        self._update_output_label()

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

    def _on_expand(self, event, iid: str | None = None) -> None:
        """Lazy-load children when a directory is expanded."""
        if iid is None:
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

        # Newly-revealed rows under a selected ancestor need their highlight.
        self._sync_highlight()

    def _on_click(self, event) -> None:
        """Plain click: select only the clicked row (replace selection)."""
        region = self.tree.identify_region(event.x, event.y)
        if region not in ("tree", "cell"):
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            # Click on empty space clears the selection, like a file picker.
            self._clear_selection()
            self._update_selected_label()
            self._sync_highlight()
            return
        # Let the disclosure triangle expand/collapse instead of selecting.
        if self.tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            return

        self._select_only(iid)

    def _on_ctrl_click(self, event) -> None:
        """Ctrl/Cmd click: additively toggle just the clicked row."""
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if self.tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            return
        self._anchor_iid = iid
        self._toggle(iid)
        return "break"

    def _on_shift_click(self, event) -> None:
        """Shift click: select the anchor..clicked range, replacing selection."""
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if self.tree.identify_element(event.x, event.y) == "Treeitem.indicator":
            return
        if not self._anchor_iid:
            self._select_only(iid)
            return

        rows = self._visible_rows()
        try:
            a = rows.index(self._anchor_iid)
            b = rows.index(iid)
        except ValueError:
            # Anchor isn't currently visible; treat as a fresh single selection.
            self._select_only(iid)
            return

        lo, hi = (a, b) if a <= b else (b, a)
        self._clear_selection()
        for row in rows[lo:hi + 1]:
            self._select_row(row)
        for row in rows[lo:hi + 1]:
            self._update_parent_checks(row)
        self._update_selected_label()
        self._sync_highlight()
        # Anchor stays put so the range can be re-extended from the same origin.

    def _on_space(self, event) -> None:
        """Toggle the focused row with the spacebar."""
        iid = self.tree.focus()
        if iid:
            self._anchor_iid = iid
            self._toggle(iid)
        return "break"

    def _on_right_click(self, event) -> None:
        """Pop up a context menu for the row under the cursor."""
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.focus(iid)
        self._show_menu(iid, event.x_root, event.y_root)

    def _visible_rows(self) -> list[str]:
        """All currently-visible rows (real, non-dummy) in display order."""
        rows: list[str] = []

        def walk(parent: str) -> None:
            for child in self.tree.get_children(parent):
                if self.tree.item(child, "text") == "":
                    continue  # dummy placeholder
                rows.append(child)
                if self.tree.item(child, "open"):
                    walk(child)

        walk("")
        return rows

    def _all_loaded_rows(self) -> list[str]:
        """Every loaded real row (open or collapsed), in tree order."""
        rows: list[str] = []

        def walk(parent: str) -> None:
            for child in self.tree.get_children(parent):
                if self.tree.item(child, "text") == "":
                    continue  # dummy placeholder
                rows.append(child)
                walk(child)

        walk("")
        return rows

    def _sync_highlight(self) -> None:
        """Make the colored (highlighted) rows exactly the fully-selected ones."""
        full = [iid for iid in self._all_loaded_rows()
                if self.tree.set(iid, "check") == self.CHECK_FULL]
        self.tree.selection_set(full)

    def _clear_selection(self) -> None:
        """Deselect everything and reset all loaded check marks."""
        self.selected.clear()
        for iid in self._all_loaded_rows():
            if self.tree.set(iid, "check") != self.CHECK_NONE:
                self._update_check(iid, self.CHECK_NONE)

    def _select_only(self, iid: str) -> None:
        """Replace the whole selection with just this row (plain-click)."""
        self._clear_selection()
        self._select_row(iid)
        self._anchor_iid = iid
        self._update_parent_checks(iid)
        self._update_selected_label()
        self._sync_highlight()

    def _select_row(self, iid: str) -> None:
        """Force a single row into the selected state (used by range select)."""
        path = self._path_map.get(iid, "")
        node = self._node_map.get(iid)
        if path in self.selected or self._is_ancestor_selected(path):
            return
        if isinstance(node, DirNode):
            self._remove_descendants(path)
            self.selected.add(path)
            self._update_check(iid, self.CHECK_FULL)
            self._update_children_check(iid, self.CHECK_FULL)
        elif isinstance(node, FileEntry):
            self.selected.add(path)
            self._update_check(iid, self.CHECK_FULL)

    def _show_menu(self, iid: str, x_root: int, y_root: int) -> None:
        path = self._path_map.get(iid, "")
        is_dir = isinstance(self._node_map.get(iid), DirNode)
        is_selected = path in self.selected or self._is_ancestor_selected(path)

        self.menu.delete(0, "end")
        if is_selected:
            self.menu.add_command(label="Deselect", command=lambda: self._menu_toggle(iid))
        else:
            self.menu.add_command(label="Select", command=lambda: self._menu_toggle(iid))
        if is_dir:
            self.menu.add_separator()
            self.menu.add_command(label="Expand", command=lambda: self._menu_expand(iid))
            self.menu.add_command(
                label="Collapse", command=lambda: self.tree.item(iid, open=False))
        self.menu.add_separator()
        self.menu.add_command(label="Select All", command=self._select_all)
        self.menu.add_command(label="Select None", command=self._select_none)
        self.menu.add_separator()
        self.menu.add_command(label="Restore Selected", command=self._restore)
        try:
            self.menu.tk_popup(x_root, y_root)
        finally:
            self.menu.grab_release()

    def _menu_toggle(self, iid: str) -> None:
        self._anchor_iid = iid
        self._toggle(iid)

    def _menu_expand(self, iid: str) -> None:
        self._on_expand(None, iid)  # lazy-load children
        self.tree.item(iid, open=True)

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
        self._sync_highlight()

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
        # Expand once and derive both the file/byte count and the disc set.
        files = expand_selected(self.root_node, self.selected)
        total_bytes = sum(f.size for f in files)
        self.selected_label.config(
            text=f"Selected: {len(files):,} files, {fmt_bytes(total_bytes)}")

        discs = sorted({f.disk for f in files if f.disk is not None})
        unassigned = sum(1 for f in files if f.disk is None)
        if not discs and not unassigned:
            self.discs_label.config(text="Discs needed: none")
        else:
            if discs:
                shown = ", ".join(f"{d:04d}" for d in discs)
                text = f"Discs needed ({len(discs)}): {shown}"
            else:
                text = "Discs needed: none"
            if unassigned:
                text += f"    —    {unassigned:,} file(s) with no disc (re-run pack)"
            self.discs_label.config(text=text)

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
        self._sync_highlight()

    def _select_none(self) -> None:
        self.selected.clear()
        for iid in self.tree.get_children(""):
            self._update_check(iid, self.CHECK_NONE)
            self._update_children_check(iid, self.CHECK_NONE)
        self._update_selected_label()
        self._sync_highlight()

    def _update_output_label(self) -> None:
        if self.output_dir is not None:
            self.output_label.config(text=f"Restore to:  {self.output_dir}")
        else:
            self.output_label.config(
                text=f"Restore to:  (not set — defaults to current directory "
                     f"'{self.default_output}')")

    def _set_output(self) -> None:
        chosen = filedialog.askdirectory(
            title="Choose restore destination",
            initialdir=str(self.output_dir or self.default_output),
        )
        if chosen:
            self.output_dir = Path(chosen).resolve()
            self._update_output_label()

    def _cancel(self) -> None:
        self.result = None
        self.win.destroy()

    def _restore(self) -> None:
        if not self.selected:
            messagebox.showinfo("Nothing selected", "Please select files or directories to restore.")
            return
        count, nbytes = self._count_selected()
        dest = self.output_dir or self.default_output
        suffix = "" if self.output_dir is not None else "  (default)"
        if not messagebox.askyesno(
            "Confirm restore",
            f"Restore {count:,} files ({fmt_bytes(nbytes)})\n\nto:  {dest}{suffix}"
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


def _extract_and_verify(
    archive_path: Path, files: list[FileEntry], output_dir: Path
) -> tuple[int, list[str]]:
    """Extract the given files from one archive and verify their sizes.

    Only the named files are pulled out — the archive is never copied whole.
    Returns (verified_count, error_messages).
    """
    errors: list[str] = []

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".txt", delete=False, encoding="utf-8"
    ) as lf:
        lf.write("\n".join(f.path for f in files))
        list_file = lf.name

    cmd = [SEVEN_ZIP_CMD, "x", str(archive_path), f"-o{output_dir}", f"@{list_file}", "-y"]
    print(f"  Extracting {len(files):,} file(s) from {archive_path.name}...")
    try:
        result = subprocess.run(cmd, stderr=subprocess.PIPE, text=True)
    finally:
        Path(list_file).unlink(missing_ok=True)

    if result.returncode != 0:
        msg = result.stderr.strip() if result.stderr else f"exit code {result.returncode}"
        errors.append(f"{archive_path.name}: 7z failed: {msg}")
        print(f"  ERROR: {msg}")
        return 0, errors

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
        print(f"  ... and {disk_errors - 5} more error(s)")

    if disk_errors:
        errors.append(f"{archive_path.name}: {disk_errors} verification error(s)")
    else:
        print(f"  OK: {len(files):,} file(s) verified")
    return len(files) - disk_errors, errors


def _locate_disc(
    dlg: "tk.Misc", workspace: Path, disk_num: int,
    nfiles: int, nbytes: int, last_dir: Path,
) -> tuple[Path | None, Path]:
    """Find disk_NNNN.7z: auto from workspace, else ask the user to browse.

    Returns (archive_path_or_None, updated_last_dir).
    """
    name = f"disk_{disk_num:04d}.7z"

    # Common case: the archive is sitting in the workspace already.
    cand = workspace / name
    if cand.is_file():
        return cand, last_dir

    while True:
        proceed = messagebox.askokcancel(
            f"Insert disc {disk_num:04d}",
            f"Disc {disk_num:04d} holds {nfiles:,} of your selected file(s) "
            f"({fmt_bytes(nbytes)}).\n\n"
            f"Insert it, then click OK to browse to it.\n"
            f"Click Cancel to skip this disc.",
        )
        if not proceed:
            return None, last_dir

        chosen = filedialog.askdirectory(
            title=f"Select the disc / folder containing {name}",
            initialdir=str(last_dir),
        )
        if not chosen:
            if messagebox.askyesno("Skip disc?", f"No folder chosen. Skip disc {disk_num:04d}?"):
                return None, last_dir
            continue

        folder = Path(chosen)
        last_dir = folder
        cand = folder / name
        if cand.is_file():
            return cand, last_dir
        messagebox.showwarning("Not found", f"{name} was not found in:\n{folder}")


def restore_by_disc(
    selected_files: list[FileEntry], workspace: Path, output_dir: Path, force: bool
) -> None:
    """Restore the selection, one disc at a time, reading the disc map from the
    index (each FileEntry's `disk`). Only the needed discs are requested, and
    only the selected files are extracted from each."""

    by_disk: dict[int, list[FileEntry]] = defaultdict(list)
    unassigned: list[FileEntry] = []
    for f in selected_files:
        if f.disk is None:
            unassigned.append(f)
        else:
            by_disk[f.disk].append(f)

    if unassigned:
        print(f"\nWARNING: {len(unassigned)} selected file(s) have no disc in the index "
              f"(was this index built before disc assignment? run shardbox-pack):")
        for f in unassigned[:10]:
            print(f"  {f.path}")
        if len(unassigned) > 10:
            print(f"  ... and {len(unassigned) - 10} more")

    total_files = len(selected_files) - len(unassigned)
    total_size = sum(f.size for f in selected_files if f.disk is not None)
    discs_needed = sorted(by_disk)

    print(f"\nRestore plan:")
    print(f"  {total_files:,} files, {fmt_bytes(total_size)}")
    print(f"  Discs needed ({len(discs_needed)}): "
          f"{', '.join(f'{d:04d}' for d in discs_needed)}")
    print(f"  Output: {output_dir}")

    output_dir.mkdir(parents=True, exist_ok=True)
    usage = shutil.disk_usage(output_dir)
    if total_size > usage.free:
        if force:
            print(f"  WARNING: only {fmt_bytes(usage.free)} free, proceeding anyway (--force)")
        else:
            print(f"\n  ERROR: need {fmt_bytes(total_size)} but only "
                  f"{fmt_bytes(usage.free)} free. Use --force to override.")
            sys.exit(1)

    # Hidden Tk root so the insert-disc dialogs work after the browser closed.
    dlg = tk.Tk()
    dlg.withdraw()

    errors: list[str] = []
    restored_count = 0
    last_dir = workspace
    for disk_num in discs_needed:
        files = by_disk[disk_num]
        disc_bytes = sum(f.size for f in files)
        print(f"\n--- Disc {disk_num:04d}: {len(files):,} file(s) ---")

        archive_path, last_dir = _locate_disc(
            dlg, workspace, disk_num, len(files), disc_bytes, last_dir)
        if archive_path is None:
            errors.append(f"disk_{disk_num:04d}.7z: skipped")
            print("  Skipped.")
            continue

        ok, errs = _extract_and_verify(archive_path, files, output_dir)
        restored_count += ok
        errors.extend(errs)

    dlg.destroy()

    print(f"\n{'=' * 50}")
    if errors:
        print(f"Restored {restored_count:,} of {total_files:,} files to {output_dir}")
        print(f"\nIssues:")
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
        description="Browse the index and restore selected files, one disc at a time",
    )
    parser.add_argument("--workspace", "-w", required=True, type=Path,
                        help="Directory containing index.jsonl (and/or archives)")
    parser.add_argument("--output", "-o", type=Path, default=None,
                        help="Output directory for restored files (default: current directory)")
    parser.add_argument("--force", action="store_true",
                        help="Proceed even if disk space appears insufficient")
    args = parser.parse_args()

    workspace: Path = args.workspace.resolve()
    # Default destination is the current directory (kept relative — no
    # machine-specific absolute path baked into the UI).
    default_output: Path = Path(".")
    # None unless --output was given; the user can also set it in the browser.
    initial_output: Path | None = args.output.resolve() if args.output else None

    if not workspace.is_dir():
        print(f"ERROR: workspace directory does not exist: {workspace}", file=sys.stderr)
        sys.exit(1)

    # Step 1: Find or extract the index — the single map of where everything is.
    index_path = find_or_extract_index(workspace)
    header = read_index_header(index_path)
    print(f"Index: {header.total_files:,} files, {fmt_bytes(header.total_bytes)}")
    print(f"Source was: {header.source}")

    # Step 2: Build the directory tree for browsing.
    print("Building file tree...")
    root = build_tree(index_path)
    print(f"Tree: {root.total_count:,} files in {len(root.dirs)} top-level directories")

    # Step 3: Browse and select.
    print("\nOpening file browser...")
    browser = RestoreBrowser(root, output_dir=initial_output, default_output=default_output)
    selected = browser.run()

    if selected is None:
        print("Cancelled.")
        sys.exit(0)
    if not selected:
        print("Nothing selected.")
        sys.exit(0)

    output_dir: Path = browser.output_dir or default_output
    print(f"Restoring to: {output_dir}")

    # Step 4: Expand selection to individual files and restore disc-by-disc.
    selected_files = expand_selected(root, selected)
    if not selected_files:
        print("No files matched the selection.")
        sys.exit(0)

    restore_by_disc(selected_files, workspace, output_dir, args.force)


if __name__ == "__main__":
    main()
