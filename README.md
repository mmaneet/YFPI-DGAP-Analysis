# YFPI NDAA–Europe Analysis

**Research question:** How have US defense commitments to Europe changed across American national security and defense documents from 2001 to 2026?

This repository contains the processed data outputs of a seven-stage NLP pipeline that systematically extracts, filters, and structures all Europe-relevant defense commitment language from a corpus of ~30 US policy documents — ten years of NDAAs (FY2017–FY2026) plus major strategy documents (NSS, NDS, QDR, NPR, NMS, MDR) going back to 2001. The pipeline is designed for a German Council on Foreign Relations (DGAP) research paper on the trajectory of US commitments to European security.

---

## Corpus

| Document type | Years covered | Source |
|---|---|---|
| National Defense Authorization Act (NDAA) | FY2017–FY2026 | Congress.gov XML |
| National Security Strategy (NSS) | 2002, 2006, 2010, 2015, 2017, 2022 | White House archives |
| Quadrennial Defense Review (QDR) | 2001, 2006, 2010, 2014 | DoD archive |
| National Defense Strategy (NDS) | 2018, 2022 | DoD |
| Nuclear Posture Review (NPR) | 2010, 2018, 2022 | DoD |
| Missile Defense Review (MDR) | 2019, 2022 | DoD |
| National Military Strategy (NMS) | 2004, 2011, 2015, 2022 | Joint Chiefs |

**Total:** 31 documents, 11,118 section-level chunks, 5,534 Europe-relevant chunks retained after filtering.

Note: The 2022 NDS/NPR/MDR documents are the same bundled PDF (`NDS_2022.pdf`) published by DoD simultaneously; they are stored as three separate copies and processed independently.

---

## Pipeline Overview

The pipeline has seven stages. Stages 0–3 are complete and their outputs are the primary deliverables in this repository. Stages 4–6 are implemented but have not yet been run on the full corpus.

### Stage 0 — Document Acquisition (`src/stage0_scrape.py`)

Downloads all non-NDAA strategy documents from official government URLs. NDAA XML files were already present. Writes `data/other_docs/manifest.json` recording download status, page count, file size, and any fallback URLs used for each document.

### Stage 1 — Preprocessing and Segmentation (`src/stage1_parse.py`)

Parses all source documents into a structured chunk database. Each chunk is a semantically coherent unit (a section or subsection) tagged with full provenance metadata.

- **NDAA XML parsing:** Supports two distinct XML schemas present in the corpus. NDAA years 2017–2024 use the USLM (GPO post-enactment) format with a `<pLaw>` root and `<num>/<heading>` elements. NDAA years 2025–2026 use the enrolled-bill DTD format with a `<bill>` root and `<enum>/<header>` elements. Both are handled by the same parser via root-tag detection.
- **PDF parsing:** Uses `pdfplumber` (primary) and `PyMuPDF` (fallback) to extract text from strategy documents, then segments into sections using heading-detection heuristics (all-caps lines, font size changes, numbered section patterns).
- Sections exceeding ~2,000 tokens are split into overlapping parts (`_p0`, `_p1`, …).
- Output: one JSONL file per document in `data/processed/chunks/`, plus a corpus index at `data/processed/chunks/index.json`.

### Stage 2 — Europe-Relevance Filtering (`src/stage2_filter.py`)

Reduces the 11,118-chunk corpus to the 5,534 chunks that are substantively relevant to US defense commitments to Europe. No API calls. All computation is local.

**Embedding model:** `nomic-ai/nomic-embed-text-v1.5` — Apache-2.0 licensed, 768-dimensional Matryoshka embeddings, **8,192-token context window**. Chosen over `all-MiniLM-L6-v2` (384-dim, 256-token context) because most NDAA and strategy sections exceed the MiniLM truncation limit, and Europe-relevant clauses frequently appear late in long sections.

**Query set:** 40 declarative-sentence queries spanning 18 thematic axes (Alliance core commitments, Forward presence and basing, NATO command structure, Nuclear extended deterrence, Missile defense in Europe, Burden-sharing and defense spending, Eastern flank and Russia response, Ukraine support, Nordic accession and Arctic posture, Exercises and interoperability, Intelligence and cyber cooperation, Arms transfers and FMS, NATO enlargement and partnerships, Defense industrial base cooperation, Hybrid and gray-zone threats, Theater-specific posture, Force posture review and adjustment, Russia threat characterization). See `config.py` for the full query set.

**Three-path filter:** A chunk passes if ANY of the following holds:

1. **STRONG_MATCH:** max cosine similarity across all 40 queries ≥ 0.72 (single very strong match)
2. **DIFFUSE_MATCH:** at least 8 queries score ≥ 0.65 (broad Europe-relevance across multiple axes)
3. **KEYWORD_MATCH:** chunk text contains any term from a 60-term keyword list (NATO, Article 5, EUCOM, named European NATO installations, named European allied nations, etc.)

**Title-adjusted thresholds:** Each chunk's section title is embedded separately. Titles that score high for Europe-relevance modestly lower the body thresholds (by up to 0.10), making it easier for the body to pass. Titles scoring low raise thresholds by at most 0.02. This asymmetric clamp is intentionally **FN-averse**: a section titled "European Deterrence Initiative Funding" gets a meaningful boost; a section titled "Personnel Administration" gets only a slight nudge up.

**Thresholds were empirically re-tuned** from the original specification defaults after analysis of NDAA 2022 embeddings. The Nomic model's cosine distribution on this corpus sits significantly higher than MiniLM: NDAA 2022 max-score p50 = 0.671, p90 = 0.713. The pipeline is FN-averse by design — false negatives lose research data unrecoverably, while false positives only waste Stage 3 tokens.

**Calibration:** After the first run, 80 chunks were manually reviewed (see `data/processed/filtered/_calibration_report.md` and `_calibration_sample.jsonl`). The calibration confirmed 0% false-negative rate in the reviewed borderline band. NDAA pass rate is 46% (flag threshold: should be <30% per spec; this is higher because the thresholds were tuned for FN-avoidance). Strategy document pass rates are 75–100%, consistent with their whole-document relevance.

Embeddings are cached per document to `data/processed/embeddings/` (`.npy` arrays + `.json` chunk-ID index).

### Stage 3 — Structured LLM Extraction (`src/stage3_extract.py`)

Passes each filtered chunk to `claude-haiku-4-5-20251001` with a structured extraction prompt. The LLM is used purely as a **structured extractor** — it does not reason about change over time or cross-document context. Output is one JSONL line per extracted commitment.

Key implementation details:
- **Prompt caching** on the system prompt + schema block (~2,500 tokens) using `cache_control: {"type": "ephemeral"}`. Reduces cost ~3x vs. uncached.
- Concurrency cap of 5 simultaneous requests with exponential backoff (base 2s, max 60s, max 5 retries) on rate-limit errors.
- Rate-limit failures during the run are logged to `data/processed/extracted/_failures.jsonl`. All 1,576 failures are rate-limit errors (HTTP 429), not extraction failures — these chunks should be retried.
- Full API call log in `data/processed/extracted/_call_log.jsonl` for reproducibility (timestamps, token counts, cache hit/miss, latency).
- LLM max tokens was raised from 4,096 to 8,192 mid-run after dense NDAA policy chunks generated extractions that truncated at 4,096 tokens.

### Stage 4 — Normalization and Cross-Year Clustering (`src/stage4_cluster.py`) [NOT YET RUN]

Clusters extracted commitment items across years using HDBSCAN on `all-MiniLM-L6-v2` embeddings of the factual summary text. Groups items referring to the same underlying commitment despite naming or language variation across years. Output: `data/processed/clusters/cluster_registry.json`.

### Stage 5 — Change Detection (`src/stage5_changedetect.py`) [NOT YET RUN]

Detects six types of change signals across policy threads: APPEARED, DROPPED, RESUMED, LANGUAGE_SHIFT, CROSS_DOC_DIVERGENCE, DIRECTIONAL. Maps document years to period anchors (2001, 2006, 2010, 2014, 2017, 2018, 2022, 2025).

### Stage 6 — Synthesis (`src/stage6_synthesize.py`) [NOT YET RUN]

Generates narrative synthesis across seven thematic domains using `claude-sonnet-4-5-20251001`. Domains: Force Posture and Basing, Nuclear Extended Deterrence, Missile Defense, Financial Commitments and Burden-Sharing, Alliance Assurance and Article 5, Eastern Flank and Russia Threat Response, Interoperability and Exercises.

---

## Repository Structure

```
.
├── README.md
├── PIPELINE.md                          # Full living pipeline specification
├── QUERY_GENERATION_PROMPT.md           # Prompt used to generate the 40 Europe queries
├── config.py                            # All tunable parameters (thresholds, models, paths)
├── requirements.txt                     # Python dependencies
├── docs/
│   └── DATA_DICTIONARY.md               # Field-by-field documentation of all JSON schemas
├── src/
│   ├── stage0_scrape.py
│   ├── stage1_parse.py
│   ├── stage2_filter.py
│   ├── stage2_calibrate.py
│   ├── stage2_label_gui.py
│   ├── stage3_extract.py
│   └── utils.py
└── data/
    ├── other_docs/
    │   ├── manifest.json                # Download provenance for all strategy PDFs
    │   └── *.pdf                        # 22 strategy document PDFs (source documents)
    └── processed/
        ├── chunks/
        │   ├── index.json               # Corpus index: document list + chunk counts
        │   └── {DOC_TYPE}_{YEAR}.jsonl  # Section-level chunks (31 files)
        ├── embeddings/
        │   ├── queries.json / .npy      # Embeddings for the 40 Europe queries
        │   ├── titles.json / .npy       # Embeddings for unique section titles
        │   └── {DOC_TYPE}_{YEAR}.json / .npy  # Per-document chunk embeddings
        ├── filtered/
        │   ├── _calibration_report.md   # Human-readable calibration results
        │   ├── _calibration_sample.jsonl # 80-chunk manual-review calibration sample
        │   ├── _stage2_report.json      # Machine-readable per-document filter statistics
        │   └── {DOC_TYPE}_{YEAR}.jsonl  # Europe-relevant chunks (31 files, 5,534 total)
        └── extracted/
            ├── _call_log.jsonl          # Full Stage 3 API call log (7,113 entries)
            ├── _failures.jsonl          # Rate-limit failures to retry (1,576 entries)
            └── {DOC_TYPE}_{YEAR}.jsonl  # Structured commitment extractions (30 files)
```

**What is NOT in this repo:**
- `data/ndaa/` — raw NDAA XML files (~101 MB, regenerable by re-running `src/stage0_scrape.py`)
- `OLD/` — pre-pipeline manual analysis files (RTF and CSV from earlier research phases)
- `.venv/` — Python virtual environment

---

## Reproduction

1. Clone this repository.
2. Create a Python virtual environment and install dependencies: `pip install -r requirements.txt`
3. Set your Anthropic API key in a `.env` file: `ANTHROPIC_API_KEY=sk-ant-...`
4. To regenerate NDAA XMLs: `python src/stage0_scrape.py` (downloads to `data/ndaa/`)
5. Stage 1 (chunking): `python src/stage1_parse.py`
6. Stage 2 (filtering): `python src/stage2_filter.py`
7. Stage 3 (extraction): `python src/stage3_extract.py` (uses Anthropic API; ~$15–20 for full corpus with prompt caching)

Stages 4–6 are implemented but require Stage 3 to complete without failures first.

The embedding model (`nomic-ai/nomic-embed-text-v1.5`, ~550 MB) is downloaded automatically on first run to `~/.cache/huggingface/`. Subsequent runs are fully offline for Stages 1–2.

---

## Configuration

All pipeline parameters live in `config.py`. Key values:

| Parameter | Value | Description |
|---|---|---|
| `EMBEDDING_MODEL` | `nomic-ai/nomic-embed-text-v1.5` | 768-dim, 8192-token context |
| `STRONG_THRESHOLD` | 0.72 | Single-query cosine threshold for STRONG_MATCH path |
| `MEDIUM_THRESHOLD` | 0.65 | Per-query cosine threshold for DIFFUSE_MATCH path |
| `TOP_K_QUERIES` | 8 | Number of queries that must meet MEDIUM threshold for DIFFUSE_MATCH |
| `TITLE_ADJUST_DOWN_MAX` | 0.10 | Maximum threshold reduction from Europe-positive section title |
| `TITLE_ADJUST_UP_MAX` | 0.02 | Maximum threshold increase from Europe-negative section title |
| `LLM_MODEL` | `claude-haiku-4-5-20251001` | Model used for Stage 3 extraction |
| `LLM_MAX_TOKENS` | 8192 | Max output tokens per extraction call |

---

## Data Dictionary

See `docs/DATA_DICTIONARY.md` for complete field-by-field documentation of all JSONL schemas.
