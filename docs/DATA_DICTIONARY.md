# Data Dictionary — YFPI NDAA–Europe Analysis

This document describes every field in every data file produced by the pipeline. All data files use JSONL format (one JSON object per line) unless otherwise noted.

---

## `data/other_docs/manifest.json`

JSON array. One entry per strategy document attempted in Stage 0.

| Field | Type | Description |
|---|---|---|
| `doc_type` | string | Document type abbreviation: `NSS`, `QDR`, `NDS`, `NPR`, `MDR`, `NMS`, `GPR` |
| `year` | integer | Publication year of the document |
| `filename` | string | File saved to `data/other_docs/`, e.g. `NSS_2022.pdf` |
| `url_attempted_primary` | string | Primary URL tried first |
| `url_used` | string or null | URL from which the file was actually downloaded; null if all attempts failed |
| `url_label` | string or null | Descriptive label for the source (e.g. `primary-dod`, `primary-jcs`) |
| `fallback_used` | string or null | Name of the fallback strategy used, if any (e.g. `wayback`, `fas`) |
| `attempts` | array | List of `{label, url, note}` objects recording failed attempts in order |
| `status` | string | One of: `SUCCESS`, `SKIPPED_EXISTS` (file already present), `MANUAL_REQUIRED` (all attempts failed), `CORRUPT` (PDF validation failed) |
| `page_count` | integer | Number of pages in the PDF (0 if status is `MANUAL_REQUIRED`) |
| `file_size_kb` | integer | File size in kilobytes (0 if status is `MANUAL_REQUIRED`) |
| `flags` | array of strings | Optional flags: `BUNDLED_COPY` (this file is a copy of another PDF), `SUSPICIOUSLY_SHORT` |
| `notes` | string | Free-text notes on the document (e.g. classification status, bundling details) |

**Note on bundled documents:** The 2022 NDS, NPR, and MDR were published as a single DoD PDF. The manifest records three entries all pointing to the same source URL; the downloaded file is stored once as `NDS_2022.pdf` and copied to `NPR_2022.pdf` and `MDR_2022.pdf`.

---

## `data/processed/chunks/{DOC_TYPE}_{YEAR}.jsonl`

One line per section-level chunk. All fields are populated by Stage 1.

| Field | Type | Description |
|---|---|---|
| `chunk_id` | string | Globally unique chunk identifier. Format: `{doc_type_lower}_{year}_{section}_{part_suffix}`. Example: `ndaa_2022_s1234_p0`. Part suffix (`_p0`, `_p1`, …) is added only when a section was split due to exceeding ~2,000 tokens. |
| `doc_type` | string | Document type: `NDAA`, `NSS`, `QDR`, `NDS`, `NPR`, `MDR`, `NMS` |
| `doc_year` | integer | Publication year |
| `doc_title` | string | Full formal title of the document |
| `section_path` | string | Full ancestor path from root to this section, joined by ` > `. Example: `Division A (DEPARTMENT OF DEFENSE AUTHORIZATIONS) > Title XII (MATTERS RELATING TO FOREIGN NATIONS) > Subtitle B (NATO and European Partners) > Section 1234` |
| `section_number` | string | Section number as it appears in the source (e.g. `"1234"`, `"101."`) |
| `section_title` | string | Section heading text |
| `text` | string | Full extracted text of the section (or part, if split). For XML sources, all descendant text nodes joined with spaces, excluding table-of-contents markup and nested quoted amendments. For PDF sources, text extracted by `pdfplumber` or `PyMuPDF`. |
| `char_count` | integer | Length of `text` in characters |
| `token_estimate` | integer | Estimated token count (`char_count / 4`, rounded) |

---

## `data/processed/chunks/index.json`

JSON object. Summary of the entire corpus produced by Stage 1.

**Top-level fields:**
- `documents`: array of per-document entries (see below)
- `totals.documents`: total document count (31)
- `totals.chunks`: total chunk count across all documents (11,118)
- `totals.chars`: total characters across all chunks
- `totals.token_estimate`: total estimated tokens

**Per-document entry fields:**

| Field | Type | Description |
|---|---|---|
| `doc_type` | string | Document type abbreviation |
| `doc_year` | integer | Publication year |
| `source_path` | string | Path to source file (XML or PDF) |
| `chunks_path` | string | Path to output JSONL file |
| `chunk_count` | integer | Number of chunks produced |
| `total_chars` | integer | Total characters across all chunks |
| `total_token_estimate` | integer | Total estimated tokens across all chunks |
| `format` | string | `ndaa` (XML) or `pdf` |

---

## `data/processed/embeddings/{DOC_TYPE}_{YEAR}.json`

JSON array of `chunk_id` strings, in the same row order as the paired `.npy` file.

## `data/processed/embeddings/{DOC_TYPE}_{YEAR}.npy`

NumPy float32 array of shape `(N_chunks, 768)`. Each row is the L2-normalized embedding of one chunk produced by `nomic-ai/nomic-embed-text-v1.5`, using the `"search_document: "` instruction prefix. Rows correspond 1:1 to the `chunk_id` list in the paired `.json` file.

## `data/processed/embeddings/queries.json`

JSON array of query identifiers in the same row order as `queries.npy`. Each entry is `{"id": <int>, "axis": "<string>", "query": "<string>"}`.

## `data/processed/embeddings/queries.npy`

NumPy float32 array of shape `(40, 768)`. Each row is the L2-normalized embedding of one Europe-relevance query, produced using the `"search_query: "` prefix.

## `data/processed/embeddings/titles.json` / `titles.npy`

Same format: a list of unique section titles and their corresponding embeddings. Used by Stage 2 for the title-adjusted threshold system.

---

## `data/processed/filtered/{DOC_TYPE}_{YEAR}.jsonl`

One line per Europe-relevant chunk that passed Stage 2 filtering. Contains all fields from the corresponding chunk in `data/processed/chunks/`, plus the following Stage 2 fields:

| Field | Type | Description |
|---|---|---|
| `max_query_score` | float | Highest cosine similarity score across all 40 queries |
| `queries_above_threshold` | integer | Number of queries whose score met or exceeded `MEDIUM_THRESHOLD` (0.65) |
| `top_queries` | array | Queries that scored ≥ `MEDIUM_THRESHOLD`, sorted descending. Each entry: `{"query_id": <int>, "axis": "<string>", "score": <float>}` |
| `passed_by` | string | Which filter path(s) triggered: `"strong"`, `"diffuse"`, `"keyword"`, or any combination joined with `+` (e.g. `"strong+diffuse+keyword"`) |
| `pass_reason_detail` | object | Boolean flags for each path: `{"strong": bool, "diffuse": bool, "keyword": bool, "keyword_hits": [<string>]}`. `keyword_hits` lists the specific keyword terms matched. |
| `title_max_score` | float | Maximum cosine similarity of the section title embedding against all queries |
| `title_adjustment` | float | Net threshold adjustment applied from title score (negative = thresholds lowered; positive = raised) |
| `effective_thresholds` | object | Actual thresholds used after title adjustment: `{"strong": <float>, "medium": <float>}` |

---

## `data/processed/filtered/_stage2_report.json`

Machine-readable summary of Stage 2 filtering results. Useful for programmatic analysis.

**Top-level fields:**

| Field | Type | Description |
|---|---|---|
| `timestamp` | string | ISO 8601 datetime when Stage 2 completed |
| `embedding_model` | string | Model name used for embeddings |
| `thresholds` | object | Values of `STRONG_THRESHOLD`, `MEDIUM_THRESHOLD`, `TOP_K_QUERIES` at the time of this run |
| `queries.count` | integer | Number of queries in the query set (40) |
| `queries.axes` | array of strings | Unique axis labels across all queries (18) |
| `totals.documents` | integer | Documents processed (31) |
| `totals.chunks_in` | integer | Total chunks evaluated (11,118) |
| `totals.chunks_passed` | integer | Chunks that passed (5,534) |
| `totals.overall_pass_rate` | float | Pass rate as a fraction (0.4978) |
| `totals.by_path` | object | Chunk count by filter path, e.g. `{"strong+diffuse": 2556, "diffuse": 1772, ...}` |
| `totals.by_axis` | object | For each axis, the total number of query-above-threshold hits across all chunks |
| `totals.score_max_summary` | object | Distribution statistics for max-query-score across all chunks: `n`, `min`, `p25`, `median`, `p75`, `p90`, `p95`, `max`, `histogram_bins`, `histogram_counts` |
| `per_document` | array | Per-document breakdown (see below) |

**Per-document entry fields:**

| Field | Type | Description |
|---|---|---|
| `doc_type` | string | Document type |
| `year` | integer | Publication year |
| `chunks_path` | string | Path to the chunks JSONL |
| `filtered_path` | string | Path to the filtered JSONL |
| `total` | integer | Chunks evaluated |
| `passed` | integer | Chunks that passed |
| `pass_rate` | float | `passed / total` |
| `by_path` | object | Chunk count by filter path for this document |
| `axis_hits` | object | Per-axis query hit counts for this document |
| `title_score_distribution` | array of floats | `title_max_score` for every chunk in this document (in chunk order) |

---

## `data/processed/filtered/_calibration_report.md`

Human-readable Markdown report produced after manually reviewing 80 chunks sampled from the Stage 2 output. Documents:
- Overall pass rates and score distributions
- Per-pass-path false-positive estimates
- Per-axis query coverage
- Per-document pass-rate breakdown

This is a methodology deliverable intended to accompany the research paper.

---

## `data/processed/filtered/_calibration_sample.jsonl`

80-chunk sample used for manual calibration of Stage 2 thresholds. Contains all filtered-chunk fields, plus:

| Field | Type | Description |
|---|---|---|
| `sample_category` | string | Which sampling stratum the chunk came from: `STRONG_ONLY`, `DIFFUSE_ONLY`, `KEYWORD_ONLY`, `MULTIPATH`, `BORDERLINE_FAILED` (chunks just below the threshold) |
| `label` | string | Manual reviewer label: `RELEVANT`, `IRRELEVANT`, or `BORDERLINE` |
| `reviewer_notes` | string | Free-text annotation from the reviewer |
| `auto_labeled` | boolean | Whether the label was assigned automatically (true for most entries; the GUI (`src/stage2_label_gui.py`) supports human review) |
| `top_query` | object or null | For `BORDERLINE_FAILED` chunks: the single highest-scoring query `{id, axis, query, score}` |

---

## `data/processed/extracted/{DOC_TYPE}_{YEAR}.jsonl`

One line per **extracted commitment**, produced by Stage 3. A single source chunk may produce zero or more extraction lines. Chunks with no Europe content produce zero lines (but are logged in `_call_log.jsonl`).

**Provenance fields** (carried through from the filtered chunk):

| Field | Type | Description |
|---|---|---|
| `extraction_id` | string | Unique identifier: `{chunk_id}__{extraction_index}` (double underscore), where `extraction_index` is 0-based within the chunk |
| `chunk_id` | string | Source chunk identifier |
| `doc_type` | string | Document type |
| `doc_year` | integer | Publication year |
| `doc_title` | string | Full document title |
| `section_path` | string | Full ancestor section path |
| `section_number` | string | Section number |
| `section_title` | string | Section heading |

**Extracted fields** (produced by the LLM):

| Field | Type | Description |
|---|---|---|
| `factual_summary` | string | 1–2 sentence description of the commitment. Explicit content only — no inference or outside knowledge. |
| `verbatim_anchor_phrase` | string | Shortest exact phrase from the source chunk text that captures the core claim. Must appear character-for-character in the chunk (whitespace normalized). Used by Stage 5 for language-shift detection. |
| `commitment_types` | array of strings | One or more from the controlled vocabulary: `force_posture`, `basing_access`, `financial`, `alliance_assurance`, `nuclear`, `burden_sharing`, `missile_defense`, `exercises_interoperability`, `arms_transfers`, `intelligence_cyber`, `industrial_base`, `hybrid_gray_zone`, `threat_characterization`, `enlargement_partnership`, `other` |
| `geographic_scope` | array of strings | One or more geographic scopes: `NATO-wide`, `Europe-wide (unspecified)`, `Eastern Flank`, `Mediterranean`, `Black Sea`, `Arctic / High North`, `Baltic States (Estonia, Latvia, Lithuania)`, `Nordic (Norway, Sweden, Finland, Denmark, Iceland)`, `Poland`, `Romania`, `Bulgaria`, `Hungary`, `Czech Republic / Slovakia`, `Western Balkans`, `Germany`, `United Kingdom`, `France`, `Italy`, `Spain`, `Belgium`, `Netherlands`, `Greece`, `Turkey`, `Ukraine`, `Russia (as threat actor)` |
| `named_entities` | array of strings | All named programs, units, bases, agreements, treaties, persons, or institutions referenced in this commitment |
| `specific_amounts` | object | Quantitative magnitudes: `funding_usd` (integer USD or null), `personnel_count` (integer or null), `unit_count` (integer or null) |
| `salience` | string | `primary_subject` (this commitment is the main topic of the chunk) or `incidental_mention` (commitment appears in passing) |
| `temporal_scope` | string | Fiscal year, range (e.g. `"FY2022-FY2026"`), `"ongoing"`, or `"unspecified"` |
| `confidence` | string | `high` (explicit, complete information), `medium` (clear but key details inferred from context), or `low` (procedural / cross-reference to prior document we cannot see) |

**Note:** Change signals (new vs. reaffirmation, intensification, weakening) are deliberately NOT extracted at this stage. The chunk-level LLM has no cross-document visibility. Change signals are computed structurally by Stage 5 across the full extraction set.

---

## `data/processed/extracted/_call_log.jsonl`

One line per Stage 3 API call. 7,113 entries.

| Field | Type | Description |
|---|---|---|
| `timestamp` | string | ISO 8601 datetime of the call |
| `chunk_id` | string | Chunk processed |
| `doc_type` | string | Document type |
| `doc_year` | integer | Publication year |
| `model` | string | Model name used (e.g. `claude-haiku-4-5-20251001`) |
| `success` | boolean | Whether the call returned a parseable response |
| `error` | string or null | Error message if `success` is false |
| `input_tokens` | integer | Input token count as reported by the API |
| `output_tokens` | integer | Output token count |
| `cache_creation_input_tokens` | integer | Tokens written to the prompt cache on this call |
| `cache_read_input_tokens` | integer | Tokens read from the prompt cache (0 = cache miss, >0 = cache hit) |
| `latency_ms` | integer | Wall-clock latency in milliseconds |
| `stop_reason` | string | API stop reason: `end_turn` (normal), `max_tokens` (output truncated) |
| `attempt` | integer | Retry attempt number (1 = first attempt) |
| `has_europe_content` | boolean | Whether the LLM found any Europe content in the chunk |
| `n_extractions` | integer | Number of commitment records extracted (0 if `has_europe_content` is false) |

---

## `data/processed/extracted/_failures.jsonl`

One line per chunk that failed all retry attempts in Stage 3. 1,576 entries, all rate-limit errors (HTTP 429). These chunks should be retried by re-running `src/stage3_extract.py` (it is resumable by `chunk_id`).

| Field | Type | Description |
|---|---|---|
| `chunk_id` | string | Chunk that failed |
| `doc_type` | string | Document type |
| `doc_year` | integer | Publication year |
| `error` | string | Full error message including error type and HTTP status |
| `raw_response_text` | string or null | Raw response body if available, null for connection errors |
| `attempt` | integer | Final attempt number before giving up |
| `chunk_text_preview` | string | First 500 characters of chunk text for debugging |
