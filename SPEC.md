# NYC Sidewalk Shed Audit — Specification

Status: active. Supersedes the original prototype design.

## 1. The inversion

The prototype treated camera vision as primary and permit records as a lookup.
That is backwards, and measurably so: the bundled legacy permit CSV is an export
of DOB's retired BIS system, whose sidewalk-shed rows stop at issuance
2020-05-01. Nothing in it is current, so "visible shed + lapsed permit" reduced
to "a shed exists in Manhattan". The permit join contributed no information.

**Permit records are primary. Vision is corroboration.**

The product leads with a fact computable citywide, at zero inference cost, with
no camera coverage and no API key: **how long each sidewalk shed has stood.**

> **Headline, regenerated from the committed snapshot:** **9,582 in-force
> Sidewalk Shed permits across 7,805 distinct buildings (BINs)** — `rbx6-tga4`,
> snapshot 2026-08-16. Across all three shed work types: **15,074 coverage
> timelines across 9,789 buildings**, of which **7,796 have stood a year or
> more and 263 five years or more** (elapsed coverage; see below).

**Coverage convention, stated once and used everywhere.** A permit is in force
on day D when `issued_date <= D <= expired_date` — **both bounds inclusive**.
The distinction is not cosmetic: on this snapshot the strict reading gives 9,516
Sidewalk Shed permits and the inclusive one 9,582. Every figure in SPEC, in
`run_meta.json`, and in the report uses the inclusive definition, and each is
reproducible from the cached pull.

Duration is the story. Illegality is a rare, heavily caveated secondary flag.

**Two duration metrics, both shipped, never interchangeable.** They answer
different questions, so the definition travels next to the number everywhere
either appears:

| | Definition | Median | Mean | 5+ years |
|---|---|---|---|---|
| `elapsed_coverage_days` | **HEADLINE.** Longest unbroken stretch that has actually *elapsed*. Breaks at any gap, truncated at today. | 366 | 477 | **263** |
| `permitted_coverage_days` | The same span including any part still to run. "How long is this authorised for?" | — | — | 286 |
| `age_since_first_permit_days` | First permit to today, **ignoring gaps** — what DOB's public shed map reports | 497 | 884 | **2,789** |

**Why elapsed rather than the permit window.** 73% of in-force windows extend
past today, by a median of 76 days. Reporting the window as "how long the shed
has stood" credits a site with time that has not happened: the longest site in
the corpus reads 3,467 permitted days against **3,196 actually elapsed**,
because its permit runs to 2027-05-14. Every duration threshold, priority score
and ranking uses the elapsed figure.

The gap between them is itself a finding: a site with eight years since its
first permit but three years of continuous coverage is more interesting than
either figure alone, and `coverage_shortfall_days` records the difference.
Continuous coverage mechanically yields fewer long-standing sites, which is
exactly the direction the definitional difference predicts — so a smaller count
here is not a contradiction of a larger published one.

**Our unit is buildings with coverage in force. DOB counts sheds/structures.**
One building can carry several shed permits and one shed can span buildings, so
figures with different denominators are not in conflict; they are different
measurements.

**Every figure in this document is computed over our own pull.** No externally
reported figure is restated here as fact.

## 2. Locked decisions

1. **Live BIN-keyed ingest.** Primary source is `rbx6-tga4` (DOB NOW: Build –
   Approved Permits), filtered to work types Sidewalk Shed, Supported Scaffold,
   Suspended Scaffold. Also `xubg-57si` (DOB NOW Safety – Facades / FISP).
   `ipu4-2q9a`, the bundled CSVs, and the `2jy7-cddj` view are **historical
   only** — see §6.
2. **Duration leads.** Illegality is secondary and always caveated.
3. **Camera-level screening is the unit of prediction.** Vision output is a
   review task — "camera C shows a shed; here are the N buildings in radius and
   their permit coverage" — never an unvalidated building-level claim.
4. **No human-labelled eval set exists.** Consequence, binding on all output:
   **zero accuracy, precision, recall, or probability-styled confidence values
   anywhere** — not in the UI, JSON, CSV, logs, or docs. Vision is presented as
   an unvalidated triage aid.
5. **Spend envelope: $20 lifetime, $2 per run, enforced by hard abort in code**
   before the first real API call. Not by discipline.

## 3. Data model

Keyed on **BIN** (BBL fallback), per `(BIN, work_type)`:

- Build an interval `[issued_date, expired_date]` from **every** row — Initial
  and Renewal alike. The renewal chain *is* the legality record; the old
  `_dedupe_latest_permits` path destroyed exactly that and is deleted, not
  patched.
- Merge overlapping and adjacent intervals into **coverage spans**; the holes
  between spans are **gaps**.
- Derive: `first_permit_date`, `total_covered_days`, `days_since_last_expiry`,
  `n_renewals`, `n_gaps`, `longest_gap_days`, `covered_on(date) -> bool`.
- Interval start is `issued_date`, not `approved_date`. Null rates on the shed
  corpus are 7 rows for `issued_date` against 22 for `approved_date`, so
  `issued_date` is both the semantically correct field and the better-populated
  one. Rows with a null start are excluded from spans and counted.
- **`covered_on(observation_date)` is the only field any legality-adjacent
  logic may consult.**

### 3.1 `permit_status` and what counts as coverage

The full domain on `rbx6-tga4` is exactly two values, dataset-wide across all
985k rows, not merely the shed subset:

| Status | All work types | Shed work types | Shed rows unexpired today |
|---|---|---|---|
| `Signed-off` | 627,330 | 111,886 | 2,105 |
| `Permit Issued` | 357,539 | 64,948 | 16,498 |

Consequences:

- **There is no `In Process` or `Revoked` here.** Those are BIS / `ipu4-2q9a`
  values. This dataset contains only approved permits by construction, so the
  "exclude in-flight filings" rule has nothing to operate on. **No
  filing-in-flight signal is available from this source** — obtaining one means
  ingesting a job-filings dataset, which is out of scope for Phase 1 and noted
  here so the gap is not mistaken for an oversight.
- Both statuses count as coverage for their full `[issued_date, expired_date]`
  interval. The exclusion set stays configurable and its applied count is
  recorded in `run_meta.json`, so a future status value cannot enter the corpus
  silently.

**`Signed-off` assumption (unresolved in the data).** The Socrata metadata gives
no description for `permit_status`, so the semantics are not settled by the
docs. Sign-off and expiry are demonstrably independent: 2,105 shed permits are
signed off yet still unexpired, across 1,418 BINs. `rbx6-tga4` carries **no
sign-off date column**, so the alternative reading — that authorisation ends at
sign-off rather than at expiry — is not computable from this source.

We therefore adopt the **conservative reading: a signed-off permit provides
coverage through its full interval.** Conservative here means the reading that
emits *fewer* coverage gaps and so makes fewer accusations, consistent with §5
and §7. `Signed-off` is additionally surfaced as its own signal rather than
folded into either bucket: a shed observed standing under a signed-off permit —
work reported complete — is among the most interesting observations available,
and it belongs in the dossier as a question for a reviewer, not as a finding.

**This assumption is conservative in one direction and anti-conservative in the
other, and both belong here.** It suppresses gaps, which makes us accuse less —
but it also inflates the present-tense inventory, which makes our headline
larger:

| | Buildings with coverage in force, 2026-08-16 |
|---|---|
| Counting signed-off permits as coverage (**the figure we publish**) | **9,789** |
| Excluding sites whose latest permit is signed off and unexpired | **8,819** |
| Difference | −970, **−9.9%** |

1,576 coverage timelines rest on a permit that DOB records report as signed off.
So roughly **one in ten buildings in "sheds standing right now" are buildings
whose own records say the work is finished.** This is the single largest
interpretive assumption in the pipeline, and it is therefore repeated in
`run_meta.json["limitations"]` and in the README rather than living only here —
a reader of run output should not have to find SPEC to encounter it.

### 3.2 Facade filings (FISP)

FISP (`xubg-57si`) joins on BIN: `current_status`, `cycle`, last `filing_date`.

**Coverage caveat, carried by every facade-based claim.** Only **4,470 of 9,789**
buildings with coverage in force match any FISP filing at all. FISP applies to
buildings of six storeys and above, so an absent filing is a scope fact, never a
clean bill of health.

**Naming discipline.** A joined population is named as what it is. These are
*shed-covered buildings whose latest facade filing is X* — never "SWARMP
buildings". The distinction matters because the join is heavily non-uniform:

| Population | UNSAFE | SWARMP |
|---|---|---|
| all filings | 5,748 | 32,204 |
| latest filing per BIN | 1,769 | 6,101 |
| ...intersected with shed-covered buildings | 1,399 | 1,627 |

**That non-uniformity is a finding, not an artefact.** 79% of UNSAFE buildings
have a shed (1,399/1,769) against 27% of SWARMP buildings (1,627/6,101) — a shed
*is* the remedy for an unsafe facade. The two datasets independently describe
the same reality, which is corroboration rather than a filtering error.

**Status severity.** UNSAFE is treated as high and SWARMP as medium, because
SWARMP describes defects expected to become a threat within five years and is
explicitly *not* a current hazard, while UNSAFE describes a present one. Base
rates support the split: SWARMP is 37% of all filings and UNSAFE 6.6%, so SWARMP
is the routine outcome. The expansion "Safe With A Repair and Maintenance
Program" is **corroborated across independent secondary sources but not
primary-sourced** — see §6.

## 4. Case categories

Ten categories replace the prototype's five. Each carries an evidence class —
`records`, `pixels`, or `both` — so the UI can show what a case rests on.

| Category | Evidence | Trigger |
|---|---|---|
| `long_standing_shed` | records | coverage span >= 5 years |
| `extended_duration_shed` | records | coverage span >= 1 year, < 5 years |
| `high_renewal_count` | records | >= 4 permit sequences |
| `coverage_gap_observed` | records | one or more gaps between spans |
| `no_active_facade_work` | records | long-standing, no open FISP, last status SAFE |
| `unsafe_condition_on_file` | records | FISP status UNSAFE or SWARMP |
| `signed_off_permit_unexpired` | records | latest permit `Signed-off` yet unexpired — work reported complete (§3.1) |
| `structure_visible_after_last_permit_expiry` | both | shed observed after last expiry (Phase 3) |
| `structure_observed_coverage_unknown` | both | shed observed, no records matched (Phase 3) |
| `permit_churn_by_operator` | records | aggregate by permittee / owner |

`structure_observed_coverage_unknown` **must** carry a match-failure reason:
`no_geocode`, `outside_radius`, or `dataset_not_loaded`. Absence of a match is a
data gap — **low** priority, never a high-priority illegality signal.

## 5. Language rules

Enforced everywhere, including code comments, JSON values, and CSV cells.

- Use: **observed**, **on file**, **no matching record found**, **coverage**.
- Never: **illegal**, **violation**, **unpermitted**, **offender**.

Every camera-derived claim carries a visible **"camera bearing unknown"**
caveat. Every dossier carries a provenance block (which dataset and snapshot
date produced each field) and an uncertainty block stating what the dossier does
**not** establish.

## 6. Data provenance and known gaps

| Dataset | Role | Known limitation |
|---|---|---|
| `rbx6-tga4` DOB NOW Approved Permits | **primary** | DOB NOW era only; predates ~2020 not covered |
| `xubg-57si` DOB NOW FISP | facade status | filing-cycle cadence, not real time |
| `ipu4-2q9a` DOB Permit Issuance (BIS) | historical | shed rows frozen at issuance 2020-05-01 |
| `nyc_*.csv` bundled exports | historical | BIS exports; same 2020 ceiling |
| `2jy7-cddj` Sidewalk Sheds view | **unusable** | saved query 400s on a dropped column, and is backed by the frozen BIS data above |

Null rates in the primary source (shed work types, 176,834 rows): `bin` 0,
`issued_date` 7, `approved_date` 22, `expired_date` 638, `latitude` 1,445. Rows
lacking the fields a computation needs are counted and surfaced, never silently
dropped.

**Historical sources are retained, not deleted.** `ipu4-2q9a`, the bundled CSVs
and `2jy7-cddj` stay loadable behind an explicit historical mode, and are
**never valid for present-tense claims**. Any output derived from them is
labelled with its source and its 2020 ceiling. `2jy7-cddj` is documented here
specifically so it is not re-adopted later: it is not a live table but a saved
view over the frozen BIS data, and its stored query selects a column that no
longer exists, so every API call against it returns HTTP 400.

`rbx6-tga4` carries native `latitude`, `longitude` and `bbl`, which removes the
BIN-to-coordinate geocoding step anticipated for Phase 3. The Phase 3
instrumentation stays regardless — `permits_loaded` / `geocoded` / `indexed`
counts and the geocode-rate floor — because its purpose is catching silent
corpus loss, which is precisely the failure the old matcher exhibited when it
dropped null-coordinate permits at index time without a count.

## 6.1 Source provenance and what could not be verified

Claims here are marked by how they were established, because "computed over our
corpus" and "read in a secondary source" are not the same kind of fact.

**The 2019 filing cliff — measured, with an inferred explanation.** That legacy
shed filings stop around 2019-2020 is *measured* directly over the corpus:
`ipu4-2q9a` shed rows reach a maximum issuance date of 2020-05-01. That the
cause is the DOB NOW migration is an *inference* — strongly corroborated, since
`rbx6-tga4` carries 176,834 live shed and scaffold rows, so the filings
demonstrably moved there, but it is an inference nonetheless.

**FISP status definitions — corroborated, not primary-sourced.** `nyc.gov`
returns HTTP 403 to automated fetches from this environment (bot filtering, not
authentication), and `xubg-57si`'s Socrata column descriptions are empty. No DOB
primary source for the status semantics was obtainable. The definitions used
here agree across several independent secondary sources. Recorded because the
same obstacle will recur for anyone re-verifying DOB semantics later.

## 6.2 What an evaluation of the vision layer will not license

Written before labels exist, so the limits are pre-registered rather than
chosen after seeing results:

1. **No building-level claim.** Labels are frame-level; attribution is unsolved.
2. **No corpus-wide recall or accuracy figure.** The negative sample is
   conditioned on shed-adjacent cameras by design.
3. **No subgroup claim** — per-resolution, per-borough, per-weather,
   per-camera. No stratum is powered for one.
4. **No model comparison.** Separating 90% from 85% needs roughly 685 labels per
   arm; the diagnostic sample is diagnostic only.
5. **No claim about frames outside the frozen tier-0 manifest.**
6. **No transfer to live or current frames.** The corpus is a single rain
   capture, so weather and time-of-day generalisation is untested.
7. **Not a legality determination.**
8. **Any interval covers sampling error only.** It does not cover labeller
   error, and with a single labeller there is no inter-rater reliability at all.

A further caveat specific to the camera-attributable subset: only a small
minority of cameras have exactly one in-force shed within radius, and those
cameras are a **biased sample** — a building that is the only shed within 150m
differs systematically in street density and block type from one among eight.
An over-count rate measured there **cannot** be extrapolated citywide, and
**radius is a proxy for visibility**: no line-of-sight, occlusion, or building
height is modelled. A citywide revision rate is not measurable from this data
and no percentage implying one may be published.

## 7. Non-goals

- **No legal determination.** Output is a candidate list for human review. A
  case is a question, not a finding.
- **No accuracy claims.** See decision 4. Ranking uses per-camera agreement
  rate across frames, never model self-reported confidence.
- **No building-level attribution from a camera without pose.** Cameras have no
  known bearing; a shed in frame cannot be assigned to one building.
- **No geocoding in Phase 1.** BIN-keyed records are sufficient for the entire
  duration analysis. Geocoding enters only at the Phase 3 camera join.

## 8. Delivery phases

- **Phase 1 — permit timeline core.** Citywide duration report over all sheds.
  No camera, no API key, $0. Ships before any vision work.
- **Phase 2 — spend guardrail and detector swap.** Ledger and hard abort first,
  then a pluggable detector on the Message Batches API.
- **Phase 3 — camera corroboration.** k-of-n temporal confirmation, honest
  match-failure reporting, geocode-rate floor below which no "no matching
  record found" case is emitted.
- **Phase 4 — review UI site dossier.** Timeline strip, FISP panel, parties,
  visual evidence, provenance, uncertainty, and a visible spend ledger.
