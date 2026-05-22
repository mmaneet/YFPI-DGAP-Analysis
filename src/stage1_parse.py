"""Stage 1: preprocessing and segmentation.

Parses every source document (NDAA XML + non-NDAA PDFs) into a structured
chunk database. One JSONL file per source document is written to
`data/processed/chunks/`, plus a `data/processed/chunks/index.json` corpus
index.

Chunk schema (per PIPELINE.md `[FIXED]` section):
    chunk_id, doc_type, doc_year, doc_title, section_path, section_number,
    section_title, text, char_count, token_estimate

Two NDAA XML formats are supported:
  - USLM (FY2017–FY2024): root <pLaw>, namespace
    http://schemas.gpo.gov/xml/uslm; section number in <num value="...">,
    heading in <heading>.
  - bill.dtd (FY2025–FY2026): root <bill>, no namespace; section number in
    <enum>, heading in <header>.

PDF parsing uses pdfplumber as the primary text extractor and PyMuPDF
(`fitz`) as a fallback for PDFs that pdfplumber returns empty or near-empty
text for (e.g. QDR 2014, NDS 2022 which use tight character spacing).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Iterable, Optional

# Make project root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from src import utils  # noqa: E402


# ---------------------------------------------------------------------------
# Doc titles (used for chunk metadata when the document doesn't self-identify)
# ---------------------------------------------------------------------------

DOC_TITLES = {
    "NSS": "National Security Strategy",
    "NDS": "National Defense Strategy",
    "QDR": "Quadrennial Defense Review",
    "NPR": "Nuclear Posture Review",
    "MDR": "Missile Defense Review",
    "NMS": "National Military Strategy",
    "GPR": "Global Posture Review",
    "NDAA": "National Defense Authorization Act",
}


def make_doc_title(doc_type: str, year: int) -> str:
    base = DOC_TITLES.get(doc_type, doc_type)
    if doc_type == "NDAA":
        return f"National Defense Authorization Act for Fiscal Year {year}"
    return f"{base} {year}"


def make_chunk_record(*, doc_type: str, year: int,
                      chunk_id: str, section_path: str,
                      section_number: str, section_title: str,
                      text: str) -> dict:
    cleaned = utils.clean_text(text)
    return {
        "chunk_id": chunk_id,
        "doc_type": doc_type,
        "doc_year": year,
        "doc_title": make_doc_title(doc_type, year),
        "section_path": section_path,
        "section_number": section_number,
        "section_title": section_title,
        "text": cleaned,
        "char_count": utils.char_count(cleaned),
        "token_estimate": utils.estimate_tokens(cleaned),
    }


def emit_section_chunks(*, doc_type: str, year: int,
                        section_marker: str,
                        section_path: str,
                        section_number: str,
                        section_title: str,
                        body_text: str) -> list[dict]:
    """Wrap a single section as 1+ chunk records, splitting if too long."""
    cleaned = utils.clean_text(body_text)
    if len(cleaned) < utils.MIN_CHARS_PER_CHUNK:
        return []

    parts = utils.split_long_chunk(cleaned)
    records: list[dict] = []
    if len(parts) == 1:
        cid = utils.make_chunk_id(doc_type, year, section_marker)
        records.append(make_chunk_record(
            doc_type=doc_type, year=year, chunk_id=cid,
            section_path=section_path, section_number=section_number,
            section_title=section_title, text=parts[0]))
    else:
        for i, part in enumerate(parts):
            cid = utils.make_chunk_id(doc_type, year, section_marker, part_index=i)
            records.append(make_chunk_record(
                doc_type=doc_type, year=year, chunk_id=cid,
                section_path=section_path, section_number=section_number,
                section_title=section_title, text=part))
    return records


# ===========================================================================
# NDAA XML parsing
# ===========================================================================

USLM_NS = "http://schemas.gpo.gov/xml/uslm"


def _local(tag) -> str:
    # lxml Comment/ProcessingInstruction nodes carry a callable for .tag; treat
    # those as a sentinel that callers can ignore.
    if not isinstance(tag, str):
        return ""
    return tag.split("}")[-1] if "}" in tag else tag


def _first_child(elem, names) -> Optional[object]:
    for c in elem:
        if _local(c.tag) in names:
            return c
    return None


def _direct_text(elem, names) -> str:
    """Return the cleaned text of the first direct child whose local tag
    matches `names`. Returns '' if no match or empty."""
    c = _first_child(elem, names)
    if c is None:
        return ""
    return utils.clean_text(" ".join(c.itertext()))


def _full_text(elem, skip_tags: set[str]) -> str:
    """Return cleaned text content of `elem`, omitting subtrees whose local
    tag is in `skip_tags`. Strips num/heading/enum/header that we already
    captured separately so they don't double up in the chunk text."""
    pieces: list[str] = []

    def walk(node) -> None:
        tag = _local(node.tag)
        if tag in skip_tags:
            return
        if node.text:
            pieces.append(node.text)
        for child in node:
            walk(child)
            if child.tail:
                pieces.append(child.tail)

    walk(elem)
    return utils.clean_text(" ".join(pieces))


def _looks_like_toc(elem) -> bool:
    """USLM uses <toc>; bill.dtd uses <multi-column-toc-entry>."""
    for d in elem.iter():
        t = _local(d.tag)
        if t in ("toc", "multi-column-toc-entry"):
            return True
    return False


# ----- USLM (FY 2017–2024) ----------------------------------------------------

# Local tags that we DO NOT want to recurse into when collecting body text,
# because they are either redundant (already captured separately as the
# section's enum/heading) or noise (page artifacts, sidenotes, processing
# instructions).
_USLM_BODY_SKIP = {
    "num", "heading", "sidenote", "page", "processedBy", "processedDate",
    "centerRunningHead",
}

# Hierarchy levels in priority order (used to build section_path).
_HIERARCHY_TAGS = ("division", "title", "subtitle", "part", "subpart",
                   "chapter", "subchapter")


def _ancestor_labels_uslm(elem) -> list[str]:
    labels: list[str] = []
    parent = elem.getparent()
    while parent is not None:
        tag = _local(parent.tag)
        if tag in _HIERARCHY_TAGS:
            num = _first_child(parent, {"num"})
            heading = _first_child(parent, {"heading"})
            num_val = (num.get("value") if num is not None else "") or ""
            num_text = utils.clean_text(" ".join(num.itertext())) if num is not None else ""
            heading_text = utils.clean_text(" ".join(heading.itertext())) if heading is not None else ""
            num_label = num_val or num_text
            tag_label = tag.capitalize()
            label = f"{tag_label} {num_label}".strip()
            if heading_text:
                label = f"{label} ({heading_text})" if num_label else f"{tag_label} ({heading_text})"
            labels.append(label)
        parent = parent.getparent()
    return list(reversed(labels))


def parse_ndaa_uslm(tree, doc_type: str, year: int) -> Iterable[dict]:
    root = tree.getroot()
    body = root.find(f".//{{{USLM_NS}}}main")
    if body is None:
        return

    for section in body.iter(f"{{{USLM_NS}}}section"):
        # Skip sections that live inside a <quotedContent> — those are
        # statutory text inserted into other laws, not authorizations.
        # NOTE: do NOT cache by id(section); lxml element wrappers are
        # garbage-collected between iterations and id() values are reused,
        # which causes false positives. Walk ancestors fresh each time.
        anc = section.getparent()
        in_quoted = False
        while anc is not None:
            if _local(anc.tag) == "quotedContent":
                in_quoted = True
                break
            anc = anc.getparent()
        if in_quoted:
            continue

        if _looks_like_toc(section):
            continue

        num_el = _first_child(section, {"num"})
        heading_el = _first_child(section, {"heading"})
        section_number = (num_el.get("value") if num_el is not None else "") or ""
        if not section_number and num_el is not None:
            section_number = utils.clean_text(" ".join(num_el.itertext()))
        section_title = utils.clean_text(
            " ".join(heading_el.itertext())
        ) if heading_el is not None else ""

        body_text = _full_text(section, _USLM_BODY_SKIP)
        if not body_text:
            continue

        ancestors = _ancestor_labels_uslm(section)
        section_path = " > ".join(ancestors + [f"Section {section_number}".strip()])
        marker = f"s{section_number}_{abs(hash(section_path)) % 100000}" if section_number else f"x_{abs(hash(section_path)) % 100000}"

        yield from emit_section_chunks(
            doc_type=doc_type, year=year,
            section_marker=marker,
            section_path=section_path,
            section_number=section_number,
            section_title=section_title,
            body_text=body_text,
        )


# ----- bill.dtd (FY 2025–2026) ------------------------------------------------

_BILLDTD_BODY_SKIP = {
    "enum", "header", "multi-column-toc-entry",
}


def _ancestor_labels_billdtd(elem) -> list[str]:
    labels: list[str] = []
    parent = elem.getparent()
    while parent is not None:
        tag = _local(parent.tag)
        if tag in _HIERARCHY_TAGS:
            enum = _first_child(parent, {"enum"})
            header = _first_child(parent, {"header"})
            enum_text = utils.clean_text(" ".join(enum.itertext())) if enum is not None else ""
            header_text = utils.clean_text(" ".join(header.itertext())) if header is not None else ""
            tag_label = tag.capitalize()
            num_label = enum_text.rstrip(".") if enum_text else ""
            label = f"{tag_label} {num_label}".strip()
            if header_text:
                label = f"{label} ({header_text})" if num_label else f"{tag_label} ({header_text})"
            labels.append(label)
        parent = parent.getparent()
    return list(reversed(labels))


def parse_ndaa_billdtd(tree, doc_type: str, year: int) -> Iterable[dict]:
    root = tree.getroot()
    body = root.find(".//legis-body")
    if body is None:
        return

    for section in body.iter("section"):
        # Skip sections inside <quoted-block> — amendments inserted into
        # other statutes.
        anc = section.getparent()
        skip = False
        while anc is not None:
            if _local(anc.tag) == "quoted-block":
                skip = True
                break
            anc = anc.getparent()
        if skip:
            continue

        if _looks_like_toc(section):
            continue

        enum_el = _first_child(section, {"enum"})
        header_el = _first_child(section, {"header"})
        section_number = utils.clean_text(
            " ".join(enum_el.itertext())
        ).rstrip(".") if enum_el is not None else ""
        section_title = utils.clean_text(
            " ".join(header_el.itertext())
        ) if header_el is not None else ""

        body_text = _full_text(section, _BILLDTD_BODY_SKIP)
        if not body_text:
            continue

        ancestors = _ancestor_labels_billdtd(section)
        section_path = " > ".join(ancestors + [f"Section {section_number}".strip()])
        marker = f"s{section_number}_{abs(hash(section_path)) % 100000}" if section_number else f"x_{abs(hash(section_path)) % 100000}"

        yield from emit_section_chunks(
            doc_type=doc_type, year=year,
            section_marker=marker,
            section_path=section_path,
            section_number=section_number,
            section_title=section_title,
            body_text=body_text,
        )


def parse_ndaa(path: Path, year: int) -> list[dict]:
    from lxml import etree
    tree = etree.parse(str(path))
    root = tree.getroot()
    root_tag = _local(root.tag)
    if root_tag == "pLaw":
        return list(parse_ndaa_uslm(tree, "NDAA", year))
    if root_tag == "bill":
        return list(parse_ndaa_billdtd(tree, "NDAA", year))
    raise ValueError(f"Unknown NDAA XML root tag in {path}: {root_tag}")


# ===========================================================================
# PDF parsing
# ===========================================================================

# Heading-detection thresholds and patterns.
_NUMBERED_HEADING_RE = re.compile(
    r"""^(
        (?:[IVXLCM]+\.\s+[A-Z]) |          # Roman numeral + initial cap, e.g. "III. INTRODUCTION"
        (?:\d+(?:\.\d+)*\.?\s+[A-Z])       # Decimal numbering, e.g. "2.1 Force Posture"
    )""",
    re.VERBOSE,
)
_PART_HEADING_RE = re.compile(
    r"^(PART|CHAPTER|SECTION|APPENDIX)\s+[A-Z0-9IVXLCM]+\b", re.IGNORECASE,
)
_TOC_LINE_RE = re.compile(r"\.{4,}\s*\d+\s*$|\d+\s*$")  # ends with dot-leaders + page no.


def extract_pdf_text_pages(path: Path) -> list[str]:
    """Return per-page text. Try pdfplumber first; if it returns mostly empty
    pages, fall back to PyMuPDF, then post-process to repair per-character
    layout artifacts."""
    pages: list[str] = []
    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            for p in pdf.pages:
                t = p.extract_text() or ""
                pages.append(t)
    except Exception:
        pages = []

    # If pdfplumber returned mostly empty text, swap to PyMuPDF.
    if not pages or sum(len(p.strip()) for p in pages) < 200:
        try:
            import fitz
            doc = fitz.open(str(path))
            pages = []
            for page in doc:
                # 'words' mode handles tight-character-spacing PDFs better.
                words = page.get_text("words")
                if words:
                    pages.append(" ".join(w[4] for w in words))
                else:
                    pages.append(page.get_text())
            doc.close()
        except Exception as exc:
            print(f"  WARN: PyMuPDF fallback failed for {path.name}: {exc}")

    # Repair per-character-line artifacts (some PDFs render each letter on
    # its own line).
    pages = [utils.fix_per_character_lines(p) for p in pages]
    return pages


def is_heading_line(line: str, median_len: float) -> bool:
    """Heuristic: ALL CAPS short, or PART/CHAPTER/SECTION prefix, or
    numbered section pattern, or Title Case short followed by blank
    (handled by caller via context)."""
    s = line.strip()
    if not s:
        return False
    if len(s) > 120 or len(s) < 3:
        return False
    if _TOC_LINE_RE.search(s):
        return False           # table-of-contents leader, not a heading
    # Mostly-letters predicate excludes lines that are mostly digits/punctuation.
    letters = sum(c.isalpha() for c in s)
    if letters < max(3, len(s) * 0.5):
        return False

    # Strong signals first.
    if _PART_HEADING_RE.match(s):
        return True
    if _NUMBERED_HEADING_RE.match(s):
        return True

    # ALL CAPS short lines.
    upper = sum(c.isupper() for c in s if c.isalpha())
    if letters > 0 and upper / letters >= 0.85 and len(s) < 120:
        return True

    return False


def is_titlecase_short(line: str) -> bool:
    """Title-case lines under 80 chars: each significant word capitalized."""
    s = line.strip()
    if not s or len(s) > 80 or len(s) < 5:
        return False
    if _TOC_LINE_RE.search(s):
        return False
    words = re.split(r"\s+", s)
    if len(words) < 2 or len(words) > 12:
        return False
    significant = [w for w in words if len(w) > 3]
    if not significant:
        return False
    caps = sum(1 for w in significant if w[0].isupper())
    return caps / len(significant) >= 0.8 and not s.endswith(".")


def segment_pdf_into_sections(pages: list[str]) -> list[tuple[str, str]]:
    """Return [(section_title, section_text), ...].

    Walk all lines in order. Identify heading lines using the heuristics in
    `is_heading_line` (ALL CAPS short, PART/CHAPTER, numbered) and, as a
    secondary signal, Title-Case lines that sit between two blank lines.
    Everything between two headings becomes the body of the earlier heading.
    """
    # Tokenize into lines once.
    all_lines: list[str] = []
    for p in pages:
        for line in p.split("\n"):
            all_lines.append(line.rstrip())
        all_lines.append("")  # page break sentinel (blank line)

    # Median non-blank line length (for the heading heuristic).
    nonblank_lens = [len(ln) for ln in all_lines if ln.strip()]
    median_len = (sorted(nonblank_lens)[len(nonblank_lens) // 2]
                  if nonblank_lens else 0)

    sections: list[tuple[str, list[str]]] = []
    current_title = "PREAMBLE"
    current_body: list[str] = []

    def commit() -> None:
        if current_body:
            txt = "\n".join(current_body)
            sections.append((current_title, txt))

    for i, line in enumerate(all_lines):
        stripped = line.strip()
        # Primary heading signal.
        if is_heading_line(stripped, median_len):
            commit()
            current_title = stripped
            current_body = []
            continue

        # Secondary signal: Title Case short line surrounded by blanks.
        prev_blank = (i == 0) or (not all_lines[i - 1].strip())
        next_blank = (i + 1 >= len(all_lines)) or (not all_lines[i + 1].strip())
        if prev_blank and next_blank and is_titlecase_short(stripped):
            commit()
            current_title = stripped
            current_body = []
            continue

        current_body.append(line)

    commit()
    return [(title, body) for title, body in sections if body.strip()]


def parse_pdf(path: Path, doc_type: str, year: int) -> list[dict]:
    pages = extract_pdf_text_pages(path)
    if not pages or sum(len(p.strip()) for p in pages) < 50:
        print(f"  WARN: {path.name} produced no usable text")
        return []

    sections = segment_pdf_into_sections(pages)

    records: list[dict] = []
    for idx, (title, body) in enumerate(sections):
        section_number = str(idx + 1)
        section_path = title
        marker = f"sec{idx+1}_{utils.safe_token(title, max_len=16)}"
        records.extend(emit_section_chunks(
            doc_type=doc_type, year=year,
            section_marker=marker,
            section_path=section_path,
            section_number=section_number,
            section_title=title,
            body_text=body,
        ))
    return records


# ===========================================================================
# Orchestration
# ===========================================================================

_NDAA_RE = re.compile(r"^ndaa_(\d{4})\.xml$", re.IGNORECASE)
_PDF_RE = re.compile(r"^([A-Z]{3,4})_(\d{4})\.pdf$")


def collect_sources(ndaa_dir: Path, other_dir: Path) -> list[tuple[str, str, int, Path]]:
    """Return [(kind, doc_type, year, path), ...]. kind in {'ndaa','pdf'}."""
    items: list[tuple[str, str, int, Path]] = []
    if ndaa_dir.exists():
        for p in sorted(ndaa_dir.iterdir()):
            m = _NDAA_RE.match(p.name)
            if m:
                items.append(("ndaa", "NDAA", int(m.group(1)), p))
    if other_dir.exists():
        for p in sorted(other_dir.iterdir()):
            m = _PDF_RE.match(p.name)
            if m:
                items.append(("pdf", m.group(1), int(m.group(2)), p))
    return items


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true",
                    help="Re-parse files even if a chunks JSONL already exists.")
    ap.add_argument("--doc-type", default=None,
                    help="Restrict to a single doc_type (e.g. NDAA, NSS).")
    ap.add_argument("--year", type=int, default=None,
                    help="Restrict to a single year.")
    args = ap.parse_args()

    ndaa_dir = Path(config.NDAA_DIR)
    other_dir = Path(config.OTHER_DOCS_DIR)
    chunks_dir = Path(config.CHUNKS_DIR)
    chunks_dir.mkdir(parents=True, exist_ok=True)

    items = collect_sources(ndaa_dir, other_dir)
    if args.doc_type:
        items = [it for it in items if it[1] == args.doc_type.upper()]
    if args.year:
        items = [it for it in items if it[2] == args.year]

    print(f"Stage 1: parsing {len(items)} source document(s)")

    index_records: list[dict] = []
    for kind, doc_type, year, path in items:
        out_path = chunks_dir / f"{doc_type}_{year}.jsonl"
        if out_path.exists() and not args.force:
            # Count existing chunks for the index.
            chunks = list(utils.read_jsonl(out_path))
            print(f"  [skip] {out_path.name} ({len(chunks)} chunks already)")
            index_records.append({
                "doc_type": doc_type, "doc_year": year,
                "source_path": str(path),
                "chunks_path": str(out_path),
                "chunk_count": len(chunks),
                "total_chars": sum(c["char_count"] for c in chunks),
                "total_token_estimate": sum(c["token_estimate"] for c in chunks),
                "format": kind,
            })
            continue

        print(f"  [parse] {doc_type} {year}  ({kind}: {path.name})")
        try:
            if kind == "ndaa":
                records = parse_ndaa(path, year)
            else:
                records = parse_pdf(path, doc_type, year)
        except Exception as exc:
            print(f"    ERROR: {type(exc).__name__}: {exc}")
            records = []

        utils.write_jsonl(out_path, records)
        chunk_count = len(records)
        total_chars = sum(r["char_count"] for r in records)
        total_tok = sum(r["token_estimate"] for r in records)
        print(f"    -> {chunk_count} chunks, {total_chars:,} chars, "
              f"~{total_tok:,} tokens")

        index_records.append({
            "doc_type": doc_type, "doc_year": year,
            "source_path": str(path),
            "chunks_path": str(out_path),
            "chunk_count": chunk_count,
            "total_chars": total_chars,
            "total_token_estimate": total_tok,
            "format": kind,
        })

    # Corpus index.
    index_path = chunks_dir / "index.json"
    summary = {
        "documents": index_records,
        "totals": {
            "documents": len(index_records),
            "chunks": sum(r["chunk_count"] for r in index_records),
            "chars": sum(r["total_chars"] for r in index_records),
            "token_estimate": sum(r["total_token_estimate"] for r in index_records),
        },
    }
    index_path.write_text(json.dumps(summary, indent=2))
    print(f"\nCorpus index written to {index_path}")
    print(f"Totals: {summary['totals']['documents']} docs, "
          f"{summary['totals']['chunks']:,} chunks, "
          f"{summary['totals']['chars']:,} chars, "
          f"~{summary['totals']['token_estimate']:,} tokens")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
