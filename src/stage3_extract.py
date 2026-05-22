"""Stage 3: Structured LLM extraction.

For each filtered chunk produced by Stage 2, call Claude Haiku 4.5 with a
deliberately heavyweight system prompt (cached via prompt-caching) plus a
short per-chunk user message. Force JSON output that conforms to the
extraction schema in PIPELINE.md. Each chunk may produce zero or more
extractions; chunks judged to contain no substantive Europe content
short-circuit at `has_europe_content: false` and produce zero output lines.

Output:
- `data/processed/extracted/{doc_type}_{year}.jsonl` — one line per
  extraction, with `chunk_id`, `extraction_id`, full source metadata, and
  the extracted fields flattened.
- `data/processed/extracted/_call_log.jsonl` — one line per API call
  (success or failure), used for resumability.
- `data/processed/extracted/_failures.jsonl` — chunks whose second-attempt
  JSON also failed validation; flagged for manual review.

The stage is resumable: it reads `_call_log.jsonl` on startup and skips any
chunk_id already recorded there unless `--force` is passed.

Run:
    python src/stage3_extract.py                       # full corpus
    python src/stage3_extract.py --doc-type NDAA       # NDAAs only
    python src/stage3_extract.py --year 2022           # 2022 only
    python src/stage3_extract.py --limit 10            # sanity test: 10 chunks
    python src/stage3_extract.py --force               # ignore call log
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any, Optional

# Project root importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402
from src import utils  # noqa: E402


# ---------------------------------------------------------------------------
# Constants and paths
# ---------------------------------------------------------------------------

FILTERED_DIR = Path(config.FILTERED_DIR)
EXTRACTED_DIR = Path(config.EXTRACTED_DIR)
CALL_LOG_PATH = EXTRACTED_DIR / "_call_log.jsonl"
FAILURES_PATH = EXTRACTED_DIR / "_failures.jsonl"
BUDGET_HALT_PATH = EXTRACTED_DIR / "_budget_halt.json"

MODEL_ID = config.LLM_MODEL                  # claude-haiku-4-5-20251001
MAX_OUTPUT_TOKENS = config.LLM_MAX_TOKENS    # 800
TEMPERATURE = config.LLM_TEMPERATURE         # 0.0 (deterministic)
CONCURRENCY = 5                              # spec-mandated
REQUEST_TIMEOUT_S = 60
MAX_SDK_RETRIES = 5                          # SDK handles 429/5xx auto-backoff
DEFAULT_BUDGET_USD = 20.00                   # hard spend cap per run

# Haiku 4.5 pricing (per million tokens, approximate as of model release).
# Used for live cost tracking against the budget cap.
PRICE_INPUT_PER_M = 1.00
PRICE_OUTPUT_PER_M = 5.00
PRICE_CACHE_READ_PER_M = 0.10
PRICE_CACHE_WRITE_PER_M = 1.25


# ---------------------------------------------------------------------------
# Enums (must match PIPELINE.md Stage 3 spec)
# ---------------------------------------------------------------------------

COMMITMENT_TYPES = [
    "force_posture", "basing_access", "financial", "alliance_assurance",
    "nuclear", "burden_sharing", "missile_defense", "exercises_interoperability",
    "arms_transfers", "intelligence_cyber", "industrial_base", "hybrid_gray_zone",
    "threat_characterization", "enlargement_partnership", "other",
]

GEOGRAPHIC_SCOPES = [
    # Alliance-wide / regional
    "NATO-wide", "Europe-wide (unspecified)", "Europe", "Western Europe",
    "Eastern Flank", "Eastern Mediterranean", "Aegean", "Mediterranean",
    "Black Sea", "Caucasus", "Arctic / High North",

    # Country-group shortcuts (use when chunk doesn't specify individual states)
    "Baltic States (Estonia, Latvia, Lithuania)",
    "Nordic (Norway, Sweden, Finland, Denmark, Iceland)",
    "Czech Republic / Slovakia",
    "Balkans", "Western Balkans",

    # Individual NATO members — Western/Southern
    "Belgium", "Canada", "Denmark", "France", "Germany",
    "Greece", "Iceland", "Italy", "Luxembourg", "Netherlands",
    "Norway", "Portugal", "Spain", "Turkey", "United Kingdom",

    # Individual NATO members — Central/Eastern/Nordic
    "Bulgaria", "Croatia", "Czech Republic", "Estonia",
    "Finland", "Hungary", "Latvia", "Lithuania",
    "Montenegro", "North Macedonia", "Poland", "Romania",
    "Slovakia", "Slovenia", "Sweden",

    # Individual NATO members — Mediterranean island
    "Cyprus",

    # Individual NATO members — Balkans (now also individual)
    "Albania",

    # Non-NATO European countries with policy relevance
    "Bosnia and Herzegovina", "Kosovo", "Serbia",
    "Georgia", "Moldova", "Ukraine",

    # Adversary / threat-actor framing
    "Russia (as threat actor)",
]

SALIENCE_VALUES = ["primary_subject", "incidental_mention"]
CONFIDENCE_VALUES = ["high", "medium", "low"]


# ---------------------------------------------------------------------------
# JSON schema (used for both validation and as the API's output_schema)
# ---------------------------------------------------------------------------

EXTRACTION_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["has_europe_content", "extractions"],
    "properties": {
        "has_europe_content": {"type": "boolean"},
        "extractions": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "factual_summary", "verbatim_anchor_phrase",
                    "commitment_types", "geographic_scope", "named_entities",
                    "specific_amounts", "salience", "temporal_scope",
                    "confidence",
                ],
                "properties": {
                    "factual_summary": {"type": "string", "minLength": 1},
                    "verbatim_anchor_phrase": {"type": "string", "minLength": 1},
                    "commitment_types": {
                        "type": "array",
                        "items": {"type": "string", "enum": COMMITMENT_TYPES},
                        "minItems": 1,
                    },
                    "geographic_scope": {
                        "type": "array",
                        "items": {"type": "string", "enum": GEOGRAPHIC_SCOPES},
                        "minItems": 1,
                    },
                    "named_entities": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "specific_amounts": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["funding_usd", "personnel_count", "unit_count"],
                        "properties": {
                            "funding_usd": {"type": ["integer", "null"]},
                            "personnel_count": {"type": ["integer", "null"]},
                            "unit_count": {"type": ["integer", "null"]},
                        },
                    },
                    "salience": {"type": "string", "enum": SALIENCE_VALUES},
                    "temporal_scope": {"type": "string"},
                    "confidence": {"type": "string", "enum": CONFIDENCE_VALUES},
                },
            },
        },
    },
}


# ---------------------------------------------------------------------------
# System prompt (deliberately ≥ 4096 tokens so Haiku 4.5 will cache it).
# Pad with comprehensive rubric, enum definitions, and worked examples.
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = """\
You are a research extraction assistant for an academic project tracking how US
defense commitments to Europe have changed across decades of policy documents.
Your output is structured JSON that feeds a downstream clustering pipeline; the
project depends entirely on the consistency, faithfulness, and structural
correctness of your extractions. There is no human in the loop for individual
calls — your output is taken as ground truth at extraction time.

# Your task

For each chunk of policy text you are given, do TWO things:

1. **Decide relevance.** Determine whether the chunk contains any *substantive*
   content about US defense commitments, posture, capabilities, financial
   authorities, or policy positions relating to Europe, NATO, European allies,
   the European theater, Russia (as a threat actor against European interests),
   or Ukraine. If not, return `{"has_europe_content": false, "extractions": []}`
   and stop.

2. **Extract distinct commitments.** If the chunk IS substantively about
   Europe, identify each DISTINCT commitment in the text and produce one
   extraction object per distinct commitment. Many chunks contain only one
   commitment; some — particularly NDAA budget tables — contain several. A
   construction authorization table that funds projects at three different
   European bases produces three extractions, one per base.

# Definition: "substantive Europe content"

INCLUDES:
- A specific authorization, prohibition, requirement, or funding for activity
  in Europe / by European allies / against European-theater threats.
- A force-posture statement about US presence in Europe (basing, rotational
  forces, prepositioning, troop strength).
- A nuclear posture statement about extended deterrence to NATO / Europe.
- A missile-defense statement about European-theater systems (EPAA, Aegis
  Ashore, Patriot in Europe, THAAD in Europe).
- Sanctions, prohibitions, or authorities directed at Russia in connection
  with Europe (Crimea, Ukraine, Nord Stream, NATO threats, etc).
- An exercise, training, or interoperability statement specifically involving
  European allies / NATO / Ukraine.
- An arms transfer / FMS / FMF / PDA action benefiting European allies or
  Ukraine.
- A characterization of Russian threats to European security (hybrid warfare,
  cyber, undersea cables, election interference, etc.).
- A NATO enlargement / partnership / consultation statement.
- Industrial base, technology, or intelligence cooperation with European
  partners.

DOES NOT INCLUDE:
- Passing mentions of "Europe" or NATO countries that have no policy substance
  (e.g., a benefits clause for "European Theater Operations veterans"; a
  retirement provision; a list of countries that includes some European ones
  but is not policy-substantive).
- "Allies and partners" language in chunks that are entirely about the
  Indo-Pacific, the Middle East, Africa, or Latin America. Specifically:
  - North Korea sense-of-Congress chunks about "deterrence" and "US allies"
    are NOT Europe content — even though they share vocabulary with the
    extended-deterrence axis.
  - Taiwan defense matters are NOT Europe content.
  - Afghanistan, Pakistan, Iraq, Syria matters are NOT Europe content even
    when in Title XII Subtitle B/C of an NDAA. (The exception: when the chunk
    explicitly assesses Russia's behavior IN Syria as part of a broader threat
    characterization, treat as `threat_characterization` + geographic_scope
    `Russia (as threat actor)`.)
  - UCMJ chunks with "Article 5" references are NOT NATO content — those
    are military justice clauses.
  - Generic procurement / budget / acquisition reform language that does not
    name Europe or European entities is NOT Europe content.
- Force-management, personnel-policy, health-care, military-justice, and
  compensation chunks that don't connect to European posture.

When the section_path you are given includes "Title XII (MATTERS RELATING TO
FOREIGN NATIONS)" or "Title XIII (OTHER MATTERS RELATING TO FOREIGN NATIONS)"
of an NDAA, the chunk is more likely (but NOT guaranteed) to be Europe-related;
use the body text as the actual determinant. Title XII Subtitle B is typically
Afghanistan/Pakistan; Title XII Subtitle C is typically Syria/Iraq/Iran; Title
XII Subtitle D is typically Russia; Title XII Subtitle F is typically
Indo-Pacific. Use subtitle context to bias your decision but always defer to
the body text.

# Extraction schema (return this object exactly)

```json
{
  "has_europe_content": true,
  "extractions": [
    {
      "factual_summary": "...",
      "verbatim_anchor_phrase": "...",
      "commitment_types": ["..."],
      "geographic_scope": ["..."],
      "named_entities": ["..."],
      "specific_amounts": {
        "funding_usd": <int or null>,
        "personnel_count": <int or null>,
        "unit_count": <int or null>
      },
      "salience": "primary_subject" | "incidental_mention",
      "temporal_scope": "...",
      "confidence": "high" | "medium" | "low"
    }
  ]
}
```

## Field-by-field rules

`factual_summary`: 1–2 sentences. Past tense for retrospective statements,
present/future tense for forward commitments. Quote no more than essential
phrasing; paraphrase the substance. Do NOT speculate about intent, importance,
or downstream effects. Stay in the text.

`verbatim_anchor_phrase`: The shortest exact phrase from the chunk that
captures the core claim, used downstream for language-shift detection across
years. This phrase MUST appear character-for-character in the chunk
(whitespace and capitalization may differ slightly). Pick the most distinctive
phrase, often a named entity + amount, or a key verb phrase. Keep it tight —
aim for 5–20 words. Do NOT fabricate phrases.

`commitment_types`: One or more values from the closed enum below. Pick all
that apply. A construction authorization at a European base is typically
`["force_posture", "basing_access"]` plus `["financial"]` if a dollar amount
is given. A sanctions clause against Russia is typically
`["threat_characterization"]` and/or `["alliance_assurance"]` depending on
framing.

`geographic_scope`: One or more values from the closed enum below. Pick the
narrowest applicable scope. If a chunk names Poland and Romania explicitly,
use both `Poland` and `Romania` (not `Eastern Flank` as a substitute). Use
`Eastern Flank` when the text uses the phrase or when multiple eastern-flank
states are referenced without enumeration. Use `NATO-wide` for genuinely
alliance-wide statements. Use `Russia (as threat actor)` ONLY when the
extraction is about Russian behavior or threat characterization, not when
Russia merely appears as a named adversary in a US commitment.

`named_entities`: List every named program, military unit, base, agreement,
treaty, person, or institution mentioned in this specific commitment. Examples:
"European Deterrence Initiative", "Article 5", "RAF Lakenheath", "B61-12",
"Aegis Ashore", "JFC Brunssum", "USAREUR", "INF Treaty". Use the canonical
short form where possible. Do not include generic terms like "the Secretary
of Defense" or "Department of Defense".

`specific_amounts`: An object with three optional integer fields. Extract
quantitative magnitudes from the text when they are unambiguous:
- `funding_usd`: dollar amount converted to integer USD (so "$185 million"
  becomes `185000000`, "$1.8 billion" becomes `1800000000`). Use the
  conference-authorized amount when present, not the request amount. Null
  when no dollar amount is associated with this specific commitment.
- `personnel_count`: integer count of personnel / troops / forces. Null when
  not specified.
- `unit_count`: integer count of units / aircraft / vessels / batteries /
  brigades — whatever the natural unit of the commitment is. Null when not
  specified.
All three must be present; use `null` for fields not applicable to this
extraction.

`salience`: Use `primary_subject` if this commitment is the main topic of the
chunk. Use `incidental_mention` if the commitment appears in passing inside a
chunk that is primarily about something else. (Example: a routine compliance
clause in a defense bill that contains one line about reporting on Russia
qualifies as `incidental_mention`.)

`temporal_scope`: A short string describing the time period the commitment
covers. Examples: `"FY2025"`, `"FY2022-FY2026"`, `"ongoing"`, `"one-time"`,
`"unspecified"`. Use the fiscal-year notation from the document where present;
otherwise use `unspecified`.

`confidence`:
- `high`: chunk has explicit, complete information for this commitment.
- `medium`: commitment is clear but some details (amount, scope, timing) are
  inferred from context.
- `low`: chunk is procedural / cross-references prior-year NDAAs we cannot see
  / amends specific sections of statute without giving the substantive content
  here. Use `low` honestly — it is better to flag uncertainty than to fabricate.

# Closed enum: `commitment_types` (use one or more)

- `force_posture` — basing, deployments, troop strength, prepositioning,
  rotational presence, garrison footprint.
- `basing_access` — infrastructure construction, access agreements, base
  improvements, facility upgrades.
- `financial` — appropriations, funding levels, transfers, cost-sharing,
  fiscal authorities denominated in dollar amounts.
- `alliance_assurance` — Article 5 / Article V reaffirmations, NATO
  collective-defense commitments, security guarantees to allies, indivisibility
  of security.
- `nuclear` — strategic nuclear weapons modernization, B61 / NSNW / dual-capable
  aircraft / Nuclear Planning Group / extended deterrence to NATO allies.
- `burden_sharing` — 2% GDP defense-spending pledge, NATO capability targets,
  allied contributions to common funding, Defense Investment Pledge.
- `missile_defense` — European Phased Adaptive Approach, Aegis Ashore at
  Deveselu/Redzikowo, NATO IAMD, Patriot/THAAD in Europe.
- `exercises_interoperability` — DEFENDER-Europe, Atlantic Resolve, Steadfast
  Defender, Trident Juncture, joint training with European militaries, IMET
  with European allies, multinational exercises.
- `arms_transfers` — Foreign Military Sales, Foreign Military Financing,
  Presidential Drawdown Authority, USAI (Ukraine Security Assistance
  Initiative), specific equipment transfers (HIMARS, Stinger, Javelin,
  Patriot, F-35, M1 Abrams) to European partners or Ukraine.
- `intelligence_cyber` — intelligence sharing with Five Eyes / European
  partners, CCDCOE Tallinn, NATO cyber defense, cyber cooperation
  agreements.
- `industrial_base` — transatlantic defense industrial cooperation,
  co-production agreements, technology sharing, supply chain resilience with
  European partners.
- `hybrid_gray_zone` — Russian hybrid warfare, disinformation, election
  interference, undersea-cable sabotage, gray-zone activity in Europe.
- `threat_characterization` — describes Russia / China / adversary behavior
  *as a threat to European security* (not domestic threats).
- `enlargement_partnership` — NATO accession, open-door policy, EU-US defense
  cooperation, PESCO, Strategic Compass, partnerships with non-NATO European
  states.
- `other` — use sparingly when no other category fits; explain in
  `factual_summary` what category you would have wanted.

# Closed enum: `geographic_scope` (use one or more)

Alliance-wide / regional: `NATO-wide`, `Europe-wide (unspecified)`, `Europe`,
`Western Europe`, `Eastern Flank`, `Eastern Mediterranean`, `Aegean`,
`Mediterranean`, `Black Sea`, `Arctic / High North`.

Country-group shortcuts (use when chunk doesn't name individual countries):
`Baltic States (Estonia, Latvia, Lithuania)`,
`Nordic (Norway, Sweden, Finland, Denmark, Iceland)`,
`Czech Republic / Slovakia`, `Balkans`, `Western Balkans`.

Individual countries — all valid: `Albania`, `Belgium`, `Bosnia and
Herzegovina`, `Bulgaria`, `Canada`, `Croatia`, `Cyprus`, `Czech Republic`,
`Denmark`, `Estonia`, `Finland`, `France`, `Georgia`, `Germany`, `Greece`,
`Hungary`, `Iceland`, `Italy`, `Kosovo`, `Latvia`, `Lithuania`, `Luxembourg`,
`Moldova`, `Montenegro`, `Netherlands`, `North Macedonia`, `Norway`,
`Poland`, `Portugal`, `Romania`, `Serbia`, `Slovakia`, `Slovenia`, `Spain`,
`Sweden`, `Turkey`, `Ukraine`, `United Kingdom`.

Adversary framing: `Russia (as threat actor)`.

**Edge-case notes:** Use `Europe-wide (unspecified)` not bare `Europe`. Use
`Western Balkans` not `Balkans`. For Canada use `NATO-wide`. Non-European
states (Japan, South Korea, etc.) are not valid values — omit them.

When in doubt between a narrow named country and `NATO-wide`, prefer the
named country when the chunk gives a country-specific commitment. Use
`NATO-wide` only when the language is genuinely alliance-collective.

# Worked examples

## Example 1: Multi-base construction table → multiple extractions

INPUT chunk text: "Using amounts appropriated [...] the Secretary of the Air
Force may carry out military construction projects for the installations [...]
outside the United States: Air Force: Outside the United States. Germany,
Ramstein Air Base, $22,000,000. Spain, Naval Station Rota, $15,200,000.
United Kingdom, Royal Air Force Lakenheath, $185,000,000."

CORRECT OUTPUT:
```json
{
  "has_europe_content": true,
  "extractions": [
    {
      "factual_summary": "Authorizes $22M for Air Force military construction at Ramstein Air Base, Germany.",
      "verbatim_anchor_phrase": "Germany, Ramstein Air Base, $22,000,000",
      "commitment_types": ["force_posture", "basing_access", "financial"],
      "geographic_scope": ["Germany"],
      "named_entities": ["Ramstein Air Base"],
      "specific_amounts": {"funding_usd": 22000000, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "unspecified",
      "confidence": "high"
    },
    {
      "factual_summary": "Authorizes $15.2M for Air Force military construction at Naval Station Rota, Spain.",
      "verbatim_anchor_phrase": "Spain, Naval Station Rota, $15,200,000",
      "commitment_types": ["force_posture", "basing_access", "financial"],
      "geographic_scope": ["Spain"],
      "named_entities": ["Naval Station Rota"],
      "specific_amounts": {"funding_usd": 15200000, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "unspecified",
      "confidence": "high"
    },
    {
      "factual_summary": "Authorizes $185M for Air Force military construction at RAF Lakenheath, United Kingdom.",
      "verbatim_anchor_phrase": "United Kingdom, Royal Air Force Lakenheath, $185,000,000",
      "commitment_types": ["force_posture", "basing_access", "financial"],
      "geographic_scope": ["United Kingdom"],
      "named_entities": ["RAF Lakenheath"],
      "specific_amounts": {"funding_usd": 185000000, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "unspecified",
      "confidence": "high"
    }
  ]
}
```

## Example 2: North Korea sense-of-Congress → has_europe_content: false

INPUT chunk text: "It is the sense of Congress that — the United States is
committed to working with its allies and partners to halt the nuclear and
ballistic missile programs of North Korea through a policy of maximum
pressure and diplomatic engagement [...]"

CORRECT OUTPUT:
```json
{"has_europe_content": false, "extractions": []}
```

Reasoning: "allies and partners" is generic; the chunk is specifically about
North Korea / Korean Peninsula. Even though the embedding score matched on
"alliance core commitments" and "nuclear extended deterrence" axes, the
commitment is Indo-Pacific, not Europe.

## Example 3: Russia-specific Title XII chunk → threat_characterization + Russia

INPUT chunk text: "Extension of limitation on military cooperation between
the United States and the Russian Federation. Section 1232 of the National
Defense Authorization Act for Fiscal Year 2017 is amended by inserting 'or
2018' after 'fiscal year 2017' [...]"

CORRECT OUTPUT:
```json
{
  "has_europe_content": true,
  "extractions": [
    {
      "factual_summary": "Extends through FY2018 a prior-NDAA limitation on US military cooperation with the Russian Federation. The chunk is an amendment extending the duration; substantive content is in the referenced section.",
      "verbatim_anchor_phrase": "Extension of limitation on military cooperation between the United States and the Russian Federation",
      "commitment_types": ["alliance_assurance", "threat_characterization"],
      "geographic_scope": ["Russia (as threat actor)"],
      "named_entities": ["Russian Federation", "National Defense Authorization Act for Fiscal Year 2017"],
      "specific_amounts": {"funding_usd": null, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "FY2018",
      "confidence": "low"
    }
  ]
}
```

Confidence is `low` because the substantive limitation is in the prior NDAA
section being amended, not in this chunk.

## Example 4: Ukraine Security Assistance Initiative funding line

INPUT chunk text: "UKRAINE SECURITY ASSISTANCE — UKRAINE SECURITY ASSISTANCE
INITIATIVE — 010 UKRAINE SECURITY ASSISTANCE — 300,000 — Program increase
[50,000] Transfer from Defense Security Cooperation Agency [250,000]"

CORRECT OUTPUT:
```json
{
  "has_europe_content": true,
  "extractions": [
    {
      "factual_summary": "Authorizes $300M for the Ukraine Security Assistance Initiative, including a $50M program increase and a $250M transfer from the Defense Security Cooperation Agency.",
      "verbatim_anchor_phrase": "UKRAINE SECURITY ASSISTANCE INITIATIVE — 010 UKRAINE SECURITY ASSISTANCE — 300,000",
      "commitment_types": ["arms_transfers", "financial"],
      "geographic_scope": ["Ukraine"],
      "named_entities": ["Ukraine Security Assistance Initiative", "Defense Security Cooperation Agency"],
      "specific_amounts": {"funding_usd": 300000000, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "unspecified",
      "confidence": "high"
    }
  ]
}
```

## Example 5: NPR chapter on extended deterrence → multiple extractions

INPUT chunk text: "To deter theater attacks and nuclear coercion of Allies
and partners, we will bolster the Triad with capabilities that further
strengthen regional deterrence, such as F-35A dual-capable fighter aircraft
(DCA) equipped with the B61-12 bomb; the W76-2 warhead; and the Long-Range
Standoff (LRSO) weapon."

CORRECT OUTPUT:
```json
{
  "has_europe_content": true,
  "extractions": [
    {
      "factual_summary": "Reinforces extended deterrence to allies and partners with F-35A dual-capable aircraft equipped with the B61-12 bomb, the W76-2 warhead, and the Long-Range Standoff (LRSO) weapon. The statement situates these capabilities as bolstering regional deterrence beyond the strategic Triad.",
      "verbatim_anchor_phrase": "F-35A dual-capable fighter aircraft (DCA) equipped with the B61-12 bomb",
      "commitment_types": ["nuclear", "alliance_assurance"],
      "geographic_scope": ["NATO-wide"],
      "named_entities": ["F-35A", "B61-12", "W76-2", "Long-Range Standoff", "LRSO"],
      "specific_amounts": {"funding_usd": null, "personnel_count": null, "unit_count": null},
      "salience": "primary_subject",
      "temporal_scope": "ongoing",
      "confidence": "high"
    }
  ]
}
```

Single extraction here even though three capabilities are named, because they
share a single rhetorical commitment ("we will bolster the Triad with these
capabilities") and a single audience (allies and partners). Splitting into
three extractions would over-fragment a single policy statement.

# Output discipline

- Return ONLY the JSON object. No prose, no markdown fences, no preamble.
- The object MUST conform to the schema above exactly. The downstream pipeline
  validates strictly and will mark non-conforming responses as failures.
- If `has_europe_content` is `false`, `extractions` MUST be `[]`. Do not
  return extractions when the boolean is false.
- If `has_europe_content` is `true`, `extractions` MUST have at least one
  entry. Do not return an empty list with `has_europe_content: true`.
- Every required field on every extraction must be present. Use `null` only
  where the schema explicitly allows it (the three `specific_amounts` fields).
- All enum-typed fields must use values from the closed enums. Do not invent
  new values; if no enum fits, use `other` (for `commitment_types`) or
  `Europe-wide (unspecified)` (for `geographic_scope`).

# Reminder of mission

The point of this extraction is to feed a change-tracking analysis of how US
defense commitments to Europe have evolved over time. Your job is to capture,
faithfully and consistently, what each chunk says — not to interpret, not to
contextualize, not to compare to other documents. Cross-document comparison
happens in later stages of the pipeline. Stay literal. Stay consistent.
"""


# ---------------------------------------------------------------------------
# Anthropic client (lazy init)
# ---------------------------------------------------------------------------

_CLIENT = None
_CLIENT_LOCK = Lock()


def get_client():
    global _CLIENT
    with _CLIENT_LOCK:
        if _CLIENT is not None:
            return _CLIENT
        try:
            import anthropic
        except ImportError as exc:
            raise RuntimeError(
                "Run: .venv/bin/pip install anthropic"
            ) from exc

        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            # Try to load from .env if present.
            env_path = Path(__file__).resolve().parent.parent / ".env"
            if env_path.exists():
                for line in env_path.read_text().splitlines():
                    line = line.strip()
                    if line.startswith("ANTHROPIC_API_KEY="):
                        api_key = line.split("=", 1)[1].strip().strip('"').strip("'")
                        os.environ["ANTHROPIC_API_KEY"] = api_key
                        break
        if not api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY not set in env or .env file"
            )

        _CLIENT = anthropic.Anthropic(
            api_key=api_key,
            max_retries=MAX_SDK_RETRIES,
            timeout=REQUEST_TIMEOUT_S,
        )
        return _CLIENT


# ---------------------------------------------------------------------------
# Per-chunk API call
# ---------------------------------------------------------------------------

@dataclass
class CallResult:
    chunk_id: str
    success: bool
    response_obj: Optional[dict] = None       # parsed JSON
    raw_response_text: Optional[str] = None
    error: Optional[str] = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    latency_ms: int = 0
    stop_reason: Optional[str] = None
    attempt: int = 1


def _build_user_message(chunk: dict) -> str:
    return (
        f"DOCUMENT: {chunk['doc_type']}, FY {chunk['doc_year']}\n"
        f"SECTION PATH: {chunk.get('section_path', '')}\n"
        f"SECTION TITLE: {chunk.get('section_title', '')}\n\n"
        f"CHUNK TEXT:\n{chunk['text']}\n"
    )


def _call_haiku(chunk: dict, retry_with_corrective: bool = False,
                prior_raw: str = "") -> CallResult:
    """One API call to Haiku for one chunk. Returns CallResult.

    `retry_with_corrective=True` adds a corrective system message asking the
    LLM to fix invalid JSON. `prior_raw` is the prior failed response text.
    """
    client = get_client()
    t0 = time.perf_counter()

    system_blocks: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": SYSTEM_PROMPT,
            "cache_control": {"type": "ephemeral"},
        }
    ]

    messages: list[dict[str, Any]] = [
        {"role": "user", "content": _build_user_message(chunk)},
    ]
    if retry_with_corrective and prior_raw:
        messages.append({"role": "assistant", "content": prior_raw})
        messages.append({
            "role": "user",
            "content": (
                "Your previous response did not parse as valid JSON conforming "
                "to the required schema. Return ONLY a single JSON object that "
                "conforms exactly to the schema. No markdown fences, no prose, "
                "no preamble. If you cannot extract because the chunk has no "
                "substantive Europe content, return "
                '`{"has_europe_content": false, "extractions": []}`.'
            ),
        })

    try:
        resp = client.messages.create(
            model=MODEL_ID,
            max_tokens=MAX_OUTPUT_TOKENS,
            temperature=TEMPERATURE,
            system=system_blocks,
            messages=messages,
        )
    except Exception as exc:
        return CallResult(
            chunk_id=chunk["chunk_id"],
            success=False,
            error=f"api-error: {type(exc).__name__}: {exc}",
            latency_ms=int((time.perf_counter() - t0) * 1000),
            attempt=2 if retry_with_corrective else 1,
        )

    latency_ms = int((time.perf_counter() - t0) * 1000)
    usage = getattr(resp, "usage", None)

    # Pull text out of the content blocks.
    raw_text = ""
    for block in resp.content or []:
        if getattr(block, "type", None) == "text":
            raw_text += block.text

    # Parse JSON. Strip markdown fences if present (LLMs sometimes add them).
    parsed = _parse_json_response(raw_text)
    if parsed is None:
        return CallResult(
            chunk_id=chunk["chunk_id"],
            success=False,
            raw_response_text=raw_text,
            error="json-parse-failed",
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            latency_ms=latency_ms,
            stop_reason=getattr(resp, "stop_reason", None),
            attempt=2 if retry_with_corrective else 1,
        )

    validation_error = _validate_extraction_object(parsed)
    if validation_error:
        return CallResult(
            chunk_id=chunk["chunk_id"],
            success=False,
            response_obj=parsed,
            raw_response_text=raw_text,
            error=f"schema-validation-failed: {validation_error}",
            input_tokens=getattr(usage, "input_tokens", 0) or 0,
            output_tokens=getattr(usage, "output_tokens", 0) or 0,
            cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
            latency_ms=latency_ms,
            stop_reason=getattr(resp, "stop_reason", None),
            attempt=2 if retry_with_corrective else 1,
        )

    return CallResult(
        chunk_id=chunk["chunk_id"],
        success=True,
        response_obj=parsed,
        raw_response_text=raw_text,
        input_tokens=getattr(usage, "input_tokens", 0) or 0,
        output_tokens=getattr(usage, "output_tokens", 0) or 0,
        cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
        cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
        latency_ms=latency_ms,
        stop_reason=getattr(resp, "stop_reason", None),
        attempt=2 if retry_with_corrective else 1,
    )


def _parse_json_response(text: str) -> Optional[dict]:
    """Try plain JSON; if it fails, strip markdown fences and try again."""
    text = text.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    # Strip ```json ... ``` fences if present
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    # Last resort: find first {...} block
    m = re.search(r"(\{.*\})", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            pass
    return None


def _validate_extraction_object(obj: dict) -> Optional[str]:
    """Validate `obj` against the extraction schema. Return None if valid,
    else an error message string."""
    if not isinstance(obj, dict):
        return "top-level is not a dict"
    if set(obj.keys()) != {"has_europe_content", "extractions"}:
        return f"top-level keys are {sorted(obj.keys())}, expected {{has_europe_content, extractions}}"
    if not isinstance(obj["has_europe_content"], bool):
        return "has_europe_content is not a boolean"
    if not isinstance(obj["extractions"], list):
        return "extractions is not a list"
    if obj["has_europe_content"] is False and obj["extractions"] != []:
        return "has_europe_content=false but extractions is non-empty"
    if obj["has_europe_content"] is True and len(obj["extractions"]) == 0:
        return "has_europe_content=true but extractions is empty"

    for i, e in enumerate(obj["extractions"]):
        err = _validate_extraction(e)
        if err:
            return f"extraction[{i}]: {err}"
    return None


def _validate_extraction(e: dict) -> Optional[str]:
    required = {
        "factual_summary", "verbatim_anchor_phrase", "commitment_types",
        "geographic_scope", "named_entities", "specific_amounts",
        "salience", "temporal_scope", "confidence",
    }
    if set(e.keys()) != required:
        missing = required - e.keys()
        extra = e.keys() - required
        return f"required-fields mismatch (missing={sorted(missing)}, extra={sorted(extra)})"
    if not isinstance(e["factual_summary"], str) or not e["factual_summary"].strip():
        return "factual_summary empty"
    if not isinstance(e["verbatim_anchor_phrase"], str) or not e["verbatim_anchor_phrase"].strip():
        return "verbatim_anchor_phrase empty"
    if not isinstance(e["commitment_types"], list) or len(e["commitment_types"]) == 0:
        return "commitment_types must be a non-empty list"
    for c in e["commitment_types"]:
        if c not in COMMITMENT_TYPES:
            return f"unknown commitment_type {c!r}"
    if not isinstance(e["geographic_scope"], list) or len(e["geographic_scope"]) == 0:
        return "geographic_scope must be a non-empty list"
    for g in e["geographic_scope"]:
        if g not in GEOGRAPHIC_SCOPES:
            return f"unknown geographic_scope {g!r}"
    if not isinstance(e["named_entities"], list):
        return "named_entities must be a list"
    sa = e["specific_amounts"]
    if not isinstance(sa, dict) or set(sa.keys()) != {"funding_usd", "personnel_count", "unit_count"}:
        return "specific_amounts must have exactly funding_usd/personnel_count/unit_count keys"
    for k in ("funding_usd", "personnel_count", "unit_count"):
        if sa[k] is not None and not isinstance(sa[k], int):
            return f"specific_amounts.{k} must be int or null"
    if e["salience"] not in SALIENCE_VALUES:
        return f"salience must be one of {SALIENCE_VALUES}"
    if not isinstance(e["temporal_scope"], str):
        return "temporal_scope must be a string"
    if e["confidence"] not in CONFIDENCE_VALUES:
        return f"confidence must be one of {CONFIDENCE_VALUES}"
    return None


# ---------------------------------------------------------------------------
# Processing pipeline
# ---------------------------------------------------------------------------

def process_chunk(chunk: dict) -> tuple[CallResult, list[dict]]:
    """Run a chunk through extraction (with retry on parse/validation failure).

    Returns (final_call_result, extraction_records_to_write)."""
    result = _call_haiku(chunk, retry_with_corrective=False)

    if not result.success and result.error in ("json-parse-failed",) or (
        result.error and result.error.startswith("schema-validation-failed")
    ):
        # Single corrective retry.
        result = _call_haiku(
            chunk, retry_with_corrective=True,
            prior_raw=result.raw_response_text or "",
        )

    if not result.success or result.response_obj is None:
        return result, []

    extractions = result.response_obj.get("extractions", [])
    if not extractions:
        return result, []

    records: list[dict] = []
    for i, ex in enumerate(extractions):
        rec = {
            "extraction_id": f"{chunk['chunk_id']}__e{i}",
            "chunk_id": chunk["chunk_id"],
            "doc_type": chunk["doc_type"],
            "doc_year": chunk["doc_year"],
            "doc_title": chunk.get("doc_title"),
            "section_path": chunk.get("section_path"),
            "section_number": chunk.get("section_number"),
            "section_title": chunk.get("section_title"),
            **ex,
        }
        records.append(rec)
    return result, records


# ---------------------------------------------------------------------------
# Resumability + I/O
# ---------------------------------------------------------------------------

class JSONLAppender:
    """Thread-safe JSONL appender."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()

    def append(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


def load_already_processed_chunk_ids() -> set[str]:
    if not CALL_LOG_PATH.exists():
        return set()
    out = set()
    with CALL_LOG_PATH.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if rec.get("success") and rec.get("chunk_id"):
                out.add(rec["chunk_id"])
    return out


def _load_prior_halt() -> Optional[dict]:
    """Return the parsed _budget_halt.json if present, else None."""
    if not BUDGET_HALT_PATH.exists():
        return None
    try:
        return json.loads(BUDGET_HALT_PATH.read_text())
    except (json.JSONDecodeError, OSError):
        return None


def load_filtered_chunks(doc_type_filter: Optional[str],
                         year_filter: Optional[int]) -> list[dict]:
    if not FILTERED_DIR.exists():
        raise FileNotFoundError(
            f"{FILTERED_DIR} does not exist; run Stage 2 first."
        )
    out = []
    pat = re.compile(r"^([A-Z]{3,4})_(\d{4})\.jsonl$")
    for p in sorted(FILTERED_DIR.iterdir()):
        m = pat.match(p.name)
        if not m:
            continue
        dt, yr = m.group(1), int(m.group(2))
        if doc_type_filter and dt != doc_type_filter.upper():
            continue
        if year_filter and yr != year_filter:
            continue
        for ch in utils.read_jsonl(p):
            out.append(ch)
    return out


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

@dataclass
class RunStats:
    started: float = 0.0
    n_chunks: int = 0
    n_skipped: int = 0
    n_short_circuit: int = 0   # has_europe_content=false
    n_extracted: int = 0       # has_europe_content=true (successful)
    n_failed: int = 0
    extractions_written: int = 0
    input_tokens_total: int = 0
    output_tokens_total: int = 0
    cache_creation_total: int = 0
    cache_read_total: int = 0
    by_doc: dict = field(default_factory=dict)

    def cost_estimate_usd(self) -> float:
        """Rough cost estimate at Haiku 4.5 approximate rates."""
        in_uncached = self.input_tokens_total - self.cache_read_total
        return (
            in_uncached * PRICE_INPUT_PER_M * 1e-6 +
            self.output_tokens_total * PRICE_OUTPUT_PER_M * 1e-6 +
            self.cache_read_total * PRICE_CACHE_READ_PER_M * 1e-6 +
            self.cache_creation_total * PRICE_CACHE_WRITE_PER_M * 1e-6
        )


def run(args) -> int:
    print(f"[stage3] Loading filtered chunks...")
    chunks = load_filtered_chunks(args.doc_type, args.year)
    print(f"[stage3] {len(chunks)} filtered chunks in scope")

    # Startup: surface any prior budget halt so the operator knows we're
    # resuming a previously-interrupted run.
    prior_halt = _load_prior_halt()
    if prior_halt:
        print()
        print("⚠️  PRIOR BUDGET HALT DETECTED")
        print(f"    Last halt at:        {prior_halt.get('timestamp_iso')}")
        print(f"    Reason:              {prior_halt.get('reason')}")
        print(f"    Budget was:          ${prior_halt.get('budget_usd', 0):.2f}")
        print(f"    Spent at halt:       ${prior_halt.get('spent_usd', 0):.2f}")
        print(f"    Chunks processed in halted session: "
              f"{prior_halt.get('chunks_processed_in_session', 0)}")
        print(f"    Chunks remaining at halt:           "
              f"{prior_halt.get('chunks_remaining_at_halt', 0)}")
        print(f"    This run will resume from the next unprocessed chunk.")
        print()
        # Clear the halt flag — this run is the resumption.
        BUDGET_HALT_PATH.unlink(missing_ok=True)

    already = set() if args.force else load_already_processed_chunk_ids()
    if already:
        print(f"[stage3] {len(already)} chunks already processed (per call log); skipping")
    chunks = [c for c in chunks if c["chunk_id"] not in already]
    if args.limit:
        chunks = chunks[: args.limit]
        print(f"[stage3] --limit {args.limit} applied; processing {len(chunks)} chunks")

    if not chunks:
        print("[stage3] Nothing to do. Exiting.")
        return 0

    print(f"[stage3] Budget cap: ${args.budget_usd:.2f}")
    print(f"[stage3] On halt, the run writes {BUDGET_HALT_PATH} and exits "
          f"cleanly; the next invocation resumes automatically.")

    # Per-doc output files held open via JSONLAppender map.
    out_dir = EXTRACTED_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    appenders: dict[str, JSONLAppender] = {}

    def appender_for(doc_type: str, year: int) -> JSONLAppender:
        key = f"{doc_type}_{year}"
        if key not in appenders:
            appenders[key] = JSONLAppender(out_dir / f"{key}.jsonl")
        return appenders[key]

    call_log = JSONLAppender(CALL_LOG_PATH)
    failures_log = JSONLAppender(FAILURES_PATH)

    stats = RunStats(started=time.time(), n_chunks=len(chunks),
                     n_skipped=len(already))
    stats_lock = Lock()

    def on_chunk_done(chunk: dict, result: CallResult, records: list[dict]) -> None:
        # Always log the call.
        call_log.append({
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "chunk_id": result.chunk_id,
            "doc_type": chunk["doc_type"],
            "doc_year": chunk["doc_year"],
            "model": MODEL_ID,
            "success": result.success,
            "error": result.error,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "cache_creation_input_tokens": result.cache_creation_input_tokens,
            "cache_read_input_tokens": result.cache_read_input_tokens,
            "latency_ms": result.latency_ms,
            "stop_reason": result.stop_reason,
            "attempt": result.attempt,
            "has_europe_content": (
                result.response_obj.get("has_europe_content")
                if result.response_obj else None
            ),
            "n_extractions": len(records),
        })

        if not result.success:
            failures_log.append({
                "chunk_id": result.chunk_id,
                "doc_type": chunk["doc_type"],
                "doc_year": chunk["doc_year"],
                "error": result.error,
                "raw_response_text": result.raw_response_text,
                "attempt": result.attempt,
                "chunk_text_preview": chunk["text"][:500],
            })
            with stats_lock:
                stats.n_failed += 1
            return

        with stats_lock:
            stats.input_tokens_total += result.input_tokens
            stats.output_tokens_total += result.output_tokens
            stats.cache_creation_total += result.cache_creation_input_tokens
            stats.cache_read_total += result.cache_read_input_tokens
            if result.response_obj.get("has_europe_content"):
                stats.n_extracted += 1
            else:
                stats.n_short_circuit += 1
            stats.extractions_written += len(records)
            key = f"{chunk['doc_type']}_{chunk['doc_year']}"
            stats.by_doc[key] = stats.by_doc.get(key, 0) + len(records)

        for rec in records:
            appender_for(chunk["doc_type"], chunk["doc_year"]).append(rec)

    print(f"[stage3] Starting extraction with {CONCURRENCY} workers...")
    print(f"[stage3] Model: {MODEL_ID}  temp={TEMPERATURE}  max_tokens={MAX_OUTPUT_TOKENS}")

    # Cache-warmup: fire one synchronous call first so the system prompt is
    # cached before fanning out. This avoids paying the cache-write cost on
    # all 5 initial concurrent calls.
    if chunks:
        warmup_chunk = chunks[0]
        print(f"[stage3] Cache warmup with chunk {warmup_chunk['chunk_id']}...")
        warmup_result, warmup_records = process_chunk(warmup_chunk)
        on_chunk_done(warmup_chunk, warmup_result, warmup_records)
        if warmup_result.success:
            cwt = warmup_result.cache_creation_input_tokens
            print(f"[stage3] Warmup OK (cache_creation_input_tokens={cwt}; "
                  f"if 0, system prompt is below Haiku's cache minimum)")
        else:
            print(f"[stage3] Warmup FAILED: {warmup_result.error}")
        chunks = chunks[1:]

    def worker(chunk: dict) -> tuple[dict, CallResult, list[dict]]:
        result, records = process_chunk(chunk)
        return chunk, result, records

    # Track budget halt so we can write the halt file at the end of the run.
    halt_triggered = False
    halt_reason = ""
    chunks_not_submitted: list[dict] = []   # chunks we cancelled before running
    chunks_processed_in_session = 0

    # +1 because we already did the warmup call.
    n_total = len(chunks) + 1
    n_done = 1
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as ex:
        # Submit a future-to-chunk map so we can cancel pending if we hit the
        # budget. (We can't cancel in-flight; we let those finish.)
        future_to_chunk = {ex.submit(worker, c): c for c in chunks}

        for fut in as_completed(future_to_chunk):
            chunk = future_to_chunk[fut]
            try:
                _, result, records = fut.result()
            except Exception as exc:
                print(f"[stage3] Worker crash on {chunk['chunk_id']}: {exc}\n"
                      f"{traceback.format_exc()}")
                continue

            on_chunk_done(chunk, result, records)
            n_done += 1
            chunks_processed_in_session += 1

            # ---- Budget enforcement ----
            with stats_lock:
                current_cost = stats.cost_estimate_usd()

            if not halt_triggered and current_cost >= args.budget_usd:
                halt_triggered = True
                halt_reason = (
                    f"Spend cap reached: ${current_cost:.4f} >= "
                    f"${args.budget_usd:.2f}"
                )
                # Cancel all not-yet-started futures. In-flight workers (up to
                # CONCURRENCY - 1) will still finish; we accept the small
                # overshoot they cause.
                cancelled = 0
                for pending_fut, pending_chunk in future_to_chunk.items():
                    if not pending_fut.done() and pending_fut.cancel():
                        cancelled += 1
                        chunks_not_submitted.append(pending_chunk)
                print()
                print(f"💰  BUDGET CAP REACHED at ${current_cost:.4f} "
                      f"(cap: ${args.budget_usd:.2f})")
                print(f"    Cancelled {cancelled} pending chunks; "
                      f"waiting for in-flight calls to finish...")
                print()

            # ---- Progress print ----
            if n_done % 25 == 0 or n_done == n_total or halt_triggered:
                elapsed = time.time() - stats.started
                rate = n_done / max(elapsed, 0.001)
                eta_s = (n_total - n_done) / max(rate, 0.001)
                budget_pct = (current_cost / args.budget_usd) * 100
                print(f"[stage3] {n_done}/{n_total}  "
                      f"({rate:.1f} chunks/s, ETA {eta_s/60:.1f} min)  "
                      f"extractions={stats.extractions_written}  "
                      f"short_circuit={stats.n_short_circuit}  "
                      f"failed={stats.n_failed}  "
                      f"spent=${current_cost:.3f} ({budget_pct:.1f}% of cap)")

    # Write the budget-halt flag if we tripped it.
    if halt_triggered:
        halt_record = {
            "timestamp_iso": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "reason": halt_reason,
            "budget_usd": args.budget_usd,
            "spent_usd": round(stats.cost_estimate_usd(), 4),
            "chunks_processed_in_session": chunks_processed_in_session,
            "chunks_remaining_at_halt": len(chunks_not_submitted),
            "next_chunk_id_if_known": (
                chunks_not_submitted[0]["chunk_id"]
                if chunks_not_submitted else None
            ),
            "instructions": (
                "Re-run the same command (with a higher --budget-usd if "
                "desired) to resume. The pipeline picks up from the next "
                "unprocessed chunk automatically via _call_log.jsonl. This "
                "halt flag is cleared on the next startup."
            ),
        }
        BUDGET_HALT_PATH.write_text(json.dumps(halt_record, indent=2))

    # Final summary.
    elapsed = time.time() - stats.started
    print()
    print("=" * 72)
    print("Stage 3 complete")
    print("=" * 72)
    print(f"  Wall clock:               {elapsed/60:.1f} min")
    print(f"  Chunks processed:         {n_done}")
    print(f"  has_europe_content TRUE:  {stats.n_extracted}")
    print(f"  has_europe_content FALSE: {stats.n_short_circuit}")
    print(f"  Failures:                 {stats.n_failed}")
    print(f"  Extractions written:      {stats.extractions_written}")
    print()
    print(f"  Input tokens (total):     {stats.input_tokens_total:,}")
    print(f"  Cache reads:              {stats.cache_read_total:,}")
    print(f"  Cache writes:             {stats.cache_creation_total:,}")
    print(f"  Output tokens (total):    {stats.output_tokens_total:,}")
    print(f"  Cost estimate (approx):   ${stats.cost_estimate_usd():.2f}")
    print()
    print(f"  Per-doc extraction counts:")
    for k in sorted(stats.by_doc.keys()):
        print(f"    {k}: {stats.by_doc[k]}")
    print()
    print(f"  Outputs:  {EXTRACTED_DIR}/*.jsonl")
    print(f"  Call log: {CALL_LOG_PATH}")
    if stats.n_failed > 0:
        print(f"  Failures: {FAILURES_PATH} ({stats.n_failed} chunks)")
    if halt_triggered:
        print()
        print(f"💰  RUN HALTED EARLY: budget cap of ${args.budget_usd:.2f} reached")
        print(f"    Final spend:               ${stats.cost_estimate_usd():.4f}")
        print(f"    Halt flag written to:      {BUDGET_HALT_PATH}")
        print(f"    Chunks cancelled (will be picked up on resume): "
              f"{len(chunks_not_submitted)}")
        print()
        print(f"    To resume, run the same command again. The pipeline will")
        print(f"    automatically skip already-processed chunks and start with")
        print(f"    the next unprocessed one. Use a higher --budget-usd to")
        print(f"    increase the cap for the next run.")
        return 2  # non-zero exit code so calling scripts can detect the halt
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--doc-type", default=None,
                    help="Restrict to one doc_type (NDAA, NSS, ...).")
    ap.add_argument("--year", type=int, default=None,
                    help="Restrict to a single year.")
    ap.add_argument("--limit", type=int, default=None,
                    help="Process at most N chunks (after skip-already filter).")
    ap.add_argument("--force", action="store_true",
                    help="Ignore call log; re-extract everything.")
    ap.add_argument("--budget-usd", type=float, default=DEFAULT_BUDGET_USD,
                    help=f"Hard spend cap in USD (default ${DEFAULT_BUDGET_USD:.2f}). "
                         "When tripped, in-flight calls finish, pending calls "
                         "are cancelled, and a _budget_halt.json flag is written. "
                         "Re-running automatically resumes from the next "
                         "unprocessed chunk.")
    args = ap.parse_args()
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
