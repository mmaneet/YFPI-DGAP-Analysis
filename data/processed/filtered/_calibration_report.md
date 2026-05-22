# Stage 2 Calibration Report

**Generated:** 2026-05-18T14:43:54  
**Embedding model:** `nomic-ai/nomic-embed-text-v1.5`  
**Thresholds:** STRONG=`0.72`, MEDIUM=`0.65`, TOP_K=`8`  
**Query set:** 40 queries across 18 axes  

## Overall results

- Documents processed: **31**
- Chunks evaluated: **11,118**
- Chunks passed: **5,534** (49.8%)

### Pass-path breakdown

| Path | Count | % of passed |
|------|------:|-----------:|
| `strong+diffuse` | 2,556 | 46.2% |
| `diffuse` | 1,772 | 32.0% |
| `strong+diffuse+keyword` | 739 | 13.4% |
| `keyword` | 241 | 4.4% |
| `diffuse+keyword` | 115 | 2.1% |
| `strong` | 109 | 2.0% |
| `strong+keyword` | 2 | 0.0% |

### Per-axis coverage (queries-above-threshold hits)

Counts how often each thematic axis contributed to a chunk's qualifying scores. Axes with very low counts may have ineffective queries; axes with very high counts may be over-represented.

| Axis | Hits |
|------|-----:|
| Alliance core commitments | 12,290 |
| Ukraine support | 12,205 |
| Forward presence and basing | 10,013 |
| Force posture review and adjustment | 9,928 |
| Nuclear extended deterrence | 9,571 |
| Arms transfers and FMS | 6,931 |
| Theater-specific posture | 5,679 |
| NATO enlargement and partnerships | 4,977 |
| Hybrid and gray-zone threats | 4,193 |
| Russia threat characterization | 4,026 |
| Exercises and interoperability | 4,022 |
| Eastern flank and Russia response | 3,928 |
| Missile defense in Europe | 3,655 |
| NATO command structure | 3,536 |
| Burden-sharing and defense spending | 2,976 |
| Nordic accession and Arctic posture | 2,918 |
| Intelligence and cyber cooperation | 1,946 |
| Defense industrial base cooperation | 1,683 |

### Pass rates by doc_type

| Doc type | Chunks in | Passed | Pass % |
|----------|----------:|-------:|-------:|
| MDR | 91 | 85 | 93.4% |
| NDAA | 10,209 | 4,720 | 46.2% |
| NDS | 80 | 74 | 92.5% |
| NMS | 63 | 54 | 85.7% |
| NPR | 147 | 140 | 95.2% |
| NSS | 234 | 202 | 86.3% |
| QDR | 294 | 259 | 88.1% |

**Red flag check:** NDAA pass rate should be <30% (most NDAA sections are administrative). NSS/NDS/NPR/QDR/NMS pass rates should be 60-100% (their entire purpose is defense strategy).

### Per-document detail

| Doc | Year | In | Passed | % | Strong | Diffuse | Keyword |
|-----|-----:|---:|-------:|--:|-------:|--------:|--------:|
| MDR | 2019 | 23 | 22 | 95.7% | 22 | 22 | 6 |
| MDR | 2022 | 68 | 63 | 92.7% | 58 | 62 | 32 |
| NDAA | 2017 | 926 | 416 | 44.9% | 231 | 370 | 71 |
| NDAA | 2018 | 754 | 415 | 55.0% | 255 | 382 | 69 |
| NDAA | 2019 | 829 | 418 | 50.4% | 261 | 396 | 54 |
| NDAA | 2020 | 1,214 | 602 | 49.6% | 354 | 570 | 89 |
| NDAA | 2021 | 1,138 | 554 | 48.7% | 329 | 516 | 78 |
| NDAA | 2022 | 863 | 469 | 54.4% | 276 | 436 | 65 |
| NDAA | 2023 | 1,689 | 625 | 37.0% | 336 | 589 | 98 |
| NDAA | 2024 | 1,016 | 522 | 51.4% | 271 | 496 | 90 |
| NDAA | 2025 | 632 | 283 | 44.8% | 156 | 256 | 53 |
| NDAA | 2026 | 1,148 | 416 | 36.2% | 204 | 381 | 91 |
| NDS | 2018 | 12 | 11 | 91.7% | 10 | 11 | 6 |
| NDS | 2022 | 68 | 63 | 92.7% | 58 | 62 | 32 |
| NMS | 2004 | 29 | 24 | 82.8% | 21 | 24 | 1 |
| NMS | 2011 | 10 | 10 | 100.0% | 9 | 10 | 6 |
| NMS | 2015 | 12 | 11 | 91.7% | 11 | 11 | 5 |
| NMS | 2022 | 12 | 9 | 75.0% | 6 | 9 | 3 |
| NPR | 2010 | 66 | 64 | 97.0% | 63 | 63 | 34 |
| NPR | 2018 | 13 | 13 | 100.0% | 13 | 13 | 6 |
| NPR | 2022 | 68 | 63 | 92.7% | 58 | 62 | 32 |
| NSS | 2002 | 17 | 15 | 88.2% | 10 | 13 | 8 |
| NSS | 2006 | 56 | 42 | 75.0% | 30 | 39 | 14 |
| NSS | 2010 | 26 | 24 | 92.3% | 22 | 24 | 15 |
| NSS | 2015 | 30 | 28 | 93.3% | 24 | 28 | 16 |
| NSS | 2017 | 69 | 59 | 85.5% | 56 | 58 | 20 |
| NSS | 2022 | 36 | 34 | 94.4% | 26 | 31 | 26 |
| QDR | 2001 | 38 | 29 | 76.3% | 24 | 25 | 7 |
| QDR | 2006 | 59 | 57 | 96.6% | 55 | 57 | 22 |
| QDR | 2010 | 134 | 119 | 88.8% | 111 | 115 | 31 |
| QDR | 2014 | 63 | 54 | 85.7% | 46 | 51 | 17 |

### max-score distribution across all chunks

- n = 11,118
- min / p25 / median / p75 / p90 / p95 / max = 0.4762 / 0.6388 / 0.6669 / 0.6943 / 0.7272 / 0.7521 / 0.8585

Histogram:

| bin | count |
|-----|------:|
| 0.00 – 0.10 | 0 |
| 0.10 – 0.20 | 0 |
| 0.20 – 0.30 | 0 |
| 0.30 – 0.35 | 0 |
| 0.35 – 0.40 | 0 |
| 0.40 – 0.45 | 0 |
| 0.45 – 0.50 | 3 |
| 0.50 – 0.55 | 25 |
| 0.55 – 0.60 | 673 |
| 0.60 – 0.70 | 8,094 |
| 0.70 – 1.01 | 2,323 |

## Calibration sample for manual review

A balanced sample of **80** chunks was written to `data/processed/filtered/_calibration_sample.jsonl`. Sample composition:

| Category | Count |
|----------|------:|
| STRONG_ONLY | 10 |
| DIFFUSE_ONLY | 15 |
| KEYWORD_ONLY | 10 |
| MULTIPATH | 10 |
| BORDERLINE_FAILED | 35 |

**To review:** open `_calibration_sample.jsonl`, set each record's `label` field to `RELEVANT`, `IRRELEVANT`, or `BORDERLINE` based on whether the chunk contains substantive US-defense-commitment-to-Europe content. Add reviewer notes where helpful. Then re-run `python src/stage2_calibrate.py --score` to get false-positive / false-negative rates and threshold-tuning recommendations.

---

## Acceptance criteria

- False positive rate (% IRRELEVANT among above-boundary samples) **must be < 15%**
- False negative rate (% RELEVANT among BORDERLINE_FAILED samples) **must be < 20%**

If either is violated, adjust thresholds in `config.py`, re-run Stage 2 with `--force`, and re-sample.

---

## Scored calibration results

- Total labeled: 80 of 80

| Category | RELEVANT | IRRELEVANT | BORDERLINE | FP rate | FN rate |
|----------|---------:|-----------:|-----------:|--------:|--------:|
| STRONG_ONLY | 0 | 9 | 1 | 90.0% | — |
| DIFFUSE_ONLY | 0 | 15 | 0 | 100.0% | — |
| KEYWORD_ONLY | 5 | 3 | 2 | 30.0% | — |
| MULTIPATH | 3 | 4 | 3 | 40.0% | — |
| BORDERLINE_FAILED | 0 | 35 | 0 | — | 0.0% |

**Overall false-positive rate (above boundary): 68.9%**  (31 / 45)
**Overall false-negative rate (within borderline band): 0.0%**  (0 / 35)

### Threshold tuning recommendations

- ⚠️ False-positive rate exceeds 15%. **Increase** `STRONG_THRESHOLD`, `MEDIUM_THRESHOLD`, or `TOP_K_QUERIES`.

