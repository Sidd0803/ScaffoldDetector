"""Phase 4: the site dossier review UI.

Serves one run directory. Sites come from ``sites.json``; permit rows are
lazy-loaded per site from ``permits_by_site.json``, because embedding them made
the site payload 56MB and a browser will not thank you for it.

Three things here are load-bearing rather than decorative:

* **Provenance** — every field shows which dataset and snapshot date produced
  it. A number whose source the reader has to go and look up is not reviewable.
* **Uncertainty** — the dossier states plainly what it does *not* establish, and
  the points are assembled per site rather than being boilerplate.
* **Spend** — the ledger gets real estate, not a debug panel. A tool that shows
  its own spend against a hard cap is making a point about itself.

Language rules (SPEC.md section 5) bind here as everywhere: observed, on file,
no matching record found.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

RUN_DIR = Path(os.getenv("RUN_DIR", Path.cwd() / "runs")).resolve()
REVIEWS_NAME = "reviews.jsonl"
PAGE_SIZE = 50

DECISIONS = {"confirmed", "rejected", "needs_field_check", "bad_data"}

# Only 4,470 of 9,789 buildings with coverage in force match any FISP filing.
# Any facade-based statement carries this, so it lives in one place.
FISP_COVERAGE_CAVEAT = (
    "FISP applies to buildings of six storeys and above, so an absent filing is "
    "a scope fact and not a clean bill of health. Only 4,470 of 9,789 buildings "
    "with coverage in force match any FISP filing at all."
)

app = FastAPI(title="NYC Sidewalk Shed Audit — site dossiers")


class Review(BaseModel):
    site_id: str
    decision: str
    notes: str = ""


def _run_dir() -> Path:
    if (RUN_DIR / "sites.json").exists():
        return RUN_DIR
    candidates = sorted(Path.cwd().glob("runs/*/sites.json"), reverse=True)
    if candidates:
        return candidates[0].parent
    raise HTTPException(
        status_code=404,
        detail="No sites.json found. Run: python -m scaffold_audit.duration_report",
    )


@lru_cache(maxsize=8)
def _load(name: str, run_dir_str: str) -> Any:
    path = Path(run_dir_str) / name
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _sites() -> list[dict[str, Any]]:
    return _load("sites.json", str(_run_dir())) or []


def _meta() -> dict[str, Any]:
    return _load("run_meta.json", str(_run_dir())) or {}


def _ledger() -> dict[str, Any] | None:
    return _load("spend_ledger.json", str(_run_dir()))


def summary_row(site: dict[str, Any]) -> dict[str, Any]:
    """The list payload: enough to triage, small enough to send 50 at a time."""
    timeline = site["timeline"]
    return {
        "site_id": site["site_id"],
        "priority": site["priority"],
        "score": (site.get("priority_assessment") or {}).get("score"),
        "address": timeline.get("address", ""),
        "borough": timeline.get("borough", ""),
        "work_type": timeline.get("work_type", ""),
        "elapsed_coverage_days": timeline.get("elapsed_coverage_days"),
        "categories": site["categories"],
        "fisp_status": (site.get("fisp") or {}).get("current_status"),
    }


@app.get("/api/summary")
def summary() -> dict[str, Any]:
    meta = _meta()
    return {
        "run_id": meta.get("run_id"),
        "as_of": meta.get("as_of"),
        "sources": meta.get("sources", {}),
        "summary": meta.get("summary", {}),
        "coverage_convention": meta.get("coverage_convention"),
        "duration_metric_definitions": (meta.get("summary") or {}).get(
            "duration_metric_definitions", {}
        ),
        "limitations": meta.get("limitations", []),
        "spend": _ledger(),
        "site_count": len(_sites()),
    }


@app.get("/api/sites")
def sites(
    priority: str = "all", category: str = "all", q: str = "", page: int = 0
) -> dict[str, Any]:
    rows = _sites()
    if priority != "all":
        rows = [s for s in rows if s["priority"] == priority]
    if category != "all":
        rows = [s for s in rows if category in s["categories"]]
    if q:
        needle = q.lower()
        rows = [
            s
            for s in rows
            if needle in s["timeline"].get("address", "").lower()
            or needle in s["site_id"].lower()
        ]
    start = max(0, page) * PAGE_SIZE
    window = rows[start : start + PAGE_SIZE]
    return {
        "total": len(rows),
        "page": page,
        "page_size": PAGE_SIZE,
        "has_more": start + PAGE_SIZE < len(rows),
        "sites": [summary_row(s) for s in window],
    }


@app.get("/api/site/{site_id:path}")
def site(site_id: str) -> dict[str, Any]:
    match = next((s for s in _sites() if s["site_id"] == site_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail=f"no site {site_id}")
    permits = (_load("permits_by_site.json", str(_run_dir())) or {}).get(site_id, [])
    meta = _meta()
    sources = meta.get("sources", {})
    return {
        **match,
        "permits": permits,
        "provenance": {
            "coverage, renewals, parties": sources.get("permits", {}),
            "facade filing status": sources.get("fisp", {}),
            "observation date": meta.get("as_of"),
            "coverage convention": meta.get("coverage_convention"),
        },
        "uncertainty": uncertainty_points(match),
    }


def uncertainty_points(site: dict[str, Any]) -> list[str]:
    """What this dossier does NOT establish, assembled per site.

    Boilerplate stops being read. These are conditioned on the site's own
    facts so that each one is true of the dossier it appears on.
    """
    timeline = site["timeline"]
    points = [
        "A candidate case for human review. Not a legal determination, and not a "
        "statement that anything is wrong.",
        "Coverage is derived from permit records: it describes what is on file, "
        "not what stands on the sidewalk. No image has been consulted.",
    ]
    if site.get("fisp") is None:
        points.append(f"No facade compliance filing was matched here. {FISP_COVERAGE_CAVEAT}")
    if timeline.get("has_unbounded_records"):
        points.append(
            "Some permit rows for this building could not be turned into a coverage "
            "span, so any gap shown may be an artefact of the missing row rather "
            "than a real lapse. Gap findings are suppressed here for that reason."
        )
    future = timeline.get("future_dated_coverage_days") or 0
    if future:
        points.append(
            f"{future} days of the current permit window have not yet elapsed. The "
            f"duration shown counts elapsed days only; the window runs to "
            f"{timeline.get('last_expiry_date')}."
        )
    if "signed_off_permit_unexpired" in site["categories"]:
        points.append(
            "The most recent permit here is signed off — work reported complete — "
            "while its window is still open. No sign-off date is published, so "
            "coverage is counted through the full window. This is the largest "
            "interpretive assumption in the pipeline."
        )
    points.append(
        "No accuracy, precision or confidence figure is reported anywhere in this "
        "tool. No labelled evaluation set exists for it."
    )
    return points


@app.post("/api/review")
def review(entry: Review) -> dict[str, Any]:
    if entry.decision not in DECISIONS:
        raise HTTPException(
            status_code=400,
            detail=f"decision must be one of {sorted(DECISIONS)}, got {entry.decision!r}",
        )
    path = _run_dir() / REVIEWS_NAME
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry.model_dump()) + "\n")
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return INDEX_HTML


INDEX_HTML = """<!doctype html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Sidewalk shed dossiers</title>
<style>
  :root { color-scheme: dark;
    --bg:#0e1014; --panel:#151922; --line:#242a36; --ink:#e9ecf1; --dim:#8d97a8;
    --high:#f2665e; --med:#f0b849; --low:#5aa9e6; --accent:#4f9cf9; }
  * { box-sizing:border-box; }
  body { margin:0; height:100vh; display:flex; flex-direction:column; overflow:hidden;
         font:14.5px/1.55 ui-sans-serif,system-ui,-apple-system,sans-serif;
         background:var(--bg); color:var(--ink); }
  header { padding:.7rem 1.1rem; border-bottom:1px solid var(--line);
           display:flex; gap:1.1rem; align-items:baseline; flex-wrap:wrap; }
  h1 { font-size:1rem; margin:0; font-weight:650; }
  .meta { color:var(--dim); font-size:12.5px; }
  main { flex:1; display:grid; grid-template-columns:minmax(290px,25%) 1fr; min-height:0; }
  aside { border-right:1px solid var(--line); display:flex; flex-direction:column; min-height:0; }
  .filters { padding:.55rem .7rem; border-bottom:1px solid var(--line);
             display:flex; gap:.4rem; flex-wrap:wrap; }
  select,input { font:inherit; background:var(--panel); color:var(--ink);
                 border:1px solid var(--line); border-radius:5px; padding:.3rem .45rem; }
  input { flex:1; min-width:7rem; }
  #list { overflow-y:auto; flex:1; }
  .row { padding:.5rem .75rem; border-bottom:1px solid var(--line); cursor:pointer; }
  .row:hover { background:var(--panel); }
  .row.sel { background:#1b2330; box-shadow:inset 3px 0 0 var(--accent); }
  .row .addr { font-weight:600; }
  .row .sub { color:var(--dim); font-size:12.5px; display:flex; gap:.5rem; flex-wrap:wrap; }
  .pri { display:inline-block; width:.55rem; height:.55rem; border-radius:50%; margin-right:.4rem; }
  .pri.high{background:var(--high)} .pri.medium{background:var(--med)} .pri.low{background:var(--low)}
  section { overflow-y:auto; padding:1.05rem 1.35rem; }
  .card { background:var(--panel); border:1px solid var(--line); border-radius:8px;
          padding:.85rem 1rem; margin-bottom:.85rem; }
  .card h3 { margin:0 0 .55rem; font-size:11.5px; letter-spacing:.06em;
             text-transform:uppercase; color:var(--dim); font-weight:650; }
  h2 { margin:.1rem 0 .15rem; font-size:1.26rem; }
  .ids { color:var(--dim); font-size:12.5px; margin-bottom:.85rem; }
  .metrics { display:grid; grid-template-columns:repeat(auto-fit,minmax(165px,1fr)); gap:.7rem; }
  .metric .n { font-size:1.45rem; font-weight:650; font-variant-numeric:tabular-nums; }
  .metric .l { color:var(--dim); font-size:12px; }
  .metric .d { color:#6b7787; font-size:11px; margin-top:.2rem; line-height:1.4; }
  .strip { position:relative; height:32px; background:#10141b; border-radius:5px;
           border:1px solid var(--line); overflow:hidden; margin:.55rem 0 .3rem; }
  .seg { position:absolute; top:0; bottom:0; }
  .seg.cov { background:#3f7fd0; }
  .seg.gap { background:repeating-linear-gradient(45deg,#3a2226,#3a2226 4px,#241417 4px,#241417 8px); }
  .seg.future { background:repeating-linear-gradient(45deg,#2b3b4b,#2b3b4b 4px,#1b2733 4px,#1b2733 8px); }
  .today { position:absolute; top:0; bottom:0; width:2px; background:var(--high); }
  .axis { display:flex; justify-content:space-between; color:var(--dim); font-size:11.5px; gap:1rem; }
  .legend { display:flex; gap:.9rem; flex-wrap:wrap; color:var(--dim); font-size:11.5px; margin-top:.45rem; }
  .legend i { display:inline-block; width:.7rem; height:.7rem; border-radius:2px;
              margin-right:.3rem; vertical-align:-1px; }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th,td { text-align:left; padding:.3rem .5rem; border-bottom:1px solid var(--line);
          vertical-align:top; }
  th { color:var(--dim); font-weight:600; font-size:11.5px; text-transform:uppercase;
       letter-spacing:.04em; white-space:nowrap; }
  .finding { border-left:3px solid var(--line); padding:.05rem 0 .05rem .7rem; margin-bottom:.65rem; }
  .finding.high{border-color:var(--high)} .finding.medium{border-color:var(--med)}
  .finding.low{border-color:var(--low)}
  .finding .cat { font-weight:620; }
  .finding .ev { color:var(--dim); font-size:11px; text-transform:uppercase; letter-spacing:.04em; }
  ul.plain { margin:.2rem 0 0; padding-left:1.05rem; color:var(--dim); }
  ul.plain li { margin-bottom:.42rem; }
  .caution { border-color:#4a3a1c; background:#1c1710; }
  .caution h3 { color:#f0b849; }
  .spend { border-color:#1e3a30; background:#101b17; }
  .spend h3 { color:#5fd0a0; }
  .bar { height:8px; border-radius:4px; background:#22303a; overflow:hidden; margin:.4rem 0 .3rem; }
  .bar > i { display:block; height:100%; background:#5fd0a0; }
  .actions { display:flex; gap:.5rem; flex-wrap:wrap; }
  button { font:inherit; padding:.45rem .85rem; border-radius:6px; border:1px solid var(--line);
           background:#1a1f28; color:var(--ink); cursor:pointer; }
  button:hover { background:#232a35; }
  button.primary { border-color:#2f5f8f; background:#1d3350; }
  button:disabled { opacity:.45; cursor:default; }
  .empty { color:var(--dim); padding:2.5rem 1rem; text-align:center; }
  code { background:#1c222c; padding:.05rem .3rem; border-radius:3px; font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>Sidewalk shed dossiers</h1>
  <span class="meta" id="runMeta"></span>
</header>
<main>
  <aside>
    <div class="filters">
      <select id="priority" onchange="reload()"></select>
      <select id="category" onchange="reload()"></select>
      <input id="q" placeholder="address or BIN" oninput="debounced()" />
    </div>
    <div id="list"><div class="empty">Loading…</div></div>
  </aside>
  <section id="detail"><div class="empty">Select a site to open its dossier.</div></section>
</main>
<script>
let state = { meta:{}, selected:null };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, c =>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const human = (s) => String(s ?? '').replace(/_/g,' ').replace(/^\\w/, c => c.toUpperCase());
const days = (n) => n == null ? '—' : Number(n).toLocaleString() + ' d';
const yrs  = (n) => n == null ? '' : (n/365).toFixed(1) + ' yr';

async function boot() {
  state.meta = await (await fetch('/api/summary')).json();
  const s = state.meta.summary || {};
  $('runMeta').textContent =
    `run ${state.meta.run_id} · as of ${state.meta.as_of} · ` +
    `${(s.currently_covered_buildings||0).toLocaleString()} buildings with coverage in force · ` +
    `${(state.meta.site_count||0).toLocaleString()} dossiers`;
  $('priority').innerHTML = ['all','high','medium','low'].map(p =>
    `<option value="${p}">${p==='all'?'All priorities':human(p)}</option>`).join('');
  $('category').innerHTML = ['all', ...Object.keys(s.category_counts||{}).sort()].map(c =>
    `<option value="${c}">${c==='all'?'All categories':human(c)}</option>`).join('');
  reload();
}

let timer;
function debounced(){ clearTimeout(timer); timer = setTimeout(reload, 220); }

async function reload() {
  const p = new URLSearchParams({ priority:$('priority').value,
    category:$('category').value, q:$('q').value, page:0 });
  renderList(await (await fetch('/api/sites?'+p)).json());
}

function renderList(d) {
  if (!d.sites.length) { $('list').innerHTML = '<div class="empty">No sites match.</div>'; return; }
  $('list').innerHTML = d.sites.map(s => `
    <div class="row" data-id="${esc(s.site_id)}">
      <div class="addr"><span class="pri ${s.priority}"></span>${esc(s.address||s.site_id)}</div>
      <div class="sub"><span>${esc(s.work_type)}</span>
        <span>${days(s.elapsed_coverage_days)} standing</span>
        ${s.fisp_status ? `<span>facade ${esc(s.fisp_status)}</span>` : ''}</div>
    </div>`).join('') +
    `<div class="empty">${d.has_more
      ? `Showing ${d.sites.length} of ${d.total.toLocaleString()}. Narrow the filters for more.`
      : `${d.total.toLocaleString()} site(s).`}</div>`;
  $('list').querySelectorAll('.row').forEach(r =>
    r.addEventListener('click', () => openSite(r.dataset.id)));
}

async function openSite(id) {
  const r = await fetch('/api/site/' + encodeURIComponent(id));
  if (!r.ok) return;
  state.selected = await r.json();
  $('list').querySelectorAll('.row').forEach(x => x.classList.toggle('sel', x.dataset.id === id));
  renderDetail(state.selected);
}

function strip(t) {
  const spans = t.spans || [];
  if (!spans.length) return '<p class="meta">No coverage spans on file.</p>';
  const start = Date.parse(spans[0].start);
  const today = Date.parse(state.meta.as_of);
  const end = Math.max(Date.parse(spans[spans.length-1].end), today);
  const span = Math.max(1, end - start);
  const pc = (ms) => (ms / span * 100);
  let bars = '';
  spans.forEach(s => {
    const a = Date.parse(s.start), b = Date.parse(s.end), e = Math.min(b, today);
    if (e > a) bars += `<div class="seg cov" title="coverage ${s.start} → ${s.end}"
      style="left:${pc(a-start)}%;width:${pc(e-a)}%"></div>`;
    if (b > today) bars += `<div class="seg future" title="permit window not yet elapsed, to ${s.end}"
      style="left:${pc(Math.max(a,today)-start)}%;width:${pc(b-Math.max(a,today))}%"></div>`;
  });
  (t.gaps||[]).forEach(g => {
    const a = Date.parse(g.start), b = Date.parse(g.end);
    bars += `<div class="seg gap" title="gap ${g.start} → ${g.end} (${g.days} d)"
      style="left:${pc(a-start)}%;width:${pc(Math.max(b-a, span*0.004))}%"></div>`;
  });
  bars += `<div class="today" title="today ${state.meta.as_of}" style="left:${pc(today-start)}%"></div>`;
  return `<div class="strip">${bars}</div>
    <div class="axis"><span>${esc(spans[0].start)}</span>
      <span>${new Date(end).toISOString().slice(0,10)}</span></div>
    <div class="legend">
      <span><i style="background:#3f7fd0"></i>elapsed coverage</span>
      <span><i style="background:#2b3b4b"></i>window not yet elapsed</span>
      <span><i style="background:#3a2226"></i>gap</span>
      <span><i style="background:#f2665e;width:2px"></i>today</span></div>`;
}

function renderDetail(s) {
  const t = s.timeline, a = s.attributes || {}, f = s.fisp;
  const defs = state.meta.duration_metric_definitions || {};
  const led = state.meta.spend || {};
  const cap = led.caps_usd ? Math.min(100, (led.run_committed_usd/led.caps_usd.per_run)*100) : 0;

  $('detail').innerHTML = `
    <h2>${esc(t.address || s.site_id)}</h2>
    <div class="ids">BIN ${esc(t.bin)||'—'} · BBL ${esc(t.bbl)||'—'} · ${esc(t.borough)} ·
      ${esc(t.work_type)} · <span class="pri ${s.priority}"></span>${human(s.priority)}
      priority (score ${(s.priority_assessment||{}).score ?? '—'})</div>

    <div class="card"><h3>Duration — each number carries its definition</h3>
      <div class="metrics">
        <div class="metric"><div class="n">${days(t.elapsed_coverage_days)}</div>
          <div class="l">${yrs(t.elapsed_coverage_days)} · elapsed coverage</div>
          <div class="d">${esc(defs.elapsed_coverage_days||'')}</div></div>
        <div class="metric"><div class="n">${days(t.age_since_first_permit_days)}</div>
          <div class="l">${yrs(t.age_since_first_permit_days)} · since first permit</div>
          <div class="d">${esc(defs.age_since_first_permit_days||'')}</div></div>
        <div class="metric"><div class="n">${days(t.coverage_shortfall_days)}</div>
          <div class="l">shortfall between the two</div>
          <div class="d">Time since the first permit that is not part of the longest
            unbroken run. A large shortfall means repeated sheds, not one long one —
            which is a finding, not a discrepancy.</div></div>
      </div>
      ${strip(t)}
      <div class="axis" style="margin-top:.45rem">
        <span>first permit ${esc(t.first_permit_date)||'—'}</span>
        <span>${t.n_permits} permits · ${t.n_renewals} renewals · ${t.n_gaps} gap(s)</span>
        <span>window ends ${esc(t.last_expiry_date)||'—'}</span></div>
    </div>

    <div class="card"><h3>Why this site is here</h3>
      ${(s.findings||[]).map(x => `<div class="finding ${x.priority}">
        <div><span class="cat">${human(x.category)}</span>
             <span class="ev">· evidence: ${esc(x.evidence_class)}</span></div>
        <div class="meta">${esc(x.explanation)}</div></div>`).join('')}
      <div class="meta">Priority drivers: ${((s.priority_assessment||{}).drivers||[])
        .map(esc).join(' · ') || '—'}</div>
    </div>

    <div class="card"><h3>Facade compliance filing</h3>
      ${f ? `<table>
        <tr><th>Latest status</th><td>${esc(f.current_status)}</td></tr>
        <tr><th>Cycle</th><td>${esc(f.cycle)||'—'}</td></tr>
        <tr><th>Filed</th><td>${esc(f.filing_date)||'—'}</td></tr>
        <tr><th>Owner on filing</th><td>${esc(f.owner_business_name)||'—'}</td></tr></table>
        <p class="meta">This is a shed-covered building whose latest facade filing reports
        ${esc(f.current_status)} — not a claim about ${esc(f.current_status)} buildings
        generally.</p>`
       : `<p class="meta">No facade filing matched for this building.</p>`}
    </div>

    <div class="card"><h3>Parties on file</h3><table>
      <tr><th>Permittee</th><td>${esc(a.permittee_business_name)||'—'}</td></tr>
      <tr><th>Their long-standing sites</th><td>${a.permittee_long_standing_buildings ?? 0}${
        a.permittee_holds_portfolio
          ? ' — holds long-standing coverage across multiple buildings in this snapshot'
          : ''}</td></tr></table>
    </div>

    <div class="card"><h3>Permits on file (${(s.permits||[]).length})</h3><table>
      <tr><th>Permit</th><th>Filing reason</th><th>Status</th><th>Issued</th><th>Expires</th></tr>
      ${(s.permits||[]).slice(0,40).map(p => `<tr><td><code>${esc(p.permit_id)}</code></td>
        <td>${esc(p.filing_reason)}</td><td>${esc(p.permit_status)}</td>
        <td>${esc(p.issued_date)||'—'}</td><td>${esc(p.expired_date)||'—'}</td></tr>`).join('')}
      </table>${(s.permits||[]).length>40
        ? `<p class="meta">Showing 40 of ${s.permits.length}.</p>` : ''}
    </div>

    <div class="card"><h3>Visual evidence</h3>
      <p class="meta">No camera observation is attached — this dossier rests entirely on
      records. Vision screening is Phase 3. When frames are attached they will carry a
      <strong>camera bearing unknown</strong> caveat: a structure in frame cannot be
      attributed to a specific building without pose.</p>
    </div>

    <div class="card"><h3>Provenance — which dataset produced each field</h3><table>
      ${Object.entries(s.provenance||{}).map(([k,v]) => `<tr><th>${esc(k)}</th><td>${
        v && typeof v === 'object'
          ? `${esc(v.dataset_id)} · snapshot ${esc(v.snapshot_date)} · ${(v.row_count||0).toLocaleString()} rows`
          : esc(v)}</td></tr>`).join('')}</table>
    </div>

    <div class="card caution"><h3>What this dossier does not establish</h3>
      <ul class="plain">${(s.uncertainty||[]).map(u => `<li>${esc(u)}</li>`).join('')}</ul>
    </div>

    <div class="card spend"><h3>Run spend against the cap</h3>
      <div class="metrics">
        <div class="metric"><div class="n">$${(led.run_actual_usd??0).toFixed(4)}</div>
          <div class="l">settled this run</div></div>
        <div class="metric"><div class="n">$${(led.run_committed_usd??0).toFixed(4)}</div>
          <div class="l">committed — settled plus outstanding</div></div>
        <div class="metric"><div class="n">$${(led.lifetime_committed_usd??0).toFixed(4)}</div>
          <div class="l">lifetime${led.caps_usd?` of $${led.caps_usd.lifetime.toFixed(2)}`:''}</div></div>
      </div>
      <div class="bar"><i style="width:${cap.toFixed(1)}%"></i></div>
      <p class="meta">${led.caps_usd
        ? `$${(led.run_committed_usd??0).toFixed(4)} of the $${led.caps_usd.per_run.toFixed(2)}
           per-run cap. Rates pinned ${esc(led.rates_as_of)}. The cap is enforced in code:
           a tier whose estimate would breach it aborts before any request is sent.`
        : 'No spend ledger for this run.'}</p>
    </div>

    <div class="card"><h3>Reviewer decision</h3><div class="actions">
      <button class="primary" onclick="review('confirmed')">Worth a look</button>
      <button onclick="review('rejected')">Not interesting</button>
      <button onclick="review('needs_field_check')">Needs field check</button>
      <button onclick="review('bad_data')">Records look wrong</button>
    </div></div>`;
}

async function review(decision) {
  if (!state.selected) return;
  await fetch('/api/review', { method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({ site_id: state.selected.site_id, decision, notes:'' }) });
  document.querySelectorAll('.actions button').forEach(b => b.disabled = true);
}

boot();
</script>
</body>
</html>
"""
