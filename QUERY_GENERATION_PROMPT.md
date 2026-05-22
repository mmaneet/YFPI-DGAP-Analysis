# Query Generation Prompt — Europe Defense Commitment Retrieval

## Paste this prompt into a fresh LLM session, then attach the email exchanges below it.

---

You are helping a research analyst build a semantic-search filter for an academic
project tracking US defense commitments to Europe. The filter scans every section
of every major US defense policy document (NDAA, NSS, NDS, QDR, NPR, MDR, NMS, GPR)
from 2001–2026 and decides which sections are relevant enough to extract structured
commitment data from.

Your job is to **produce a set of 25–40 retrieval queries** that will be embedded by
a sentence-transformer model and matched against ~11,000 document chunks via cosine
similarity. The quality of every downstream analysis depends on the queries catching
every relevant chunk without flooding the pipeline with irrelevant ones.

---

## Inputs

**Below this prompt** the analyst will paste a series of email exchanges with their
boss describing the topical scope of the research project. **Read the emails first**
and use them as your primary source of truth for what counts as "relevant."

For reference, here is the existing baseline query set that the analyst wants you to
improve and extend. **Do not just keep these — rewrite, reorder, replace, or remove
any that you think are poorly framed, redundant, or off-topic given the emails.**

```
1.  NATO collective defense obligations United States
2.  US forward-deployed forces Europe
3.  Article 5 commitment deterrence assurance
4.  European deterrence reassurance initiative posture
5.  burden-sharing European allies defense spending
6.  EUCOM European Command force structure
7.  Baltic states Poland Romania defense presence
8.  nuclear weapons Europe extended deterrence
9.  missile defense European theater
10. transatlantic alliance partnerships
11. Russia threat Europe NATO eastern flank
12. US troops stationed Germany Italy United Kingdom
13. European theater military operations exercises
14. NATO enlargement expansion membership
15. allied contributions European security
16. pre-positioning equipment Europe
17. defense cooperation agreements Europe
18. rotational forces Europe presence
19. European Phased Adaptive Approach
20. US commitment European partners security guarantees
```

Known gaps in the baseline set that the analyst has already flagged:
- No coverage of NATO command structure (SACEUR, SHAPE, NATO commands)
- No coverage of Ukraine-specific support (critical for 2022–2026 documents)
- No coverage of Finland/Sweden/Nordic NATO accession
- No coverage of intelligence sharing or cyber defense cooperation
- No coverage of arms transfers / FMS to European partners
- No coverage of hybrid warfare / Russian disinformation in Europe
- The query "EUCOM European Command force structure" stacks synonyms together
  in a way that confuses the embedding model
- Several queries are noun-phrase fragments rather than complete sentences

---

## Query Style Requirements (Critical)

The embedding model is `nomic-embed-text-v1.5`, which is trained on retrieval pairs
and rewards **query–document symmetry**: queries that read like the actual sentences
in the documents will retrieve those documents much better than keyword stacks.

**Write each query as a short complete declarative sentence (10–20 words)** that
mirrors how US defense policy documents actually phrase commitments. Examples:

- ❌ Bad: `"NATO collective defense obligations United States"` (noun-phrase fragment)
- ✅ Good: `"The United States reaffirms its commitment to NATO collective defense and Article 5."`

- ❌ Bad: `"EUCOM European Command force structure"` (synonym stack)
- ✅ Good: `"US European Command will maintain force structure to deter Russian aggression."`

- ❌ Bad: `"burden-sharing European allies defense spending"` (keyword stack)
- ✅ Good: `"European allies must increase their share of NATO defense spending toward 2% of GDP."`

- ❌ Bad: `"Baltic states Poland Romania defense presence"` (just a country list)
- ✅ Good: `"US rotational forces are deployed to Poland, Romania, and the Baltic states to deter Russia."`

When the topic is a **named program**, mention it by both full name and acronym:
- ✅ `"The European Deterrence Initiative, formerly the European Reassurance Initiative, funds forward presence."`

When the topic is **about a region**, use the region as the subject of a real
commitment sentence, not just as a tag:
- ✅ `"The United States will reinforce its presence on NATO's eastern flank in response to Russian aggression."`

When the topic is **inherently bilateral**, write it that way:
- ✅ `"The US-UK special relationship anchors nuclear and intelligence cooperation across Europe."`

---

## Topical Coverage Requirements

Your final query set must cover, at minimum, all of these axes. **Each axis should
have at least 2–3 queries** because there are usually multiple distinct sub-topics
within each:

1. **Alliance core commitments** — Article 5, NATO treaty obligations, indivisibility
   of security
2. **Forward presence / basing / posture** — permanent stations, rotational forces,
   pre-positioning, troop numbers in Germany / UK / Italy / Poland / Romania / Baltics
3. **NATO command structure** — SACEUR, SHAPE, AIRCOM, MARCOM, allied JFCs
4. **Nuclear extended deterrence** — B61 forward deployment, NATO nuclear sharing,
   strategic reassurance
5. **Missile defense in Europe** — Aegis Ashore (Romania, Poland), EPAA, NATO BMD
6. **Burden-sharing and defense spending** — 2% GDP target, allied contributions,
   capability targets
7. **Eastern flank / Russia response** — enhanced forward presence (EFP), Atlantic
   Resolve, Eastern Sentry, deterrence by denial
8. **Ukraine support** — security assistance, training, weapons transfers, USAI,
   PDA drawdowns
9. **Finland and Sweden NATO accession** — Nordic-Baltic integration, Arctic posture
10. **Exercises and interoperability** — DEFENDER-Europe, Trident Juncture,
    multinational training
11. **Intelligence and cyber cooperation** — Five Eyes Europe, NATO cyber,
    information sharing
12. **Arms transfers and FMS** — F-35 sales, M1 Abrams to Poland, HIMARS, Stinger
13. **NATO enlargement and partnerships** — Montenegro, North Macedonia, EU
    partnerships, IPCP states
14. **Defense industrial base cooperation** — co-production, technology sharing,
    DEPCAC
15. **Hybrid and gray-zone threats** — Russian disinformation, election interference,
    sabotage of undersea cables
16. **Counter-Russia messaging on specific theaters** — Black Sea, Mediterranean,
    Arctic, High North

You may add additional axes you spot in the emails. You may drop any axis that the
emails make clear is out-of-scope.

---

## Constraints

- **No fewer than 25 queries, no more than 40 queries.** More than 40 starts to
  cause computational overhead at the filtering stage without improving recall.
- **Each query must be self-contained**: do not refer to "above" or "previous."
- **Each query must be unique in semantic content**, not just wording. If two
  queries would retrieve the same chunks, drop one.
- **No queries that target a country in isolation** (e.g. just "Germany"). Every
  query must connect a country/region to a defense-policy action or commitment.
- **No editorializing**: queries should sound like the documents they're retrieving,
  not like a researcher's interpretation. "The United States will deter Russia"
  is fine; "The United States must do more to deter Russia" is not.

---

## Output Format

Return a JSON array of objects, one per query, in this exact shape:

```json
[
  {
    "id": 1,
    "axis": "Alliance core commitments",
    "query": "The United States reaffirms its commitment to NATO collective defense and Article 5.",
    "rationale": "Catches direct restatements of Article 5 obligation, which appear in nearly every NSS and NDS."
  },
  {
    "id": 2,
    "axis": "Forward presence",
    "query": "...",
    "rationale": "..."
  }
]
```

After the JSON array, include a brief **"Coverage Notes"** section (2–4 paragraphs)
summarizing:
- Which baseline queries you kept, modified, or dropped, and why
- Which gaps from the analyst's flagged list you addressed
- Any axes from the emails you weighted more or less heavily than the baseline
- Any topical concerns you spotted in the emails that weren't covered by the
  baseline at all

Do not include the original baseline list, the prompt instructions, or any other
boilerplate in your response. Just the JSON array followed by Coverage Notes.

---

## Now read the email exchanges below and produce the query set.

[Paste your boss's email exchanges here]
