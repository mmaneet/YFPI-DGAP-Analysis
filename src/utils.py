"""Shared helpers for the pipeline stages.

- Text cleaning: collapse whitespace, strip control characters.
- Token estimation: approximate token count via char count / 4 (project-wide
  convention; matches the spec in PIPELINE.md).
- JSONL I/O: simple line-by-line write/read.
- Chunk splitting: deterministic, paragraph-aware split with overlap.
- Chunk ID construction: stable, globally unique identifiers.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Iterable, Iterator


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CHARS_PER_TOKEN = 4              # crude estimate, per spec
MAX_TOKENS_PER_CHUNK = 2000      # split sections longer than this
OVERLAP_TOKENS = 100             # ~100-token overlap between split parts
MIN_CHARS_PER_CHUNK = 50         # skip sections under this length


# ---------------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"\s+")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_PER_CHAR_LINE_RE = re.compile(
    r"(?:^|\n)(?:[A-Z]\n){4,}",  # >=4 consecutive single-uppercase-letter lines
)


def clean_text(text: str) -> str:
    """Collapse runs of whitespace into single spaces and strip controls."""
    if not text:
        return ""
    text = _CONTROL_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text)
    return text.strip()


def fix_per_character_lines(text: str) -> str:
    """Some PDFs (notably QDR 2014, NDS 2022) render headings with each letter
    on its own line. Detect runs of single-letter lines and join them."""
    if not text:
        return ""
    lines = text.split("\n")
    out: list[str] = []
    buf: list[str] = []

    def flush() -> None:
        nonlocal buf
        if not buf:
            return
        # Join consecutive single-letter lines into a word, treating " " as space.
        joined = "".join(buf).strip()
        if joined:
            out.append(joined)
        buf = []

    for line in lines:
        # A single character (possibly with trailing whitespace) — accumulate.
        stripped = line.rstrip()
        if len(stripped) <= 1:
            buf.append(stripped if stripped else " ")
        else:
            flush()
            out.append(line)
    flush()
    return "\n".join(out)


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def char_count(text: str) -> int:
    return len(text)


# ---------------------------------------------------------------------------
# Chunk splitting
# ---------------------------------------------------------------------------

def split_long_chunk(text: str,
                     max_tokens: int = MAX_TOKENS_PER_CHUNK,
                     overlap_tokens: int = OVERLAP_TOKENS) -> list[str]:
    """Split `text` into parts of at most ~max_tokens, with overlap_tokens
    of overlap between consecutive parts. Splits on whitespace boundaries
    so we never break a word."""
    max_chars = max_tokens * CHARS_PER_TOKEN
    overlap_chars = overlap_tokens * CHARS_PER_TOKEN
    if len(text) <= max_chars:
        return [text]

    words = text.split(" ")
    parts: list[str] = []
    cur: list[str] = []
    cur_len = 0
    for w in words:
        # +1 for the joining space
        if cur_len + len(w) + 1 > max_chars and cur:
            part = " ".join(cur)
            parts.append(part)
            # Start the next part with the tail overlap from the previous part.
            if overlap_chars > 0 and len(part) > overlap_chars:
                tail = part[-overlap_chars:].split(" ", 1)
                tail_words = tail[1].split(" ") if len(tail) == 2 else []
            else:
                tail_words = []
            cur = list(tail_words)
            cur_len = sum(len(t) + 1 for t in cur)
        cur.append(w)
        cur_len += len(w) + 1
    if cur:
        parts.append(" ".join(cur))
    return parts


# ---------------------------------------------------------------------------
# Chunk-id construction
# ---------------------------------------------------------------------------

DOC_TYPE_SHORT = {
    "NDAA": "ndaa",
    "NSS": "nss",
    "NDS": "nds",
    "QDR": "qdr",
    "NPR": "npr",
    "MDR": "mdr",
    "NMS": "nms",
    "GPR": "gpr",
}


_SAFE_RE = re.compile(r"[^a-z0-9]+")


def safe_token(s: str, max_len: int = 24) -> str:
    """Lowercase-and-underscore a string for use in chunk_ids."""
    s = (s or "").lower()
    s = _SAFE_RE.sub("_", s).strip("_")
    return s[:max_len] or "x"


def make_chunk_id(doc_type: str, year: int, section_marker: str,
                  part_index: int | None = None) -> str:
    short = DOC_TYPE_SHORT.get(doc_type, doc_type.lower())
    cid = f"{short}_{year}_{safe_token(section_marker)}"
    if part_index is not None:
        cid += f"_p{part_index}"
    return cid


# ---------------------------------------------------------------------------
# JSONL I/O
# ---------------------------------------------------------------------------

def write_jsonl(path: Path, records: Iterable[dict]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            n += 1
    return n


def read_jsonl(path: Path) -> Iterator[dict]:
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)
