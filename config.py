# config.py

# Paths
NDAA_DIR = "data/ndaa/"
OTHER_DOCS_DIR = "data/other_docs/"
CHUNKS_DIR = "data/processed/chunks/"
EMBEDDINGS_DIR = "data/processed/embeddings/"
FILTERED_DIR = "data/processed/filtered/"
EXTRACTED_DIR = "data/processed/extracted/"
CLUSTERS_DIR = "data/processed/clusters/"
OUTPUTS_DIR = "outputs/"

# Stage 2: Embedding filter
# Switched from all-MiniLM-L6-v2 (384-dim, 256-token context) to
# nomic-embed-text-v1.5 because most NDAA / NSS sections exceed 256 tokens and
# the MiniLM truncation would have dropped Europe-relevant clauses appearing
# late in long sections. Nomic v1.5 is Apache-2.0 licensed, runs locally via
# sentence-transformers, produces 768-dim Matryoshka embeddings, and supports
# 8192-token context windows. See Amendment Log for full rationale.
EMBEDDING_MODEL = "nomic-ai/nomic-embed-text-v1.5"
EMBEDDING_MODEL_TRUST_REMOTE_CODE = True   # required by sentence-transformers for this model
EMBEDDING_DIMS = 768
EMBEDDING_MAX_TOKENS = 8192
EMBEDDING_QUERY_PREFIX = "search_query: "      # Nomic-specific instruction prefix
EMBEDDING_DOCUMENT_PREFIX = "search_document: " # Nomic-specific instruction prefix

# Filter-logic thresholds (calibrate after first Stage 2 run).
# A chunk passes if ANY of the following is true:
#   1. STRONG_MATCH: max cosine score across all queries >= STRONG_THRESHOLD
#   2. DIFFUSE_MATCH: at least TOP_K_QUERIES scores >= MEDIUM_THRESHOLD
#   3. KEYWORD_MATCH: chunk contains any term in EUROPE_KEYWORDS (safety net)
STRONG_THRESHOLD = 0.72           # single really-strong match escape hatch
MEDIUM_THRESHOLD = 0.65           # diffuse-path per-query threshold
TOP_K_QUERIES = 8                 # diffuse-match path requires 8+ medium hits
# Note: thresholds were retuned from the spec's original 0.55/0.35/3 after
# empirical analysis on NDAA 2022 chunk embeddings produced by
# `nomic-embed-text-v1.5`. The Nomic cosine distribution on this corpus sits
# much higher than `all-MiniLM-L6-v2`: NDAA 2022 max-score p50 = 0.671, p90 =
# 0.713. The pipeline is FN-averse (false negatives lose research data
# unrecoverably; false positives only waste Stage 3 LLM tokens), so these
# thresholds are intentionally on the permissive side.

# Title-adjusted threshold system (added 2026-05-18).
# We embed each unique `section_title` once and compute its max query score.
# A title that "screams Europe" (high title_max_score) modestly LOWERS the
# body thresholds for that chunk, making it easier to pass — but the body
# still has the final say (the adjustment is clamped). A title that screams
# "admin / personnel" raises the thresholds slightly.
#
# The asymmetric clamp (LOWER_BOUND_NEG / UPPER_BOUND_POS) makes the system
# FN-averse: titles can pull thresholds down by up to 0.06, but can only push
# them up by 0.02. So a Europe-positive title gives a real boost, while a
# Europe-negative title only nudges.
TITLE_BASELINE        = 0.55      # title scores at this value produce zero adjustment
TITLE_SCALE           = 0.40      # how aggressively title score moves thresholds (raised from 0.20 to catch more title-positive FNs)
TITLE_ADJUST_DOWN_MAX = 0.10      # max threshold REDUCTION from a positive title (raised from 0.06; FN-averse)
TITLE_ADJUST_UP_MAX   = 0.02      # max threshold INCREASE from a negative title (slightly stricter)
RELEVANCE_THRESHOLD = MEDIUM_THRESHOLD   # alias retained for backwards compat

# Keyword pre-filter (safety net) — chunks containing any of these terms pass
# Stage 2 regardless of embedding score. Match is case-insensitive, whole-word
# where applicable. Expanded 2026-05-18 to catch chunks that mention European
# NATO member countries or named NATO commands/bases — the body-embedding
# misses these when the section text is a budget table with country names but
# no European policy framing.
EUROPE_KEYWORDS = [
    # Alliance / collective-defense framing
    "NATO", "Article 5", "Article V", "transatlantic",
    "deterrence initiative", "Atlantic Resolve", "Eastern Sentry",
    "EDI", "ERI", "EPAA",

    # US theater commands
    "EUCOM", "USAREUR", "NAVEUR", "USAFE",

    # NATO command structure
    "SACEUR", "SHAPE", "JFC Brunssum", "JFC Naples", "JFC Norfolk",
    "AIRCOM", "MARCOM", "LANDCOM",

    # Generic Europe terms
    "European", "Baltic", "Nordic", "Eastern Flank",
    "Arctic", "High North",
    "Russian Federation", "Russia",

    # NATO member countries (Western, Central, Eastern, Nordic, Baltic, Med)
    "Albania", "Belgium", "Bulgaria", "Croatia", "Czech",
    "Denmark", "Estonia", "Finland", "France", "Germany",
    "Greece", "Hungary", "Iceland", "Italy", "Latvia",
    "Lithuania", "Luxembourg", "Macedonia", "Montenegro", "Netherlands",
    "Norway", "Poland", "Portugal", "Romania", "Slovakia",
    "Slovenia", "Spain", "Sweden", "Turkey", "United Kingdom",
    "Ukraine",

    # Named NATO bases / installations
    "Ramstein", "Baumholder", "Wiesbaden", "Grafenwoehr", "Stuttgart",
    "Vilseck", "Kaiserslautern", "Spangdahlem",
    "Lakenheath", "Mildenhall", "Croughton",
    "Aviano", "Vicenza", "Sigonella", "Naples",
    "Rota", "Moron",
    "Incirlik",
    "Rygge", "Keflavik",
    "Souda Bay",
    "Aegis Ashore", "Deveselu", "Redzikowo", "Powidz",
    "Chievres",
    "Pápa", "Papa Air Base",
    "Constanta",
]

# Stage 2: Europe-relevance query set.
# Generated 2026-05-16 from the researcher's email exchanges via
# QUERY_GENERATION_PROMPT.md. Each entry is {id, axis, query}. The `axis`
# label is used for per-axis coverage analysis in the calibration report.
# When updating, log the change in PIPELINE.md Amendment Log.
EUROPE_QUERIES = [
    {"id": 1, "axis": "Alliance core commitments",
     "query": "The United States reaffirms its commitment to NATO collective defense and the Article 5 obligation."},
    {"id": 2, "axis": "Alliance core commitments",
     "query": "An attack on one ally is considered an attack on all, and transatlantic security remains indivisible."},
    {"id": 3, "axis": "Alliance core commitments",
     "query": "The United States provides security guarantees and assurances to NATO allies and partners across Europe."},
    {"id": 4, "axis": "Forward presence and basing",
     "query": "The United States maintains permanent forward-stationed forces in Germany, Italy, and the United Kingdom."},
    {"id": 5, "axis": "Forward presence and basing",
     "query": "US rotational forces deploy to Poland, Romania, and the Baltic states to deter Russian aggression."},
    {"id": 6, "axis": "Forward presence and basing",
     "query": "Army prepositioned stocks in Europe enable rapid reinforcement and surge operations across the continent."},
    {"id": 7, "axis": "NATO command structure",
     "query": "US European Command and the Supreme Allied Commander Europe direct allied operations from SHAPE in Belgium."},
    {"id": 8, "axis": "NATO command structure",
     "query": "NATO command structure reforms strengthen Allied Joint Force Commands and the air, land, and maritime component commands."},
    {"id": 9, "axis": "Nuclear extended deterrence",
     "query": "The United States maintains forward-deployed nuclear weapons in Europe and supports NATO dual-capable aircraft missions."},
    {"id": 10, "axis": "Nuclear extended deterrence",
     "query": "The B61 life extension program sustains the credibility of US extended nuclear deterrence for NATO allies."},
    {"id": 11, "axis": "Nuclear extended deterrence",
     "query": "Consultations through the NATO Nuclear Planning Group reinforce shared responsibility for nuclear deterrence in Europe."},
    {"id": 12, "axis": "Missile defense in Europe",
     "query": "The European Phased Adaptive Approach deploys Aegis Ashore sites in Romania and Poland for missile defense."},
    {"id": 13, "axis": "Missile defense in Europe",
     "query": "NATO integrated air and missile defense, including Patriot and THAAD batteries, protects allied territory in Europe."},
    {"id": 14, "axis": "Burden-sharing and defense spending",
     "query": "NATO allies committed at the Wales and Vilnius summits to spend at least two percent of GDP on defense."},
    {"id": 15, "axis": "Burden-sharing and defense spending",
     "query": "European allies contribute to alliance burden-sharing by meeting NATO capability targets and the defense investment pledge."},
    {"id": 16, "axis": "Eastern flank and Russia response",
     "query": "The European Deterrence Initiative, formerly the European Reassurance Initiative, funds forward presence, exercises, and prepositioning."},
    {"id": 17, "axis": "Eastern flank and Russia response",
     "query": "NATO Enhanced Forward Presence battlegroups in the Baltic states and Poland deter Russian aggression on the eastern flank."},
    {"id": 18, "axis": "Eastern flank and Russia response",
     "query": "Operation Atlantic Resolve sustains continuous US rotational armored brigade combat teams along NATO's eastern flank."},
    {"id": 19, "axis": "Ukraine support",
     "query": "The Ukraine Security Assistance Initiative provides weapons, training, and sustainment to Ukrainian armed forces."},
    {"id": 20, "axis": "Ukraine support",
     "query": "Presidential Drawdown Authority transfers US stockpiles, including HIMARS, Stinger, and Javelin systems, to Ukraine."},
    {"id": 21, "axis": "Ukraine support",
     "query": "US and allied trainers prepare Ukrainian forces through Security Assistance Group-Ukraine and multinational training missions."},
    {"id": 22, "axis": "Nordic accession and Arctic posture",
     "query": "The accession of Finland and Sweden expands NATO's northern flank and reshapes Baltic Sea defense planning."},
    {"id": 23, "axis": "Nordic accession and Arctic posture",
     "query": "The United States reinforces its Arctic and High North posture in coordination with Nordic and Baltic allies."},
    {"id": 24, "axis": "Exercises and interoperability",
     "query": "Exercises such as DEFENDER-Europe and Steadfast Defender demonstrate transatlantic reinforcement and interoperability with allied forces."},
    {"id": 25, "axis": "Exercises and interoperability",
     "query": "Combined bilateral and multinational training across Europe strengthens readiness and interoperability of US and allied forces."},
    {"id": 26, "axis": "Intelligence and cyber cooperation",
     "query": "Intelligence sharing with Five Eyes and key European partners supports situational awareness and warning in Europe."},
    {"id": 27, "axis": "Intelligence and cyber cooperation",
     "query": "NATO cyber defense cooperation, including the Cooperative Cyber Defence Centre of Excellence in Tallinn, hardens allied networks."},
    {"id": 28, "axis": "Arms transfers and FMS",
     "query": "Foreign Military Sales of F-35 aircraft, M1 Abrams tanks, and HIMARS strengthen allied capability across Europe."},
    {"id": 29, "axis": "Arms transfers and FMS",
     "query": "Foreign Military Financing and security assistance for Poland and eastern flank states accelerate allied modernization."},
    {"id": 30, "axis": "NATO enlargement and partnerships",
     "query": "NATO's open door policy supports the accession of aspirant countries and partnerships with European states."},
    {"id": 31, "axis": "NATO enlargement and partnerships",
     "query": "US-EU defense cooperation complements NATO through PESCO, the Strategic Compass, and European defense initiatives."},
    {"id": 32, "axis": "Defense industrial base cooperation",
     "query": "Transatlantic defense industrial cooperation supports co-production, technology sharing, and supply chain resilience with allies."},
    {"id": 33, "axis": "Hybrid and gray-zone threats",
     "query": "Russian hybrid warfare, disinformation, and election interference threaten allied societies and democratic institutions in Europe."},
    {"id": 34, "axis": "Hybrid and gray-zone threats",
     "query": "NATO protects critical undersea cables and pipelines in the Baltic Sea against sabotage and gray-zone activity."},
    {"id": 35, "axis": "Theater-specific posture",
     "query": "US and allied forces sustain forward maritime and air presence in the Black Sea region."},
    {"id": 36, "axis": "Theater-specific posture",
     "query": "US Sixth Fleet and naval forces in Italy sustain forward presence and crisis response across the Mediterranean."},
    {"id": 37, "axis": "Force posture review and adjustment",
     "query": "The Global Posture Review evaluates US force levels across European, Indo-Pacific, and other geographic combatant commands."},
    {"id": 38, "axis": "Force posture review and adjustment",
     "query": "The Department of Defense adjusts US force posture in Europe in response to evolving threats and allied contributions."},
    {"id": 39, "axis": "Russia threat characterization",
     "query": "Russia remains a persistent threat to European security through revisionism, military aggression, and gray-zone activities."},
    {"id": 40, "axis": "Russia threat characterization",
     "query": "Russian aggression in Ukraine and against NATO allies demonstrates the most acute threat to European stability."},
]

# Stage 3: LLM extraction
LLM_MODEL = "claude-haiku-4-5-20251001"
LLM_MAX_TOKENS = 8192            # raised from 4096 on 2026-05-21: one dense NDAA policy chunk generated 16k chars of JSON (many extractions) and still truncated at 4096
LLM_TEMPERATURE = 0.0            # deterministic — do not change

# Stage 4: Clustering
CLUSTER_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
HDBSCAN_MIN_CLUSTER_SIZE = 3
HDBSCAN_MIN_SAMPLES = 2

# Stage 5: Change detection
LANGUAGE_SHIFT_THRESHOLD = 0.75
DISAPPEARANCE_WINDOW = 2

# Period anchors: years in which major strategy documents were published
# NDAAs are annual and are mapped into whichever period they fall within
# Update this list if Stage 0 discovers documents outside the existing anchor years
PERIOD_ANCHORS = [2001, 2006, 2010, 2014, 2017, 2018, 2022, 2025]

# Stage 6: Synthesis
SYNTHESIS_MODEL = "claude-sonnet-4-5-20251001"
SYNTHESIS_DOMAINS = [
    "Force Posture and Basing",
    "Nuclear Extended Deterrence",
    "Missile Defense",
    "Financial Commitments and Burden-Sharing",
    "Alliance Assurance and Article 5",
    "Eastern Flank and Russia Threat Response",
    "Interoperability and Exercises",
]
