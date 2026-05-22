"""Stage 2: Europe-relevance filtering via local embeddings.

For every chunk produced by Stage 1, compute cosine similarity against every
query in `config.EUROPE_QUERIES` using `nomic-embed-text-v1.5` (768-dim
Matryoshka, 8192-token context). A chunk passes if any of three filter paths
succeed:

    STRONG_MATCH   max(scores) >= STRONG_THRESHOLD
    DIFFUSE_MATCH  >= TOP_K_QUERIES scores >= MEDIUM_THRESHOLD
    KEYWORD_MATCH  chunk contains any term in EUROPE_KEYWORDS

Embeddings are cached per source document under
`data/processed/embeddings/{doc_type}_{year}.npy` (float32, L2-normalized)
with a parallel `*.json` recording the ordered chunk_id list. Queries are
embedded once and cached as `queries.npy` / `queries.json`. Re-running with
the same chunk set is therefore near-instant.

Outputs:
- `data/processed/filtered/{doc_type}_{year}.jsonl` — chunks that passed,
  with added scoring metadata
- `data/processed/filtered/_stage2_report.json` — per-document and overall
  counts, pass-rate, pass-path breakdown, score distribution
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Iterable, Optional

import numpy as np

# Make project root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from src import utils  # noqa: E402


# ---------------------------------------------------------------------------
# Embedding model
# ---------------------------------------------------------------------------

_MODEL = None  # lazy-loaded sentence-transformer instance


def get_model():
    """Load Nomic embed model once per process. Returns a SentenceTransformer."""
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    print(f"[stage2] Loading embedding model: {config.EMBEDDING_MODEL}")
    t0 = time.perf_counter()
    from sentence_transformers import SentenceTransformer
    _MODEL = SentenceTransformer(
        config.EMBEDDING_MODEL,
        trust_remote_code=config.EMBEDDING_MODEL_TRUST_REMOTE_CODE,
    )
    # Match config: Nomic v1.5 supports 8192 tokens; sentence-transformers
    # often defaults lower. Push it up.
    _MODEL.max_seq_length = min(config.EMBEDDING_MAX_TOKENS,
                                 getattr(_MODEL, "max_seq_length", 8192))
    print(f"[stage2] Model loaded in {time.perf_counter() - t0:.1f}s "
          f"(max_seq_length={_MODEL.max_seq_length})")
    return _MODEL


def embed_texts(texts: list[str], prefix: str, batch_size: int = 16) -> np.ndarray:
    """Embed a list of texts with the given Nomic prefix, return an
    L2-normalized float32 (N, dim) array."""
    if not texts:
        return np.zeros((0, config.EMBEDDING_DIMS), dtype=np.float32)
    model = get_model()
    prefixed = [prefix + t for t in texts]
    embs = model.encode(
        prefixed,
        batch_size=batch_size,
        show_progress_bar=len(prefixed) > 64,
        convert_to_numpy=True,
        normalize_embeddings=True,
    ).astype(np.float32)
    return embs


# ---------------------------------------------------------------------------
# Embedding cache I/O
# ---------------------------------------------------------------------------

def cached_query_embeddings(emb_dir: Path) -> np.ndarray:
    """Embed all queries once and cache to disk. Invalidates cache if the
    query set (texts) has changed."""
    npy_path = emb_dir / "queries.npy"
    json_path = emb_dir / "queries.json"

    current = [{"id": q["id"], "axis": q["axis"], "query": q["query"]}
               for q in config.EUROPE_QUERIES]

    if npy_path.exists() and json_path.exists():
        cached = json.loads(json_path.read_text())
        if cached == current:
            return np.load(npy_path)

    print(f"[stage2] Embedding {len(current)} queries")
    embs = embed_texts([q["query"] for q in current],
                       prefix=config.EMBEDDING_QUERY_PREFIX,
                       batch_size=8)
    emb_dir.mkdir(parents=True, exist_ok=True)
    np.save(npy_path, embs)
    json_path.write_text(json.dumps(current, indent=2))
    return embs


def cached_title_embeddings(emb_dir: Path, titles: list[str]) -> dict[str, np.ndarray]:
    """Embed each unique section_title once, cache to disk, return a mapping
    from title-string -> embedding vector (1, dim). Cache invalidates if the
    set of titles changes."""
    npy_path = emb_dir / "titles.npy"
    json_path = emb_dir / "titles.json"
    unique = sorted(set(t for t in titles if t and t.strip()))

    if npy_path.exists() and json_path.exists():
        cached_titles = json.loads(json_path.read_text())
        if cached_titles == unique:
            embs = np.load(npy_path)
            return {t: embs[i] for i, t in enumerate(cached_titles)}

    print(f"[stage2] Embedding {len(unique)} unique section titles")
    embs = embed_texts(unique,
                       prefix=config.EMBEDDING_DOCUMENT_PREFIX,
                       batch_size=64)  # titles are short -> safe larger batches
    emb_dir.mkdir(parents=True, exist_ok=True)
    np.save(npy_path, embs)
    json_path.write_text(json.dumps(unique))
    return {t: embs[i] for i, t in enumerate(unique)}


def cached_chunk_embeddings(emb_dir: Path, doc_type: str, year: int,
                             chunks: list[dict]) -> np.ndarray:
    """Embed all chunks for one document, caching on disk. Cache invalidates
    if the ordered chunk_id list has changed."""
    base = f"{doc_type}_{year}"
    npy_path = emb_dir / f"{base}.npy"
    json_path = emb_dir / f"{base}.json"

    ids = [c["chunk_id"] for c in chunks]
    if npy_path.exists() and json_path.exists():
        cached_ids = json.loads(json_path.read_text())
        if cached_ids == ids:
            return np.load(npy_path)

    print(f"[stage2] Embedding {len(chunks):>5d} chunks for {base}")
    t0 = time.perf_counter()
    embs = embed_texts([c["text"] for c in chunks],
                       prefix=config.EMBEDDING_DOCUMENT_PREFIX,
                       batch_size=16)
    dt = time.perf_counter() - t0
    print(f"[stage2]   {base}: {len(chunks)} chunks in {dt:.1f}s "
          f"({len(chunks)/dt:.1f} chunks/s)")
    emb_dir.mkdir(parents=True, exist_ok=True)
    np.save(npy_path, embs)
    json_path.write_text(json.dumps(ids))
    return embs


# ---------------------------------------------------------------------------
# Filter logic
# ---------------------------------------------------------------------------

# Pre-build keyword regex once. Whole-word for short keywords; substring for
# multi-word phrases.
def _build_keyword_regex():
    parts = []
    for kw in config.EUROPE_KEYWORDS:
        # Multi-word phrases or terms with spaces — match as substring,
        # case-insensitive, with word boundaries at the outer edges where
        # possible.
        if any(c.isspace() for c in kw):
            parts.append(re.escape(kw))
        else:
            parts.append(r"\b" + re.escape(kw) + r"\b")
    return re.compile("(?:" + "|".join(parts) + ")", re.IGNORECASE)


_KEYWORD_RE = _build_keyword_regex()


def keyword_hits(text: str) -> list[str]:
    """Return the distinct keyword terms found in `text`."""
    matches = _KEYWORD_RE.findall(text)
    # Normalize to the canonical keyword form for reporting.
    if not matches:
        return []
    canonical_lower = {kw.lower(): kw for kw in config.EUROPE_KEYWORDS}
    out: list[str] = []
    seen = set()
    for m in matches:
        c = canonical_lower.get(m.lower(), m)
        if c.lower() not in seen:
            out.append(c)
            seen.add(c.lower())
    return out


def compute_title_adjustment(title_score: float) -> float:
    """Return the amount to SUBTRACT from STRONG/MEDIUM thresholds for a
    chunk, given its `title_score` (max cosine over all queries against the
    section_title embedding).

    Positive title scores (Europe-relevant title) -> positive adjustment ->
    thresholds get lowered -> chunk passes more easily.

    Negative title scores -> negative adjustment -> thresholds get raised
    slightly -> chunk passes less easily.

    Asymmetric clamp: max +0.06 (FN-averse: positive titles can really boost
    a borderline chunk through), max -0.02 (negative titles only nudge,
    they don't gate)."""
    raw = (title_score - config.TITLE_BASELINE) * config.TITLE_SCALE
    return float(np.clip(raw, -config.TITLE_ADJUST_UP_MAX,
                         config.TITLE_ADJUST_DOWN_MAX))


def evaluate_chunk(chunk: dict, scores: np.ndarray,
                   queries: list[dict],
                   title_score: float = 0.0) -> Optional[dict]:
    """Return a filtered-chunk record if the chunk passes any path, else
    None. `scores` is a 1-D float array of length len(queries).
    `title_score` is the max cosine of section_title against the same queries.
    """
    max_score = float(scores.max())

    # Title-adjusted effective thresholds (per-chunk).
    title_adjust = compute_title_adjustment(title_score)
    eff_strong = config.STRONG_THRESHOLD - title_adjust
    eff_medium = config.MEDIUM_THRESHOLD - title_adjust

    n_medium = int((scores >= eff_medium).sum())

    strong = max_score >= eff_strong
    diffuse = n_medium >= config.TOP_K_QUERIES
    kw_terms = keyword_hits(chunk["text"])
    keyword = bool(kw_terms)

    if not (strong or diffuse or keyword):
        return None

    # Build top_queries report (those at or above effective MEDIUM threshold).
    top_indices = np.argsort(-scores)
    top_queries = []
    for idx in top_indices:
        s = float(scores[idx])
        if s < eff_medium:
            break
        q = queries[int(idx)]
        top_queries.append({
            "query_id": q["id"],
            "axis": q["axis"],
            "score": round(s, 4),
        })

    paths = []
    if strong: paths.append("strong")
    if diffuse: paths.append("diffuse")
    if keyword: paths.append("keyword")
    passed_by = "+".join(paths)

    out = dict(chunk)
    out["max_query_score"] = round(max_score, 4)
    out["queries_above_threshold"] = n_medium
    out["top_queries"] = top_queries
    out["passed_by"] = passed_by
    out["pass_reason_detail"] = {
        "strong": strong,
        "diffuse": diffuse,
        "keyword": keyword,
        "keyword_hits": kw_terms,
    }
    out["title_max_score"] = round(title_score, 4)
    out["title_adjustment"] = round(title_adjust, 4)
    out["effective_thresholds"] = {
        "strong": round(eff_strong, 4),
        "medium": round(eff_medium, 4),
    }
    return out


# ---------------------------------------------------------------------------
# Per-document processing
# ---------------------------------------------------------------------------

def process_document(doc_type: str, year: int, chunks_path: Path,
                     out_dir: Path, emb_dir: Path,
                     query_embs: np.ndarray,
                     queries: list[dict],
                     title_emb_map: dict[str, np.ndarray]) -> dict:
    """Filter one document's chunks. Return a summary dict for the report.

    `title_emb_map` maps section_title strings to their L2-normalized
    embedding vectors; used to compute the title-adjusted thresholds per
    chunk.
    """
    chunks = list(utils.read_jsonl(chunks_path))
    if not chunks:
        return {"doc_type": doc_type, "year": year, "total": 0, "passed": 0,
                "by_path": {}, "axis_hits": {}, "score_max_distribution": []}

    chunk_embs = cached_chunk_embeddings(emb_dir, doc_type, year, chunks)
    # Cosine since both sides are L2-normalized.
    scores = chunk_embs @ query_embs.T   # (N, Q)

    # Per-chunk title score = max(cos(title_emb, query_emb)).
    title_scores = np.zeros(len(chunks), dtype=np.float32)
    for i, ch in enumerate(chunks):
        title = (ch.get("section_title") or "").strip()
        emb = title_emb_map.get(title)
        if emb is None:
            continue
        title_scores[i] = float((emb @ query_embs.T).max())

    filtered: list[dict] = []
    by_path: dict[str, int] = {}
    axis_hits: dict[str, int] = {}
    max_score_distribution: list[float] = []
    title_score_distribution: list[float] = []

    for i, ch in enumerate(chunks):
        max_score_distribution.append(float(scores[i].max()))
        title_score_distribution.append(float(title_scores[i]))
        rec = evaluate_chunk(ch, scores[i], queries,
                              title_score=float(title_scores[i]))
        if rec is None:
            continue
        filtered.append(rec)
        by_path[rec["passed_by"]] = by_path.get(rec["passed_by"], 0) + 1
        for tq in rec["top_queries"]:
            axis_hits[tq["axis"]] = axis_hits.get(tq["axis"], 0) + 1

    out_path = out_dir / f"{doc_type}_{year}.jsonl"
    utils.write_jsonl(out_path, filtered)

    return {
        "doc_type": doc_type,
        "year": year,
        "chunks_path": str(chunks_path),
        "filtered_path": str(out_path),
        "total": len(chunks),
        "passed": len(filtered),
        "pass_rate": round(len(filtered) / len(chunks), 4) if chunks else 0.0,
        "by_path": by_path,
        "axis_hits": axis_hits,
        "score_max_distribution": [round(s, 4) for s in max_score_distribution],
        "title_score_distribution": [round(s, 4) for s in title_score_distribution],
    }


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def discover_chunk_files(chunks_dir: Path,
                          doc_type: Optional[str],
                          year: Optional[int]) -> list[tuple[str, int, Path]]:
    """List all (doc_type, year, jsonl_path) entries to process."""
    items: list[tuple[str, int, Path]] = []
    pat = re.compile(r"^([A-Z]{3,4})_(\d{4})\.jsonl$")
    for p in sorted(chunks_dir.iterdir()):
        m = pat.match(p.name)
        if not m:
            continue
        d, y = m.group(1), int(m.group(2))
        if doc_type and d != doc_type.upper():
            continue
        if year and y != year:
            continue
        items.append((d, y, p))
    return items


def summarize_distribution(values: list[float]) -> dict:
    """Compact histogram + percentiles for score_max distributions."""
    if not values:
        return {"n": 0}
    arr = np.array(values, dtype=np.float32)
    bins = [0.0, 0.10, 0.20, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.70, 1.01]
    hist, _ = np.histogram(arr, bins=bins)
    return {
        "n": len(values),
        "min": round(float(arr.min()), 4),
        "p25": round(float(np.percentile(arr, 25)), 4),
        "median": round(float(np.median(arr)), 4),
        "p75": round(float(np.percentile(arr, 75)), 4),
        "p90": round(float(np.percentile(arr, 90)), 4),
        "p95": round(float(np.percentile(arr, 95)), 4),
        "max": round(float(arr.max()), 4),
        "histogram_bins": [round(b, 2) for b in bins],
        "histogram_counts": [int(c) for c in hist],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--doc-type", default=None,
                    help="Restrict to one doc_type (NDAA, NSS, ...).")
    ap.add_argument("--year", type=int, default=None,
                    help="Restrict to a single year.")
    ap.add_argument("--force", action="store_true",
                    help="Re-filter even if a filtered JSONL exists.")
    args = ap.parse_args()

    if not config.EUROPE_QUERIES:
        print("ERROR: config.EUROPE_QUERIES is empty. Stage 2 cannot run.")
        print("Populate it with the output of QUERY_GENERATION_PROMPT.md first.")
        return 1

    chunks_dir = Path(config.CHUNKS_DIR)
    emb_dir = Path(config.EMBEDDINGS_DIR)
    out_dir = Path(config.FILTERED_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    emb_dir.mkdir(parents=True, exist_ok=True)

    items = discover_chunk_files(chunks_dir, args.doc_type, args.year)
    if not items:
        print(f"No chunk files found in {chunks_dir}. Run Stage 1 first.")
        return 1

    print(f"Stage 2: filtering {len(items)} source document(s) against "
          f"{len(config.EUROPE_QUERIES)} queries")
    print(f"  Thresholds: STRONG={config.STRONG_THRESHOLD}, "
          f"MEDIUM={config.MEDIUM_THRESHOLD}, TOP_K={config.TOP_K_QUERIES}")

    query_embs = cached_query_embeddings(emb_dir)
    queries = list(config.EUROPE_QUERIES)

    # Collect every unique section_title across every doc, embed once.
    all_titles: list[str] = []
    for _, _, path in items:
        for ch in utils.read_jsonl(path):
            t = (ch.get("section_title") or "").strip()
            if t:
                all_titles.append(t)
    title_emb_map = cached_title_embeddings(emb_dir, all_titles)
    print(f"[stage2] Title embedding cache: {len(title_emb_map)} unique titles")

    results: list[dict] = []
    for doc_type, year, path in items:
        out_path = out_dir / f"{doc_type}_{year}.jsonl"
        # Re-run scoring is fast once embeddings are cached, so don't skip
        # unless --force is omitted AND the output exists.
        if out_path.exists() and not args.force:
            # Try to load and reuse, but still recompute summary for the report.
            try:
                filtered_chunks = list(utils.read_jsonl(out_path))
                chunks_total = len(list(utils.read_jsonl(path)))
                results.append({
                    "doc_type": doc_type, "year": year,
                    "chunks_path": str(path),
                    "filtered_path": str(out_path),
                    "total": chunks_total,
                    "passed": len(filtered_chunks),
                    "pass_rate": round(len(filtered_chunks) / chunks_total, 4) if chunks_total else 0.0,
                    "by_path": _count_paths(filtered_chunks),
                    "axis_hits": _count_axis(filtered_chunks),
                    "score_max_distribution": [],
                    "skipped_reused": True,
                })
                print(f"  [skip] {doc_type} {year}: {len(filtered_chunks)}/{chunks_total} "
                      f"({len(filtered_chunks)/max(chunks_total,1)*100:.1f}%)")
                continue
            except Exception:
                pass

        res = process_document(doc_type, year, path, out_dir, emb_dir,
                               query_embs, queries, title_emb_map)
        results.append(res)
        print(f"  {doc_type} {year}: {res['passed']}/{res['total']} "
              f"({res['pass_rate']*100:.1f}%) by_path={res['by_path']}")

    # Aggregate
    total_in = sum(r["total"] for r in results)
    total_pass = sum(r["passed"] for r in results)
    overall_by_path: dict[str, int] = {}
    overall_axis: dict[str, int] = {}
    overall_dist: list[float] = []
    for r in results:
        for k, v in r["by_path"].items():
            overall_by_path[k] = overall_by_path.get(k, 0) + v
        for k, v in r["axis_hits"].items():
            overall_axis[k] = overall_axis.get(k, 0) + v
        overall_dist.extend(r.get("score_max_distribution", []))

    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "embedding_model": config.EMBEDDING_MODEL,
        "thresholds": {
            "STRONG_THRESHOLD": config.STRONG_THRESHOLD,
            "MEDIUM_THRESHOLD": config.MEDIUM_THRESHOLD,
            "TOP_K_QUERIES": config.TOP_K_QUERIES,
        },
        "queries": {
            "count": len(config.EUROPE_QUERIES),
            "axes": sorted({q["axis"] for q in config.EUROPE_QUERIES}),
        },
        "totals": {
            "documents": len(results),
            "chunks_in": total_in,
            "chunks_passed": total_pass,
            "overall_pass_rate": round(total_pass / total_in, 4) if total_in else 0.0,
            "by_path": overall_by_path,
            "by_axis": overall_axis,
            "score_max_summary": summarize_distribution(overall_dist),
        },
        "per_document": [
            {k: v for k, v in r.items() if k != "score_max_distribution"}
            for r in results
        ],
    }

    report_path = out_dir / "_stage2_report.json"
    report_path.write_text(json.dumps(report, indent=2))

    print()
    print(f"{'DOC':5s}  {'YEAR':4s}  {'IN':>6s}  {'PASS':>6s}  {'PCT':>6s}  "
          f"{'STR':>4s}  {'DIF':>4s}  {'KW':>4s}")
    print("-" * 60)
    for r in results:
        path_str = lambda p: r["by_path"].get(p, 0) + sum(
            v for k, v in r["by_path"].items() if k != p and p in k.split("+"))
        print(f"{r['doc_type']:5s}  {r['year']:<4d}  {r['total']:>6d}  "
              f"{r['passed']:>6d}  {r['pass_rate']*100:>5.1f}%  "
              f"{path_str('strong'):>4d}  {path_str('diffuse'):>4d}  "
              f"{path_str('keyword'):>4d}")
    print("-" * 60)
    print(f"{'TOTAL':10s}  {total_in:>6d}  {total_pass:>6d}  "
          f"{(total_pass/total_in*100 if total_in else 0):>5.1f}%")
    print(f"\nReport written to {report_path}")
    return 0


def _count_paths(chunks: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in chunks:
        p = c.get("passed_by", "?")
        out[p] = out.get(p, 0) + 1
    return out


def _count_axis(chunks: list[dict]) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in chunks:
        for tq in c.get("top_queries", []):
            a = tq.get("axis", "?")
            out[a] = out.get(a, 0) + 1
    return out


if __name__ == "__main__":
    raise SystemExit(main())
