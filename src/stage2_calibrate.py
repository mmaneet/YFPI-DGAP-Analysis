"""Stage 2 calibration sampler and report generator.

Produces `data/processed/filtered/_calibration_sample.jsonl` for manual
review and `data/processed/filtered/_calibration_report.md` summarizing the
filter's behavior across the full corpus.

The sample is deterministic (fixed random seed) so reviewer disagreements
are reproducible.

Usage:
  python src/stage2_calibrate.py            # build sample and report
  python src/stage2_calibrate.py --score    # after labels are added, compute
                                            # precision/recall/threshold tuning
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean, median

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from src import utils  # noqa: E402


# Sample sizes — rebalanced 2026-05-18 toward false-negative aversion.
# The pipeline philosophy is that FNs are unrecoverable (lose research data)
# while FPs only cost Stage 3 LLM tokens; the calibration sample is
# oversampled in the below-boundary band so we have more power to detect FNs.
SAMPLE_STRONG_ONLY = 10
SAMPLE_DIFFUSE_ONLY = 15
SAMPLE_KEYWORD_ONLY = 10
SAMPLE_BORDERLINE_FAILED = 35      # widened below-boundary band: max_score < MEDIUM
SAMPLE_MULTIPATH = 10              # chunks that passed via 2+ paths
SAMPLE_TOTAL_TARGET = (SAMPLE_STRONG_ONLY + SAMPLE_DIFFUSE_ONLY
                       + SAMPLE_KEYWORD_ONLY + SAMPLE_BORDERLINE_FAILED
                       + SAMPLE_MULTIPATH)

# Wider below-boundary band so we catch chunks well below the cutoff that
# might still be relevant. Old band [0.55, MEDIUM+0.05); new [0.50, MEDIUM).
BORDERLINE_FAILED_LOW = 0.50

SEED = 20260518


def load_filtered_chunks() -> list[dict]:
    """All chunks that passed Stage 2, across all documents."""
    filtered_dir = Path(config.FILTERED_DIR)
    out = []
    for p in sorted(filtered_dir.glob("*.jsonl")):
        if p.name.startswith("_"):
            continue
        out.extend(utils.read_jsonl(p))
    return out


def load_below_boundary_chunks() -> list[dict]:
    """Chunks that did NOT pass the filter but have max_score in
    [BORDERLINE_FAILED_LOW, MEDIUM_THRESHOLD) — candidates for false
    negatives. Wider band than originally specified because the pipeline is
    FN-averse."""
    chunks_dir = Path(config.CHUNKS_DIR)
    emb_dir = Path(config.EMBEDDINGS_DIR)

    if not (emb_dir / "queries.npy").exists():
        print("ERROR: queries.npy not found; run Stage 2 first.")
        return []
    qe = np.load(emb_dir / "queries.npy")

    # Build set of passed chunk_ids for quick exclusion.
    passed_ids = {c["chunk_id"] for c in load_filtered_chunks()}

    below = []
    for chunks_path in sorted(chunks_dir.glob("*.jsonl")):
        if chunks_path.name == "index.json":
            continue
        m = chunks_path.stem.split("_")
        if len(m) < 2:
            continue
        emb_path = emb_dir / f"{chunks_path.stem}.npy"
        if not emb_path.exists():
            continue
        chunks = list(utils.read_jsonl(chunks_path))
        ce = np.load(emb_path)
        scores = ce @ qe.T
        for i, ch in enumerate(chunks):
            if ch["chunk_id"] in passed_ids:
                continue
            mx = float(scores[i].max())
            if BORDERLINE_FAILED_LOW <= mx < config.MEDIUM_THRESHOLD:
                ch = dict(ch)
                ch["max_query_score"] = round(mx, 4)
                ch["n_medium"] = int((scores[i] >= config.MEDIUM_THRESHOLD).sum())
                top_idx = int(scores[i].argmax())
                q = config.EUROPE_QUERIES[top_idx]
                ch["top_query"] = {"id": q["id"], "axis": q["axis"],
                                    "query": q["query"], "score": mx}
                below.append(ch)
    return below


def load_prior_labels() -> dict[str, tuple[str, str]]:
    """Read the existing calibration_sample.jsonl (if any) and return a
    chunk_id -> (label, reviewer_notes) map. Used to preserve manually-
    assigned labels across re-sampling so we don't redo work."""
    sample_path = Path(config.FILTERED_DIR) / "_calibration_sample.jsonl"
    if not sample_path.exists():
        return {}
    out = {}
    for rec in utils.read_jsonl(sample_path):
        if rec.get("label"):
            out[rec["chunk_id"]] = (rec["label"],
                                     rec.get("reviewer_notes", ""))
    return out


def build_sample() -> list[dict]:
    """Build the calibration sample as a list of records ready for manual
    labeling. Each record has a `label` field initialized to null; reviewer
    fills in RELEVANT / IRRELEVANT / BORDERLINE.

    Pre-existing labels from a prior `_calibration_sample.jsonl` are
    preserved by chunk_id so we don't redo manual review for chunks that
    survive multiple sampling passes."""
    rng = random.Random(SEED)
    prior = load_prior_labels()
    if prior:
        print(f"[calibrate] Found {len(prior)} pre-existing labels; "
              f"will preserve any that survive the new sample.")

    passed = load_filtered_chunks()
    by_path: dict[str, list[dict]] = defaultdict(list)
    for c in passed:
        path = c.get("passed_by", "?")
        if path == "strong":
            by_path["strong_only"].append(c)
        elif path == "diffuse":
            by_path["diffuse_only"].append(c)
        elif path == "keyword":
            by_path["keyword_only"].append(c)
        elif "+" in path:
            by_path["multipath"].append(c)

    def sample(group: list[dict], n: int) -> list[dict]:
        if not group:
            return []
        return rng.sample(group, min(n, len(group)))

    out: list[dict] = []

    for kind, pool, n in [
        ("STRONG_ONLY", by_path["strong_only"], SAMPLE_STRONG_ONLY),
        ("DIFFUSE_ONLY", by_path["diffuse_only"], SAMPLE_DIFFUSE_ONLY),
        ("KEYWORD_ONLY", by_path["keyword_only"], SAMPLE_KEYWORD_ONLY),
        ("MULTIPATH", by_path["multipath"], SAMPLE_MULTIPATH),
    ]:
        for c in sample(pool, n):
            out.append(_make_review_record(c, sample_category=kind))

    print(f"[calibrate] Loading below-boundary chunks (may take a minute)...")
    below = load_below_boundary_chunks()
    below_sample = sample(below, SAMPLE_BORDERLINE_FAILED)
    for c in below_sample:
        out.append(_make_review_record(c, sample_category="BORDERLINE_FAILED"))

    # Apply prior labels by chunk_id (preserves manual review work).
    n_preserved = 0
    for rec in out:
        prior_entry = prior.get(rec["chunk_id"])
        if prior_entry:
            rec["label"], rec["reviewer_notes"] = prior_entry
            rec["auto_labeled"] = True
            n_preserved += 1
    if prior:
        print(f"[calibrate] Preserved {n_preserved}/{len(out)} labels from "
              f"prior sample; {len(out) - n_preserved} new chunks need review.")

    rng.shuffle(out)   # de-bias reviewer ordering
    return out


def _make_review_record(chunk: dict, sample_category: str) -> dict:
    """Build a compact reviewer-facing record (drops verbose fields)."""
    return {
        "label": None,    # reviewer fills in: RELEVANT | IRRELEVANT | BORDERLINE
        "reviewer_notes": "",
        "sample_category": sample_category,
        "chunk_id": chunk["chunk_id"],
        "doc_type": chunk["doc_type"],
        "doc_year": chunk["doc_year"],
        "section_path": chunk.get("section_path", ""),
        "section_title": chunk.get("section_title", ""),
        "passed_by": chunk.get("passed_by"),
        "max_query_score": chunk.get("max_query_score"),
        "queries_above_threshold": chunk.get("queries_above_threshold"),
        "top_queries": chunk.get("top_queries"),
        "top_query": chunk.get("top_query"),
        "pass_reason_detail": chunk.get("pass_reason_detail"),
        "text_preview": chunk["text"][:1000] + ("..." if len(chunk["text"]) > 1000 else ""),
    }


def build_summary_report(sample_records: list[dict]) -> str:
    """Generate the calibration report Markdown."""
    filtered_dir = Path(config.FILTERED_DIR)
    rpt_path = filtered_dir / "_stage2_report.json"
    if not rpt_path.exists():
        return "_stage2_report.json not found; run Stage 2 first.\n"
    rpt = json.loads(rpt_path.read_text())

    lines: list[str] = []
    lines.append("# Stage 2 Calibration Report")
    lines.append("")
    lines.append(f"**Generated:** {rpt.get('timestamp','?')}  ")
    lines.append(f"**Embedding model:** `{rpt['embedding_model']}`  ")
    th = rpt["thresholds"]
    lines.append(
        f"**Thresholds:** STRONG=`{th['STRONG_THRESHOLD']}`, "
        f"MEDIUM=`{th['MEDIUM_THRESHOLD']}`, "
        f"TOP_K=`{th['TOP_K_QUERIES']}`  "
    )
    lines.append(f"**Query set:** {rpt['queries']['count']} queries across "
                 f"{len(rpt['queries']['axes'])} axes  ")
    lines.append("")

    # Overall counts
    tot = rpt["totals"]
    lines.append("## Overall results")
    lines.append("")
    lines.append(f"- Documents processed: **{tot['documents']}**")
    lines.append(f"- Chunks evaluated: **{tot['chunks_in']:,}**")
    lines.append(f"- Chunks passed: **{tot['chunks_passed']:,}** "
                 f"({tot['overall_pass_rate']*100:.1f}%)")
    lines.append("")

    # By pass-path
    lines.append("### Pass-path breakdown")
    lines.append("")
    lines.append("| Path | Count | % of passed |")
    lines.append("|------|------:|-----------:|")
    passed = tot["chunks_passed"]
    by_path = tot["by_path"]
    for path in sorted(by_path.keys(), key=lambda k: -by_path[k]):
        n = by_path[path]
        pct = (n / passed * 100) if passed else 0
        lines.append(f"| `{path}` | {n:,} | {pct:.1f}% |")
    lines.append("")

    # By axis
    lines.append("### Per-axis coverage (queries-above-threshold hits)")
    lines.append("")
    lines.append("Counts how often each thematic axis contributed to a chunk's "
                 "qualifying scores. Axes with very low counts may have "
                 "ineffective queries; axes with very high counts may be "
                 "over-represented.")
    lines.append("")
    lines.append("| Axis | Hits |")
    lines.append("|------|-----:|")
    for axis, n in sorted(tot["by_axis"].items(), key=lambda kv: -kv[1]):
        lines.append(f"| {axis} | {n:,} |")
    lines.append("")

    # Per-doc-type pass rates
    by_type: dict[str, dict] = defaultdict(lambda: {"in": 0, "out": 0})
    for d in rpt["per_document"]:
        bt = by_type[d["doc_type"]]
        bt["in"] += d["total"]
        bt["out"] += d["passed"]
    lines.append("### Pass rates by doc_type")
    lines.append("")
    lines.append("| Doc type | Chunks in | Passed | Pass % |")
    lines.append("|----------|----------:|-------:|-------:|")
    for d, agg in sorted(by_type.items()):
        pct = agg["out"] / agg["in"] * 100 if agg["in"] else 0
        lines.append(f"| {d} | {agg['in']:,} | {agg['out']:,} | {pct:.1f}% |")
    lines.append("")
    lines.append("**Red flag check:** NDAA pass rate should be <30% (most NDAA "
                 "sections are administrative). NSS/NDS/NPR/QDR/NMS pass rates "
                 "should be 60-100% (their entire purpose is defense strategy).")
    lines.append("")

    # Per-document detail
    lines.append("### Per-document detail")
    lines.append("")
    lines.append("| Doc | Year | In | Passed | % | Strong | Diffuse | Keyword |")
    lines.append("|-----|-----:|---:|-------:|--:|-------:|--------:|--------:|")
    for d in sorted(rpt["per_document"],
                    key=lambda x: (x["doc_type"], x["year"])):
        bp = d.get("by_path", {})
        # Decompose combined paths into their components.
        s = sum(v for k, v in bp.items() if "strong" in k)
        diff = sum(v for k, v in bp.items() if "diffuse" in k)
        kw = sum(v for k, v in bp.items() if "keyword" in k)
        pct = d["pass_rate"] * 100
        lines.append(f"| {d['doc_type']} | {d['year']} | {d['total']:,} | "
                     f"{d['passed']:,} | {pct:.1f}% | {s:,} | {diff:,} | {kw:,} |")
    lines.append("")

    # Score distribution
    sd = tot["score_max_summary"]
    lines.append("### max-score distribution across all chunks")
    lines.append("")
    if "n" in sd and sd["n"] > 0:
        lines.append(f"- n = {sd['n']:,}")
        lines.append(f"- min / p25 / median / p75 / p90 / p95 / max = "
                     f"{sd['min']} / {sd['p25']} / {sd['median']} / "
                     f"{sd['p75']} / {sd['p90']} / {sd['p95']} / {sd['max']}")
        lines.append("")
        lines.append("Histogram:")
        lines.append("")
        lines.append("| bin | count |")
        lines.append("|-----|------:|")
        for i in range(len(sd["histogram_counts"])):
            lo, hi = sd["histogram_bins"][i], sd["histogram_bins"][i + 1]
            lines.append(f"| {lo:.2f} – {hi:.2f} | {sd['histogram_counts'][i]:,} |")
        lines.append("")

    # Sample for review
    lines.append("## Calibration sample for manual review")
    lines.append("")
    lines.append(f"A balanced sample of **{len(sample_records)}** chunks was "
                 "written to `data/processed/filtered/_calibration_sample.jsonl`. "
                 "Sample composition:")
    lines.append("")
    sample_by_kind = Counter(r["sample_category"] for r in sample_records)
    lines.append("| Category | Count |")
    lines.append("|----------|------:|")
    for k in ["STRONG_ONLY", "DIFFUSE_ONLY", "KEYWORD_ONLY", "MULTIPATH",
              "BORDERLINE_FAILED"]:
        lines.append(f"| {k} | {sample_by_kind.get(k, 0)} |")
    lines.append("")
    lines.append("**To review:** open `_calibration_sample.jsonl`, set each "
                 "record's `label` field to `RELEVANT`, `IRRELEVANT`, or "
                 "`BORDERLINE` based on whether the chunk contains substantive "
                 "US-defense-commitment-to-Europe content. Add reviewer notes "
                 "where helpful. Then re-run `python src/stage2_calibrate.py "
                 "--score` to get false-positive / false-negative rates and "
                 "threshold-tuning recommendations.")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Acceptance criteria")
    lines.append("")
    lines.append("- False positive rate (% IRRELEVANT among above-boundary "
                 "samples) **must be < 15%**")
    lines.append("- False negative rate (% RELEVANT among BORDERLINE_FAILED "
                 "samples) **must be < 20%**")
    lines.append("")
    lines.append("If either is violated, adjust thresholds in `config.py`, "
                 "re-run Stage 2 with `--force`, and re-sample.")

    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Scoring mode (after labels are added)
# ---------------------------------------------------------------------------

def score_labels(sample_path: Path) -> str:
    """After reviewer has labeled the sample, compute FP/FN and append to the
    report. Returns the appended markdown."""
    if not sample_path.exists():
        return "_calibration_sample.jsonl not found.\n"
    sample = list(utils.read_jsonl(sample_path))
    labeled = [r for r in sample if r.get("label") in ("RELEVANT",
                                                        "IRRELEVANT",
                                                        "BORDERLINE")]
    if not labeled:
        return ("No labels found in calibration sample. Edit each record's "
                "`label` field to RELEVANT / IRRELEVANT / BORDERLINE first.\n")

    lines: list[str] = []
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## Scored calibration results")
    lines.append("")
    lines.append(f"- Total labeled: {len(labeled)} of {len(sample)}")
    lines.append("")

    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in labeled:
        by_cat[r["sample_category"]].append(r)

    lines.append("| Category | RELEVANT | IRRELEVANT | BORDERLINE | FP rate | FN rate |")
    lines.append("|----------|---------:|-----------:|-----------:|--------:|--------:|")
    overall_fp = overall_pos = 0
    overall_fn = overall_neg = 0
    for cat in ["STRONG_ONLY", "DIFFUSE_ONLY", "KEYWORD_ONLY", "MULTIPATH",
                "BORDERLINE_FAILED"]:
        rs = by_cat.get(cat, [])
        if not rs:
            lines.append(f"| {cat} | – | – | – | – | – |")
            continue
        n_rel = sum(1 for r in rs if r["label"] == "RELEVANT")
        n_irrel = sum(1 for r in rs if r["label"] == "IRRELEVANT")
        n_bord = sum(1 for r in rs if r["label"] == "BORDERLINE")
        n = len(rs)
        if cat == "BORDERLINE_FAILED":
            # Below-boundary chunks — relevant ones here are false negatives.
            fp = "—"
            fn = n_rel / n if n else 0
            fn_str = f"{fn*100:.1f}%"
            overall_fn += n_rel
            overall_neg += n
        else:
            # Above-boundary chunks — irrelevant ones here are false positives.
            fp = n_irrel / n if n else 0
            fp_str = f"{fp*100:.1f}%"
            fn = "—"
            overall_fp += n_irrel
            overall_pos += n
            fn_str = "—"
            fp = fp_str
        lines.append(f"| {cat} | {n_rel} | {n_irrel} | {n_bord} | "
                     f"{fp if cat != 'BORDERLINE_FAILED' else '—'} | "
                     f"{fn_str if cat == 'BORDERLINE_FAILED' else '—'} |")

    lines.append("")
    if overall_pos:
        lines.append(f"**Overall false-positive rate (above boundary): "
                     f"{overall_fp/overall_pos*100:.1f}%**  "
                     f"({overall_fp} / {overall_pos})")
    if overall_neg:
        lines.append(f"**Overall false-negative rate (within borderline band): "
                     f"{overall_fn/overall_neg*100:.1f}%**  "
                     f"({overall_fn} / {overall_neg})")
    lines.append("")

    # Threshold tuning recommendations
    lines.append("### Threshold tuning recommendations")
    lines.append("")
    if overall_pos and overall_fp / overall_pos > 0.15:
        lines.append("- ⚠️ False-positive rate exceeds 15%. **Increase** "
                     "`STRONG_THRESHOLD`, `MEDIUM_THRESHOLD`, or `TOP_K_QUERIES`.")
    if overall_neg and overall_fn / overall_neg > 0.20:
        lines.append("- ⚠️ False-negative rate exceeds 20%. **Decrease** "
                     "`MEDIUM_THRESHOLD` or `TOP_K_QUERIES`, or **add more "
                     "queries** to the axes where false negatives clustered.")
    if (overall_pos and overall_fp / overall_pos <= 0.15
            and overall_neg and overall_fn / overall_neg <= 0.20):
        lines.append("- ✅ Both acceptance criteria met. Thresholds are calibrated.")
    lines.append("")

    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--score", action="store_true",
                    help="Score an already-labeled sample.")
    args = ap.parse_args()

    filtered_dir = Path(config.FILTERED_DIR)
    sample_path = filtered_dir / "_calibration_sample.jsonl"
    report_path = filtered_dir / "_calibration_report.md"

    if args.score:
        appended = score_labels(sample_path)
        if report_path.exists():
            existing = report_path.read_text()
            # Strip any prior scored section before re-appending.
            marker = "## Scored calibration results"
            idx = existing.find(marker)
            if idx > 0:
                # Find the "---" that precedes it.
                cut_at = existing.rfind("---", 0, idx)
                if cut_at > 0:
                    existing = existing[:cut_at].rstrip() + "\n"
            report_path.write_text(existing + appended)
        else:
            report_path.write_text(appended)
        print(f"Scored results appended to {report_path}")
        return 0

    # Build sample + initial report
    print("[calibrate] Building calibration sample...")
    sample = build_sample()
    utils.write_jsonl(sample_path, sample)
    print(f"[calibrate] Wrote {len(sample)} sample records to {sample_path}")

    report = build_summary_report(sample)
    report_path.write_text(report)
    print(f"[calibrate] Wrote report to {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
