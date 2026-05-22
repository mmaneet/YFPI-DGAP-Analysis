"""Tkinter GUI for labeling the Stage 2 calibration sample.

Opens `data/processed/filtered/_calibration_sample.jsonl`, presents one
chunk at a time, and lets you set the `label` field to RELEVANT,
IRRELEVANT, or BORDERLINE. Auto-saves after every change.

Keyboard shortcuts:
    R         label as RELEVANT
    I         label as IRRELEVANT
    B         label as BORDERLINE
    Backspace clear label
    Left      previous chunk
    Right     next chunk
    Cmd/Ctrl+S  manual save (auto-save is on, but here for paranoia)
    Cmd/Ctrl+J  jump to next unlabeled chunk

When all chunks are labeled, click "Run Scoring" to invoke
`stage2_calibrate.py --score` and produce the calibration report.

Run with:
    .venv/bin/python src/stage2_label_gui.py
"""

from __future__ import annotations

import json
import sys
import subprocess
import tkinter as tk
from pathlib import Path
from tkinter import ttk, messagebox

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


SAMPLE_PATH = Path(config.FILTERED_DIR) / "_calibration_sample.jsonl"
CHUNKS_DIR = Path(config.CHUNKS_DIR)


# ---------------------------------------------------------------------------
# Full-text lookup (chunks JSONL files are the source of truth)
# ---------------------------------------------------------------------------

_CHUNK_TEXT_CACHE: dict[str, str] = {}
_LOADED_FILES: set[str] = set()


def lookup_full_text(chunk_id: str, doc_type: str, doc_year: int) -> str | None:
    """Look up the full chunk text from the source chunks JSONL. Caches
    each chunks file the first time it's accessed."""
    if chunk_id in _CHUNK_TEXT_CACHE:
        return _CHUNK_TEXT_CACHE[chunk_id]
    key = f"{doc_type}_{doc_year}"
    if key in _LOADED_FILES:
        return _CHUNK_TEXT_CACHE.get(chunk_id)
    path = CHUNKS_DIR / f"{key}.jsonl"
    if not path.exists():
        _LOADED_FILES.add(key)
        return None
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            _CHUNK_TEXT_CACHE[rec["chunk_id"]] = rec.get("text", "")
    _LOADED_FILES.add(key)
    return _CHUNK_TEXT_CACHE.get(chunk_id)


# ---------------------------------------------------------------------------
# Color palette
# ---------------------------------------------------------------------------

COLORS = {
    "bg":           "#1e1e2e",
    "panel":        "#181825",
    "fg":           "#cdd6f4",
    "muted":        "#9399b2",
    "accent":       "#89b4fa",
    "relevant":     "#a6e3a1",   # green
    "irrelevant":   "#f38ba8",   # red
    "borderline":   "#f9e2af",   # yellow
    "preview_bg":   "#11111b",
    "btn_bg":       "#313244",
    "btn_active":   "#45475a",
    "warn":         "#fab387",
}

# Category colors for the badge
CATEGORY_COLORS = {
    "STRONG_ONLY":       "#cba6f7",  # purple
    "DIFFUSE_ONLY":      "#89dceb",  # sky
    "KEYWORD_ONLY":      "#f5c2e7",  # pink
    "MULTIPATH":         "#94e2d5",  # teal
    "BORDERLINE_FAILED": "#fab387",  # peach
}


# ---------------------------------------------------------------------------
# Data layer
# ---------------------------------------------------------------------------

def load_sample(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"Calibration sample not found at {path}. "
                                "Run `python src/stage2_calibrate.py` first.")
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def save_sample(path: Path, records: list[dict]) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

class LabelerApp:
    def __init__(self, root: tk.Tk, records: list[dict]):
        self.root = root
        self.records = records
        self.idx = self._first_unlabeled_or_zero()

        self._build_window()
        self._build_widgets()
        self._bind_keys()
        self.render()

    # -- init helpers ------------------------------------------------------

    def _first_unlabeled_or_zero(self) -> int:
        for i, r in enumerate(self.records):
            if r.get("label") is None:
                return i
        return 0

    def _build_window(self) -> None:
        self.root.title("Stage 2 Calibration Labeler")
        self.root.configure(bg=COLORS["bg"])
        self.root.geometry("1100x780")
        self.root.minsize(900, 600)

    def _build_widgets(self) -> None:
        # ------------------------------------------------------------------
        # Layout strategy: pack the STICKY BOTTOM controls first (status bar,
        # button rows, notes) using side="bottom". They reserve their height
        # before the expandable text area gets packed last. This guarantees
        # the buttons stay on screen no matter how tall the text area grows.
        # ------------------------------------------------------------------

        # --- Sticky TOP ---------------------------------------------------
        header = tk.Frame(self.root, bg=COLORS["bg"], pady=10, padx=15)
        header.pack(fill="x", side="top")

        self.progress_label = tk.Label(
            header, text="", bg=COLORS["bg"], fg=COLORS["fg"],
            font=("SF Pro Display", 14, "bold"),
        )
        self.progress_label.pack(side="left")

        self.counts_label = tk.Label(
            header, text="", bg=COLORS["bg"], fg=COLORS["muted"],
            font=("SF Pro Display", 11),
        )
        self.counts_label.pack(side="right")

        bar_frame = tk.Frame(self.root, bg=COLORS["bg"], padx=15)
        bar_frame.pack(fill="x", side="top")
        self.progress_bar = ttk.Progressbar(
            bar_frame, mode="determinate", maximum=len(self.records),
        )
        self.progress_bar.pack(fill="x", pady=(0, 10))

        # Metadata panel
        meta = tk.Frame(self.root, bg=COLORS["panel"], padx=15, pady=12)
        meta.pack(fill="x", padx=15, side="top")

        meta_top = tk.Frame(meta, bg=COLORS["panel"])
        meta_top.pack(fill="x", anchor="w")

        self.doc_label = tk.Label(
            meta_top, bg=COLORS["panel"], fg=COLORS["fg"],
            font=("SF Mono", 14, "bold"),
        )
        self.doc_label.pack(side="left")

        self.score_label = tk.Label(
            meta_top, bg=COLORS["panel"], fg=COLORS["accent"],
            font=("SF Mono", 12),
        )
        self.score_label.pack(side="right")

        self.category_badge = tk.Label(
            meta_top, bg=COLORS["panel"], fg=COLORS["panel"],
            font=("SF Pro Display", 10, "bold"),
            padx=10, pady=2,
        )
        self.category_badge.pack(side="right", padx=10)

        self.section_label = tk.Label(
            meta, bg=COLORS["panel"], fg=COLORS["muted"],
            font=("SF Pro Display", 10),
            anchor="w", justify="left", wraplength=1000,
        )
        self.section_label.pack(fill="x", anchor="w", pady=(4, 0))

        self.passed_by_label = tk.Label(
            meta, bg=COLORS["panel"], fg=COLORS["accent"],
            font=("SF Mono", 11),
            anchor="w", justify="left",
        )
        self.passed_by_label.pack(fill="x", anchor="w", pady=(4, 4))

        self.top_queries_label = tk.Label(
            meta, bg=COLORS["panel"], fg=COLORS["muted"],
            font=("SF Mono", 10),
            anchor="w", justify="left", wraplength=1000,
        )
        self.top_queries_label.pack(fill="x", anchor="w")

        # --- Sticky BOTTOM (packed in reverse visual order) ---------------
        # Status bar at the very bottom
        self.status = tk.Label(
            self.root, bg=COLORS["panel"], fg=COLORS["muted"],
            font=("SF Mono", 10), anchor="w", padx=15, pady=5,
        )
        self.status.pack(fill="x", side="bottom")

        # Navigation row above status
        nav = tk.Frame(self.root, bg=COLORS["bg"], padx=15, pady=0)
        nav.pack(fill="x", side="bottom", pady=(0, 10))
        prev_btn = self._make_btn(nav, "← Previous", COLORS["btn_bg"], self.prev)
        next_btn = self._make_btn(nav, "Next →", COLORS["btn_bg"], self.next)
        jump_btn = self._make_btn(nav, "Jump to next unlabeled",
                                   COLORS["btn_bg"], self.jump_unlabeled)
        clear_btn = self._make_btn(nav, "Clear label", COLORS["btn_bg"],
                                    self.clear_label)
        score_btn = self._make_btn(nav, "✓ Run Scoring", COLORS["accent"],
                                    self.run_scoring)
        prev_btn.pack(side="left", padx=2)
        next_btn.pack(side="left", padx=2)
        jump_btn.pack(side="left", padx=8)
        clear_btn.pack(side="left", padx=8)
        score_btn.pack(side="right", padx=2)

        # Label buttons above navigation
        btn_frame = tk.Frame(self.root, bg=COLORS["bg"], padx=15, pady=10)
        btn_frame.pack(fill="x", side="bottom")
        self.btn_irrel = self._make_btn(btn_frame, "Irrelevant  (I)",
                                          COLORS["irrelevant"],
                                          lambda: self.set_label("IRRELEVANT"))
        self.btn_border = self._make_btn(btn_frame, "Borderline  (B)",
                                          COLORS["borderline"],
                                          lambda: self.set_label("BORDERLINE"))
        self.btn_rel = self._make_btn(btn_frame, "Relevant  (R)",
                                       COLORS["relevant"],
                                       lambda: self.set_label("RELEVANT"))
        self.btn_irrel.pack(side="left", padx=4, fill="x", expand=True)
        self.btn_border.pack(side="left", padx=4, fill="x", expand=True)
        self.btn_rel.pack(side="left", padx=4, fill="x", expand=True)

        # Reviewer notes above label buttons
        notes_frame = tk.Frame(self.root, bg=COLORS["bg"], padx=15)
        notes_frame.pack(fill="x", side="bottom")
        tk.Label(notes_frame, text="Reviewer notes (optional):",
                 bg=COLORS["bg"], fg=COLORS["muted"],
                 font=("SF Pro Display", 10)).pack(anchor="w")
        self.notes_entry = tk.Entry(
            notes_frame, bg=COLORS["preview_bg"], fg=COLORS["fg"],
            insertbackground=COLORS["fg"], relief="flat",
            font=("SF Pro Text", 11),
        )
        self.notes_entry.pack(fill="x", pady=(2, 6))
        self.notes_entry.bind("<FocusOut>", lambda e: self._save_notes())

        # --- Expandable MIDDLE (text preview) — packed LAST so it fills the
        # remaining space between sticky top and sticky bottom ----------
        preview_frame = tk.Frame(self.root, bg=COLORS["bg"], padx=15, pady=10)
        preview_frame.pack(fill="both", expand=True)

        self.text = tk.Text(
            preview_frame, wrap="word",
            bg=COLORS["preview_bg"], fg=COLORS["fg"],
            insertbackground=COLORS["fg"], selectbackground=COLORS["btn_active"],
            font=("SF Pro Text", 12), padx=15, pady=12, relief="flat",
            highlightthickness=0, height=8,   # min height; expand will grow it
        )
        self.text.tag_configure("kw", background="#3b2f4d", foreground="#f5c2e7")
        scrollbar = tk.Scrollbar(preview_frame, command=self.text.yview,
                                 bg=COLORS["bg"], troughcolor=COLORS["panel"])
        self.text.configure(yscrollcommand=scrollbar.set)
        self.text.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self._set_status("Loaded. Use R / I / B to label, ← / → to navigate.")

    def _make_btn(self, parent, label, bg, cmd) -> tk.Button:
        return tk.Button(
            parent, text=label, bg=bg, fg="#11111b",
            activebackground=COLORS["btn_active"], activeforeground=COLORS["fg"],
            relief="flat", borderwidth=0, padx=14, pady=10,
            font=("SF Pro Display", 12, "bold"), cursor="hand2",
            command=cmd,
        )

    def _bind_keys(self) -> None:
        # Bind only when the notes entry doesn't have focus.
        def safe_bind(key, action):
            def wrapped(event):
                if self.root.focus_get() is self.notes_entry:
                    return
                action()
            self.root.bind(key, wrapped)

        safe_bind("<Key-r>", lambda: self.set_label("RELEVANT"))
        safe_bind("<Key-R>", lambda: self.set_label("RELEVANT"))
        safe_bind("<Key-i>", lambda: self.set_label("IRRELEVANT"))
        safe_bind("<Key-I>", lambda: self.set_label("IRRELEVANT"))
        safe_bind("<Key-b>", lambda: self.set_label("BORDERLINE"))
        safe_bind("<Key-B>", lambda: self.set_label("BORDERLINE"))
        safe_bind("<BackSpace>", self.clear_label)
        self.root.bind("<Left>", lambda e: self.prev() if self.root.focus_get() is not self.notes_entry else None)
        self.root.bind("<Right>", lambda e: self.next() if self.root.focus_get() is not self.notes_entry else None)
        self.root.bind("<Command-s>", lambda e: self.save_now())
        self.root.bind("<Control-s>", lambda e: self.save_now())
        self.root.bind("<Command-j>", lambda e: self.jump_unlabeled())
        self.root.bind("<Control-j>", lambda e: self.jump_unlabeled())

    # -- rendering ---------------------------------------------------------

    def render(self) -> None:
        if not self.records:
            self._set_status("No records to label.")
            return

        rec = self.records[self.idx]
        # Save any pending notes from prior state
        self._save_notes(silent=True)

        # Header
        n_labeled = sum(1 for r in self.records if r.get("label"))
        self.progress_label.config(
            text=f"Chunk {self.idx + 1} of {len(self.records)}"
        )
        self.counts_label.config(
            text=f"{n_labeled} labeled  •  {len(self.records) - n_labeled} remaining"
        )
        self.progress_bar.configure(value=n_labeled)

        # Document badge
        doc_str = f"{rec['doc_type']} {rec['doc_year']}"
        self.doc_label.config(text=doc_str)

        # Category badge
        cat = rec.get("sample_category", "?")
        self.category_badge.config(
            text=f" {cat} ", bg=CATEGORY_COLORS.get(cat, COLORS["muted"]),
        )

        # Section path / title
        path = rec.get("section_path", "")
        title = rec.get("section_title", "")
        section_text = title or path or "(no section)"
        if path and path != title:
            section_text = f"{path}"
        self.section_label.config(text=section_text)

        # Pass info
        passed_by = rec.get("passed_by") or "(did not pass)"
        max_score = rec.get("max_query_score", 0)
        self.passed_by_label.config(
            text=f"passed_by = {passed_by}    max_score = {max_score}"
        )
        self.score_label.config(text=f"max {max_score}")

        # Top queries
        tqs = rec.get("top_queries") or []
        if tqs:
            lines = []
            for tq in tqs[:6]:
                lines.append(
                    f"  • [{tq['score']:.3f}] {tq['axis']}: "
                    f"q{tq['query_id']}"
                )
            tq_str = "Top matching queries:\n" + "\n".join(lines)
            if len(tqs) > 6:
                tq_str += f"\n  ...and {len(tqs) - 6} more"
        elif rec.get("top_query"):
            tq = rec["top_query"]
            tq_str = (f"Top matching query: [{tq.get('score', 0):.3f}] "
                      f"{tq.get('axis')}: q{tq.get('id')} — "
                      f"\"{tq.get('query', '')[:80]}\"")
        else:
            tq_str = ""
        self.top_queries_label.config(text=tq_str)

        # Chunk text — prefer full text from source chunks JSONL; fall back
        # to the truncated text_preview stored in the sample record.
        full = lookup_full_text(rec["chunk_id"], rec["doc_type"], rec["doc_year"])
        body = full if full else rec.get("text_preview", "") or "(empty)"
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", body)
        self.text.yview_moveto(0.0)  # always start from the top
        self._highlight_keywords()
        self.text.config(state="normal")
        # Show char count alongside max-score so reviewer can tell at a
        # glance when they're looking at a long, scrollable chunk.
        n = len(body)
        self.score_label.config(
            text=f"max {max_score}   •   {n:,} chars"
        )

        # Notes
        self.notes_entry.delete(0, "end")
        self.notes_entry.insert(0, rec.get("reviewer_notes") or "")

        # Button outline shows current label
        self._update_button_outline(rec.get("label"))

    def _highlight_keywords(self) -> None:
        text = self.text.get("1.0", "end")
        for kw in config.EUROPE_KEYWORDS:
            start = "1.0"
            while True:
                pos = self.text.search(kw, start, stopindex="end",
                                         nocase=True, regexp=False)
                if not pos:
                    break
                end = f"{pos}+{len(kw)}c"
                self.text.tag_add("kw", pos, end)
                start = end

    def _update_button_outline(self, label: str | None) -> None:
        # Reset all
        self.btn_rel.configure(highlightthickness=0)
        self.btn_irrel.configure(highlightthickness=0)
        self.btn_border.configure(highlightthickness=0)
        if label == "RELEVANT":
            self.btn_rel.configure(highlightthickness=3, highlightbackground="white")
        elif label == "IRRELEVANT":
            self.btn_irrel.configure(highlightthickness=3, highlightbackground="white")
        elif label == "BORDERLINE":
            self.btn_border.configure(highlightthickness=3, highlightbackground="white")

    # -- actions -----------------------------------------------------------

    def set_label(self, label: str) -> None:
        self.records[self.idx]["label"] = label
        self._save_now()
        # Auto-advance
        self._set_status(f"Labeled #{self.idx + 1} as {label}. ")
        self.next(auto=True)

    def clear_label(self, *args) -> None:
        self.records[self.idx]["label"] = None
        self._save_now()
        self.render()

    def next(self, auto: bool = False) -> None:
        if self.idx < len(self.records) - 1:
            self.idx += 1
        elif auto:
            # Jump to next unlabeled when auto-advancing past the end
            self.jump_unlabeled()
            return
        self.render()

    def prev(self) -> None:
        if self.idx > 0:
            self.idx -= 1
        self.render()

    def jump_unlabeled(self) -> None:
        # Start search from idx+1, wrap around if needed.
        n = len(self.records)
        for offset in range(1, n + 1):
            i = (self.idx + offset) % n
            if self.records[i].get("label") is None:
                self.idx = i
                self.render()
                self._set_status(f"Jumped to next unlabeled (#{i + 1}).")
                return
        self._set_status("All chunks are labeled. Click 'Run Scoring' to finish.")

    def _save_notes(self, silent: bool = False) -> None:
        current = self.notes_entry.get().strip()
        if current != (self.records[self.idx].get("reviewer_notes") or ""):
            self.records[self.idx]["reviewer_notes"] = current
            self._save_now()
            if not silent:
                self._set_status("Saved notes.")

    def save_now(self) -> None:
        self._save_now()
        self._set_status("Saved.")

    def _save_now(self) -> None:
        save_sample(SAMPLE_PATH, self.records)

    def _set_status(self, msg: str) -> None:
        self.status.config(text=msg)

    def run_scoring(self) -> None:
        n_labeled = sum(1 for r in self.records if r.get("label"))
        if n_labeled < len(self.records):
            ok = messagebox.askyesno(
                "Incomplete labeling",
                f"You've labeled {n_labeled} of {len(self.records)} chunks. "
                "Score anyway?",
            )
            if not ok:
                return
        self._save_now()
        try:
            result = subprocess.run(
                [sys.executable, "src/stage2_calibrate.py", "--score"],
                cwd=Path(__file__).resolve().parent.parent,
                capture_output=True, text=True, timeout=120,
            )
            if result.returncode != 0:
                messagebox.showerror("Scoring failed",
                                     f"stderr:\n{result.stderr}")
                return
            messagebox.showinfo(
                "Scoring complete",
                "Calibration report updated at\n"
                f"{Path(config.FILTERED_DIR) / '_calibration_report.md'}\n\n"
                "Output:\n" + result.stdout,
            )
        except Exception as exc:
            messagebox.showerror("Scoring error", str(exc))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> int:
    try:
        records = load_sample(SAMPLE_PATH)
    except FileNotFoundError as exc:
        print(exc)
        return 1

    root = tk.Tk()
    # ttk theme tweaks for the progress bar
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TProgressbar",
                    background=COLORS["accent"],
                    troughcolor=COLORS["panel"],
                    bordercolor=COLORS["panel"],
                    lightcolor=COLORS["accent"],
                    darkcolor=COLORS["accent"])

    LabelerApp(root, records)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
