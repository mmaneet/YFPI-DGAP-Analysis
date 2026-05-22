"""Stage 0: Document acquisition.

Downloads all non-NDAA US defense policy documents listed in DOCUMENT_MANIFEST
into `data/other_docs/`, trying a ranked list of URLs per document and falling
back to Wayback / nssarchive when the primary fails. Writes a manifest.json
recording the outcome for every attempted document and prints a summary table.

Every known-good URL (primary or mirror) is carried in the manifest entry, in
priority order. The first one that yields a valid PDF wins.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
import time
from pathlib import Path
from typing import Optional

import requests

# Make project root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


# ---------------------------------------------------------------------------
# Document manifest — ordered URL lists per document.
#
# `urls` is tried top-to-bottom. Each entry is (label, url). The primary
# GPO/DoD link comes first, followed by any known mirrors we have confirmed
# host the same document (history.defense.gov, whitehouse.gov archive sites,
# fas.org, nssarchive.us). The Wayback and nssarchive scraping fallbacks run
# only if every listed URL fails.
# ---------------------------------------------------------------------------

DOCUMENT_MANIFEST = [
    # --- National Security Strategy (NSS) ---
    {"doc_type": "NSS", "year": 2002,
     "urls": [
         ("primary-bush-archive", "https://georgewbush-whitehouse.archives.gov/nsc/nss/2002/nss.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/nss/nss2002.pdf"),
     ],
     "source": "Bush White House archives"},
    {"doc_type": "NSS", "year": 2006,
     "urls": [
         ("primary-bush-archive", "https://georgewbush-whitehouse.archives.gov/nsc/nss/2006/nss2006.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/nss/nss2006.pdf"),
     ],
     "source": "Bush White House archives"},
    {"doc_type": "NSS", "year": 2010,
     "urls": [
         ("primary-obama-archive", "https://obamawhitehouse.archives.gov/sites/default/files/rss_viewer/national_security_strategy.pdf"),
     ],
     "source": "Obama White House archives"},
    {"doc_type": "NSS", "year": 2015,
     "urls": [
         ("primary-obama-archive", "https://obamawhitehouse.archives.gov/sites/default/files/docs/2015_national_security_strategy_2.pdf"),
     ],
     "source": "Obama White House archives"},
    {"doc_type": "NSS", "year": 2017,
     "urls": [
         ("primary-trump-archive", "https://trumpwhitehouse.archives.gov/wp-content/uploads/2017/12/NSS-Final-12-18-2017-0905.pdf"),
     ],
     "source": "Trump White House archives"},
    {"doc_type": "NSS", "year": 2022,
     "urls": [
         ("primary-whitehouse", "https://www.whitehouse.gov/wp-content/uploads/2022/10/Biden-Harris-Administrations-National-Security-Strategy-10.2022.pdf"),
         ("mirror-biden-archive", "https://bidenwhitehouse.archives.gov/wp-content/uploads/2022/10/Biden-Harris-Administrations-National-Security-Strategy-10.2022.pdf"),
     ],
     "source": "Biden White House"},

    # --- Quadrennial Defense Review (QDR) ---
    {"doc_type": "QDR", "year": 2001,
     "urls": [
         ("primary-archive-defense", "https://archive.defense.gov/pubs/qdr2001.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/quadrennial/QDR2001.pdf"),
     ],
     "source": "DoD archive"},
    {"doc_type": "QDR", "year": 2006,
     "urls": [
         ("primary-archive-defense", "https://archive.defense.gov/pubs/pdfs/QDR20060203.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/quadrennial/QDR2006.pdf"),
     ],
     "source": "DoD archive"},
    {"doc_type": "QDR", "year": 2010,
     "urls": [
         ("primary-archive-defense", "https://archive.defense.gov/qdr/QDR%20as%20of%2029JAN10%201600.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/quadrennial/QDR2010.pdf"),
     ],
     "source": "DoD archive"},
    {"doc_type": "QDR", "year": 2014,
     "urls": [
         ("primary-archive-defense", "https://archive.defense.gov/pubs/2014_Quadrennial_Defense_Review.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/quadrennial/QDR2014.pdf"),
     ],
     "source": "DoD archive"},

    # --- National Defense Strategy (NDS) ---
    {"doc_type": "NDS", "year": 2018,
     "urls": [
         ("primary-dod", "https://dod.defense.gov/Portals/1/Documents/pubs/2018-National-Defense-Strategy-Summary.pdf"),
         ("mirror-media-defense", "https://media.defense.gov/2018/Jan/19/2001872886/-1/-1/1/2018-NATIONAL-DEFENSE-STRATEGY-SUMMARY.PDF"),
     ],
     "source": "DoD",
     "notes": "Unclassified summary only. Full document is classified."},
    {"doc_type": "NDS", "year": 2022,
     "urls": [
         ("primary-media-defense", "https://media.defense.gov/2022/Oct/27/2003103845/-1/-1/1/2022-NATIONAL-DEFENSE-STRATEGY-NPR-MDR.PDF"),
     ],
     "source": "DoD",
     "notes": "Bundles NDS, NPR, and MDR. Save as NDS_2022.pdf; also copy as NPR_2022.pdf and MDR_2022.pdf.",
     "bundle_copies": ["NPR_2022", "MDR_2022"]},

    # --- Nuclear Posture Review (NPR) ---
    {"doc_type": "NPR", "year": 2010,
     "urls": [
         ("primary-dod", "https://dod.defense.gov/Portals/1/features/defenseReviews/NPR/2010_Nuclear_Posture_Review_Report.pdf"),
         ("mirror-history-defense", "https://history.defense.gov/Portals/70/Documents/NPR/2010_Nuclear_Posture_Review_Report.pdf"),
         ("mirror-state-dept", "https://www.state.gov/wp-content/uploads/2019/04/2010-Nuclear-Posture-Review.pdf"),
     ],
     "source": "DoD"},
    {"doc_type": "NPR", "year": 2018,
     "urls": [
         ("primary-media-defense", "https://media.defense.gov/2018/Feb/02/2001872886/-1/-1/1/2018-NUCLEAR-POSTURE-REVIEW-FINAL-REPORT.PDF"),
         ("alt-media-defense", "https://media.defense.gov/2018/Feb/02/2001872877/-1/-1/1/2018-NUCLEAR-POSTURE-REVIEW-FINAL-REPORT.PDF"),
     ],
     "source": "DoD"},

    # --- Missile Defense Review (MDR) ---
    {"doc_type": "MDR", "year": 2019,
     "urls": [
         ("primary-media-defense", "https://media.defense.gov/2019/Jan/17/2002080666/-1/-1/1/2019-MISSILE-DEFENSE-REVIEW.PDF"),
     ],
     "source": "DoD"},

    # --- National Military Strategy (NMS) ---
    {"doc_type": "NMS", "year": 2004,
     "urls": [
         ("primary-jcs", "https://www.jcs.mil/Portals/36/Documents/Publications/2004_nms.pdf"),
     ],
     "source": "Joint Chiefs"},
    {"doc_type": "NMS", "year": 2011,
     "urls": [
         ("primary-jcs", "https://www.jcs.mil/Portals/36/Documents/Publications/NMS_2011.pdf"),
     ],
     "source": "Joint Chiefs"},
    {"doc_type": "NMS", "year": 2015,
     "urls": [
         ("primary-jcs", "https://www.jcs.mil/Portals/36/Documents/Publications/2015_National_Military_Strategy.pdf"),
     ],
     "source": "Joint Chiefs"},
    {"doc_type": "NMS", "year": 2022,
     "urls": [
         ("primary-jcs", "https://www.jcs.mil/Portals/36/NMS%202022%20_%20Signed.pdf"),
     ],
     "source": "Joint Chiefs"},

    # --- Global Posture Review (GPR) ---
    {"doc_type": "GPR", "year": 2021,
     "urls": [
         ("primary-media-defense", "https://media.defense.gov/2021/Nov/03/2002885522/-1/-1/1/2021-GLOBAL-POSTURE-REVIEW-FACT-SHEET.PDF"),
     ],
     "source": "DoD",
     "notes": "Fact sheet only. Full document is classified. Limited utility — flag in manifest."},
]


# ---------------------------------------------------------------------------
# HTTP session with Chrome-like headers and retry backoff.
# ---------------------------------------------------------------------------

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
BASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "application/pdf,image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Sec-Ch-Ua": '"Not A(Brand";v="99", "Google Chrome";v="121", "Chromium";v="121"',
    "Sec-Ch-Ua-Mobile": "?0",
    "Sec-Ch-Ua-Platform": '"macOS"',
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "Upgrade-Insecure-Requests": "1",
    "Connection": "keep-alive",
}
TIMEOUT = 45


def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(BASE_HEADERS)
    return s


def is_pdf_response(resp: requests.Response) -> bool:
    ctype = resp.headers.get("Content-Type", "").lower()
    if "application/pdf" in ctype:
        return True
    return resp.content[:5] == b"%PDF-"


def attempt_download(session: requests.Session, url: str,
                     referer: Optional[str] = None,
                     retries: int = 2) -> tuple[bool, Optional[bytes], str]:
    """Download `url`. On 403/429 back off and retry up to `retries` times."""
    headers = {}
    if referer:
        headers["Referer"] = referer
        headers["Sec-Fetch-Site"] = "same-origin"

    last_note = ""
    for attempt in range(retries + 1):
        try:
            resp = session.get(url, headers=headers, timeout=TIMEOUT, allow_redirects=True)
        except requests.RequestException as exc:
            last_note = f"request-error: {exc.__class__.__name__}: {str(exc)[:160]}"
            # Connection/DNS errors are not worth retrying.
            return False, None, last_note

        if resp.status_code == 200 and is_pdf_response(resp):
            return True, resp.content, "ok"

        if resp.status_code in (403, 429) and attempt < retries:
            # Back off and retry.
            time.sleep(2 + attempt * 3 + random.uniform(0, 1.5))
            last_note = f"http-{resp.status_code} (retrying)"
            continue

        if resp.status_code != 200:
            last_note = f"http-{resp.status_code}"
        else:
            snippet = resp.content[:120].decode("utf-8", errors="replace").replace("\n", " ")
            last_note = f"not-pdf (ctype={resp.headers.get('Content-Type','?')}, head={snippet!r})"
        return False, None, last_note
    return False, None, last_note


# ---------------------------------------------------------------------------
# Fallback strategies
# ---------------------------------------------------------------------------

def wayback_lookup(session: requests.Session, url: str) -> Optional[str]:
    """Query Wayback CDX availability API. Returns snapshot URL or None.

    Note: `web.archive.org` may be unreachable from some networks; errors are
    swallowed and None returned so the calling code can proceed to other
    fallbacks.
    """
    api = f"https://archive.org/wayback/available?url={url}"
    try:
        resp = session.get(api, timeout=TIMEOUT)
        if resp.status_code != 200:
            return None
        data = resp.json()
    except (requests.RequestException, ValueError):
        return None
    try:
        snap = data["archived_snapshots"]["closest"]
        if snap.get("available") and snap.get("url"):
            return snap["url"]
    except KeyError:
        return None
    return None


def nssarchive_lookup(session: requests.Session, doc_type: str, year: int) -> Optional[str]:
    """Scrape nssarchive.us for an NSS PDF link. NSS documents only."""
    if doc_type != "NSS":
        return None
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        return None
    try:
        resp = session.get("https://nssarchive.us/", timeout=TIMEOUT)
        if resp.status_code != 200:
            return None
    except requests.RequestException:
        return None
    soup = BeautifulSoup(resp.text, "html.parser")
    year_s = str(year)
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = a.get_text(" ", strip=True)
        if ".pdf" in href.lower() and (year_s in href or year_s in text):
            if href.startswith("//"):
                href = "https:" + href
            elif href.startswith("/"):
                href = "https://nssarchive.us" + href
            elif not href.startswith("http"):
                href = "https://nssarchive.us/" + href
            return href
    return None


def run_fallbacks(session: requests.Session, entry: dict) -> tuple[Optional[bytes], Optional[str], Optional[str]]:
    """After the ranked `urls` list is exhausted, try Wayback then nssarchive.

    Returns (content_bytes, url_used, fallback_name) or (None, None, None).
    """
    primary = entry["urls"][0][1]

    wb = wayback_lookup(session, primary)
    if wb:
        ok, content, note = attempt_download(session, wb)
        print(f"    [fallback:wayback] {wb[:100]} -> {note}")
        if ok:
            return content, wb, "wayback"

    alt = nssarchive_lookup(session, entry["doc_type"], entry["year"])
    if alt:
        ok, content, note = attempt_download(session, alt)
        print(f"    [fallback:nssarchive] {alt[:100]} -> {note}")
        if ok:
            return content, alt, "nssarchive"

    return None, None, None


# ---------------------------------------------------------------------------
# PDF validation
# ---------------------------------------------------------------------------

def validate_pdf(path: Path) -> tuple[str, int, list[str]]:
    flags: list[str] = []
    try:
        import pdfplumber
        with pdfplumber.open(str(path)) as pdf:
            page_count = len(pdf.pages)
    except Exception as exc:
        return "CORRUPT", 0, [f"pdfplumber-error: {exc.__class__.__name__}"]
    if page_count < 5:
        flags.append("SUSPICIOUSLY_SHORT")
    return "SUCCESS", page_count, flags


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def process_entry(session: requests.Session, entry: dict,
                  out_dir: Path, force: bool) -> dict:
    doc_type = entry["doc_type"]
    year = entry["year"]
    filename = f"{doc_type}_{year}.pdf"
    out_path = out_dir / filename

    record: dict = {
        "doc_type": doc_type,
        "year": year,
        "filename": filename,
        "url_attempted_primary": entry["urls"][0][1],
        "url_used": None,
        "url_label": None,
        "fallback_used": None,
        "attempts": [],
        "status": None,
        "page_count": 0,
        "file_size_kb": 0,
        "flags": [],
        "notes": entry.get("notes", ""),
    }

    if out_path.exists() and not force:
        print(f"  [skip] {filename} already exists")
        status, pages, flags = validate_pdf(out_path)
        record.update({
            "status": "SKIPPED_EXISTS" if status == "SUCCESS" else status,
            "page_count": pages,
            "file_size_kb": out_path.stat().st_size // 1024,
            "flags": flags,
            "url_used": entry["urls"][0][1],
            "url_label": entry["urls"][0][0],
        })
        return record

    # Try each URL in priority order.
    content: Optional[bytes] = None
    for label, url in entry["urls"]:
        print(f"  [{label}] {url}")
        ok, body, note = attempt_download(session, url)
        record["attempts"].append({"label": label, "url": url, "note": note})
        print(f"    -> {note}")
        if ok:
            content = body
            record["url_used"] = url
            record["url_label"] = label
            break
        time.sleep(1.0 + random.uniform(0, 1.0))

    # Exhausted — run fallbacks.
    if content is None:
        fb_content, fb_url, fb_name = run_fallbacks(session, entry)
        if fb_content is not None:
            content = fb_content
            record["url_used"] = fb_url
            record["url_label"] = fb_name
            record["fallback_used"] = fb_name

    if content is None:
        record["status"] = "MANUAL_REQUIRED"
        return record

    out_path.write_bytes(content)
    record["file_size_kb"] = out_path.stat().st_size // 1024

    status, pages, flags = validate_pdf(out_path)
    record["status"] = status
    record["page_count"] = pages
    record["flags"] = flags
    return record


def apply_bundle_copies(entry: dict, record: dict, out_dir: Path,
                        manifest_records: list[dict]) -> None:
    """Copy bundled files (2022 NDS → NPR_2022.pdf, MDR_2022.pdf)."""
    copies = entry.get("bundle_copies")
    if not copies or record["status"] not in ("SUCCESS", "SKIPPED_EXISTS"):
        return
    primary = out_dir / record["filename"]
    for name in copies:
        dest = out_dir / f"{name}.pdf"
        if not dest.exists():
            shutil.copy2(primary, dest)
        doc_type, year = name.rsplit("_", 1)
        copy_record = {
            "doc_type": doc_type,
            "year": int(year),
            "filename": dest.name,
            "url_attempted_primary": record["url_used"],
            "url_used": record["url_used"],
            "url_label": record.get("url_label"),
            "fallback_used": record.get("fallback_used"),
            "attempts": [],
            "status": record["status"],
            "page_count": record["page_count"],
            "file_size_kb": dest.stat().st_size // 1024,
            "flags": list(record.get("flags", [])) + ["BUNDLED_COPY"],
            "notes": f"Copy of {record['filename']} (bundled NDS/NPR/MDR 2022).",
        }
        manifest_records.append(copy_record)


def print_summary(records: list[dict]) -> None:
    print()
    print(f"{'DOC':5s}  {'YEAR':4s}  {'STATUS':20s}  {'PAGES':>6s}  {'SIZE KB':>8s}  FLAGS")
    print("-" * 80)
    for r in records:
        flags = ",".join(r.get("flags", []))
        print(f"{r['doc_type']:5s}  {r['year']:<4d}  {r['status']:20s}  "
              f"{r['page_count']:>6d}  {r['file_size_kb']:>8d}  {flags}")


def print_manual_required(records: list[dict]) -> None:
    pending = [r for r in records if r["status"] == "MANUAL_REQUIRED"]
    if not pending:
        return
    print()
    print("=" * 80)
    print("MANUAL_REQUIRED DOCUMENTS")
    print("=" * 80)
    print("The following documents could not be obtained automatically and need")
    print("to be sourced manually. For each, place the corresponding PDF at the")
    print("indicated path and re-run subsequent stages — Stage 1 will pick them up.")
    print()
    for r in pending:
        dest = Path(config.OTHER_DOCS_DIR) / r["filename"]
        print(f"  - {r['doc_type']} {r['year']}")
        print(f"      primary URL attempted: {r['url_attempted_primary']}")
        for a in r.get("attempts", []):
            print(f"        [{a['label']}] {a['url']} -> {a['note']}")
        print(f"      place PDF at: {dest}")
        if r.get("notes"):
            print(f"      notes: {r['notes']}")
        print()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true",
                    help="Re-download files even if already present.")
    args = ap.parse_args()

    out_dir = Path(config.OTHER_DOCS_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)

    session = make_session()

    print(f"Stage 0: downloading {len(DOCUMENT_MANIFEST)} documents to {out_dir}/")
    records: list[dict] = []
    for entry in DOCUMENT_MANIFEST:
        print(f"\n[{entry['doc_type']} {entry['year']}] {entry.get('source','')}")
        rec = process_entry(session, entry, out_dir, args.force)
        records.append(rec)
        apply_bundle_copies(entry, rec, out_dir, records)
        time.sleep(1.0 + random.uniform(0, 1.5))

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(records, indent=2))

    print_summary(records)
    print_manual_required(records)
    print(f"\nManifest written to {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
