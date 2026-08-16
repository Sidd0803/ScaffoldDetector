from __future__ import annotations

import json
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.responses import Response
from pydantic import BaseModel

from .cloud_storage import download_to_path, is_gs_uri, read_text


RUN_DIR = Path(os.getenv("RUN_DIR", Path.cwd() / "runs")).resolve()
RUN_GCS_URI = os.getenv("RUN_GCS_URI", "").rstrip("/")
REVIEWS_PATH = Path(os.getenv("REVIEWS_PATH", RUN_DIR / "reviews.jsonl")).resolve()

app = FastAPI(title="NYC Scaffold Audit Review")


class Review(BaseModel):
    case_id: str
    decision: str
    notes: str = ""


def _cases_path() -> Path:
    if RUN_GCS_URI:
        destination = Path("/tmp/scaffold-review/cases.json")
        download_to_path(f"{RUN_GCS_URI}/cases.json", destination)
        return destination
    if (RUN_DIR / "cases.json").exists():
        return RUN_DIR / "cases.json"
    runs = sorted((Path.cwd() / "runs").glob("*/cases.json"), reverse=True)
    if runs:
        return runs[0]
    raise HTTPException(status_code=404, detail="No cases.json found. Run the audit first.")


def _run_artifact_path(filename: str) -> Path:
    if RUN_GCS_URI:
        destination = Path("/tmp/scaffold-review") / filename
        download_to_path(f"{RUN_GCS_URI}/{filename}", destination)
        return destination
    if (RUN_DIR / filename).exists():
        return RUN_DIR / filename
    runs = sorted((Path.cwd() / "runs").glob(f"*/{filename}"), reverse=True)
    if runs:
        return runs[0]
    raise HTTPException(status_code=404, detail=f"No {filename} found. Run the audit first.")


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return """<!doctype html>
<html>
<head>
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>NYC Scaffold Review</title>
  <style>
    :root { color-scheme: light; --ink:#15201d; --muted:#66716d; --line:#d9dfdc; --bg:#f7f8f7; --panel:#ffffff; --accent:#0b6b57; --warn:#a14423; }
    * { box-sizing: border-box; }
    body { margin:0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color:var(--ink); background:var(--bg); }
    header { min-height:58px; display:flex; align-items:center; justify-content:space-between; gap:16px; padding:10px 18px; border-bottom:1px solid var(--line); background:var(--panel); position:sticky; top:0; z-index:2; }
    h1 { font-size:18px; margin:0; font-weight:700; letter-spacing:0; }
    .runMeta { color:var(--muted); font-size:12px; text-align:right; line-height:1.4; }
    main { display:grid; grid-template-columns: 400px 1fr; min-height:calc(100vh - 58px); }
    aside { border-right:1px solid var(--line); background:var(--panel); overflow:auto; max-height:calc(100vh - 58px); }
    .summary { display:grid; grid-template-columns:1fr 1fr; gap:8px; padding:12px; border-bottom:1px solid var(--line); }
    .stat { border:1px solid var(--line); border-radius:8px; padding:10px; background:#fbfcfb; min-height:68px; }
    .stat strong { display:block; font-size:18px; margin-bottom:4px; }
    .stat span { display:block; color:var(--muted); font-size:12px; line-height:1.25; }
    .filters { display:grid; grid-template-columns:1fr 1fr 1fr; gap:8px; padding:12px; border-bottom:1px solid var(--line); }
    select, input, textarea { width:100%; border:1px solid var(--line); border-radius:6px; padding:9px 10px; font:inherit; background:white; }
    .case { width:100%; text-align:left; border:0; border-bottom:1px solid var(--line); background:white; padding:12px; cursor:pointer; }
    .case:hover, .case.active { background:#eef5f2; }
    .case strong { display:block; font-size:13px; margin-bottom:4px; }
    .case span { display:block; color:var(--muted); font-size:12px; line-height:1.35; }
    .priority { color:var(--warn); font-weight:700; }
    section { padding:18px; overflow:auto; }
    .workspace { display:grid; grid-template-columns:minmax(360px, 1.25fr) minmax(300px, .75fr); gap:18px; align-items:start; }
    .imageWrap { position:relative; background:#111; border:1px solid var(--line); border-radius:8px; overflow:hidden; min-height:320px; }
    img { display:block; width:100%; height:auto; }
    .box { position:absolute; border:3px solid #f7c948; background:rgba(247,201,72,.12); pointer-events:none; }
    .panel { background:var(--panel); border:1px solid var(--line); border-radius:8px; padding:14px; }
    .panel h2 { margin:0 0 12px; font-size:16px; }
    dl { display:grid; grid-template-columns:130px 1fr; gap:8px 10px; margin:0; font-size:13px; }
    dt { color:var(--muted); }
    dd { margin:0; min-width:0; overflow-wrap:anywhere; }
    .actions { display:grid; grid-template-columns:1fr 1fr; gap:8px; margin-top:12px; }
    button.action { border:1px solid var(--line); border-radius:6px; padding:10px; font-weight:700; background:white; cursor:pointer; }
    button.action.primary { color:white; background:var(--accent); border-color:var(--accent); }
    textarea { min-height:78px; margin-top:10px; resize:vertical; }
    @media (max-width: 900px) { main, .workspace { grid-template-columns:1fr; } aside { max-height:340px; } }
  </style>
</head>
<body>
  <header><h1>NYC Scaffold Audit Review</h1><div class="runMeta" id="runMeta"></div></header>
  <main>
    <aside><div class="summary" id="summary"></div><div class="filters"><select id="legal"></select><select id="category"></select><select id="priority"></select></div><div id="list"></div></aside>
    <section><div id="detail"></div></section>
  </main>
  <script>
    let cases = [], selected = null, runMeta = {};
    const byId = (id) => document.getElementById(id);
    const legalOrder = ['records_and_pixels', 'records', 'pixels'];
    const priorityOrder = ['high', 'medium', 'low', 'none'];
    // SPEC.md section 5: observed / on file / no matching record found.
    // Never illegal, violation, unpermitted. Ten SPEC categories. spec-rule-text
    const labels = {
      long_standing_shed: 'Long-standing shed (5+ years coverage)',
      extended_duration_shed: 'Extended duration shed (1-5 years)',
      high_renewal_count: 'High renewal count',
      coverage_gap_observed: 'Coverage gap observed',
      no_active_facade_work: 'No active facade work on file',
      unsafe_condition_on_file: 'Unsafe facade condition on file',
      facade_condition_on_file: 'Facade repair program on file',
      long_standing_with_facade_condition: 'Long-standing shed with facade condition on file',
      signed_off_permit_unexpired: 'Signed off, permit window still open',
      permit_churn_by_operator: 'Permittee holds long-standing coverage elsewhere',
      structure_visible_after_last_permit_expiry: 'Structure observed after last coverage ended',
      structure_observed_coverage_unknown: 'Structure observed, no matching record found',
      facade_status_not_on_file: 'No facade filing matched (data gap)',
      records: 'Records',
      pixels: 'Camera',
      records_and_pixels: 'Records and camera'
    };
    function label(value) {
      return labels[value] || String(value || '').replaceAll('_', ' ');
    }
    async function load() {
      cases = await (await fetch('/api/cases')).json();
      try { runMeta = await (await fetch('/api/run-meta')).json(); } catch { runMeta = {}; }
      cases = cases.map(c => ({...c, legal_status: c.legal_status || inferEvidenceClass(c.category)}));
      renderRunMeta();
      renderSummary();
      fillFilters();
      renderList();
    }
    // Evidence class replaces the retired legal-status axis: what a case rests
    // on (records, pixels, or both), never a verdict about the structure.
    const EVIDENCE_BY_CATEGORY = {
      structure_visible_after_last_permit_expiry: 'records_and_pixels',
      structure_observed_coverage_unknown: 'records_and_pixels'
    };
    function inferEvidenceClass(category) {
      return EVIDENCE_BY_CATEGORY[category] || 'records';
    }
    function fillFilters() {
      const legal = ['all', ...[...new Set(cases.map(c => c.legal_status))].sort((a, b) => legalOrder.indexOf(a) - legalOrder.indexOf(b))];
      const cats = ['all', ...[...new Set(cases.map(c => c.category))].sort()];
      const pris = ['all', ...[...new Set(cases.map(c => c.priority))].sort((a, b) => priorityOrder.indexOf(a) - priorityOrder.indexOf(b))];
      byId('legal').innerHTML = legal.map(s => `<option value="${s}">${s === 'all' ? 'All statuses' : label(s)}</option>`).join('');
      byId('category').innerHTML = cats.map(c => `<option value="${c}">${c === 'all' ? 'All categories' : label(c)}</option>`).join('');
      byId('priority').innerHTML = pris.map(p => `<option value="${p}">${p === 'all' ? 'All priorities' : label(p)}</option>`).join('');
      byId('legal').onchange = renderList;
      byId('category').onchange = renderList;
      byId('priority').onchange = renderList;
    }
    function filtered() {
      return cases.filter(c => (byId('legal').value === 'all' || c.legal_status === byId('legal').value) && (byId('category').value === 'all' || c.category === byId('category').value) && (byId('priority').value === 'all' || c.priority === byId('priority').value));
    }
    function countsBy(field) {
      return cases.reduce((acc, c) => {
        const key = c[field] || 'unknown';
        acc[key] = (acc[key] || 0) + 1;
        return acc;
      }, {});
    }
    function renderRunMeta() {
      const cameraCount = runMeta.camera_count ?? '...';
      const caseCount = runMeta.case_count ?? cases.length;
      const generated = runMeta.generated_at ? new Date(runMeta.generated_at).toLocaleString() : '';
      byId('runMeta').innerHTML = `${cameraCount} cameras processed<br>${caseCount} review records${generated ? `<br>${generated}` : ''}`;
    }
    function renderSummary() {
      const counts = {...countsBy('legal_status'), ...(runMeta.legal_status_counts || {})};
      const cards = legalOrder
        .filter(status => counts[status])
        .map(status => `<div class="stat"><strong>${counts[status]}</strong><span>${label(status)}</span></div>`);
      byId('summary').innerHTML = cards.join('') || '<div class="stat"><strong>0</strong><span>No review cases</span></div>';
    }
    function renderList() {
      const rows = filtered();
      byId('runMeta').innerHTML = byId('runMeta').innerHTML.split('<br>')[0] + `<br>${rows.length} visible after filters`;
      byId('list').innerHTML = rows.map(c => `<button class="case ${selected && selected.case_id === c.case_id ? 'active' : ''}" onclick="selectCase('${c.case_id}')"><strong>${label(c.legal_status)} <span class="priority">${c.priority}</span></strong><span>${label(c.category)}</span><span>${c.camera.name}</span><span>${c.nearest_permit ? c.nearest_permit.address : 'No permit match'}</span><span>${c.review_status}</span></button>`).join('');
      if (!selected && rows[0]) selectCase(rows[0].case_id);
    }
    function imageUrl(c) { return '/image?path=' + encodeURIComponent(c.snapshot_path); }
    window.selectCase = function(id) {
      selected = cases.find(c => c.case_id === id);
      const d = selected.detection, p = selected.nearest_permit;
      const box = d ? d.box_2d : null;
      const boxHtml = box ? `<div class="box" style="top:${box[0]/10}%;left:${box[1]/10}%;height:${(box[2]-box[0])/10}%;width:${(box[3]-box[1])/10}%"></div>` : '';
      byId('detail').innerHTML = `<div class="workspace"><div class="imageWrap"><img src="${imageUrl(selected)}" />${boxHtml}</div><div class="panel"><h2>${label(selected.legal_status)}</h2><dl><dt>Category</dt><dd>${label(selected.category)}</dd><dt>Priority</dt><dd>${selected.priority}</dd><dt>Camera</dt><dd>${selected.camera.name}</dd><dt>Borough</dt><dd>${selected.camera.area}</dd><dt>Reason</dt><dd>${selected.rationale}</dd><dt>Detection</dt><dd>${d ? `${d.label}: ${d.evidence}` : 'None'}</dd><dt>Permit</dt><dd>${p ? `${p.permit_id} (${p.status_bucket}), expires ${p.expiration_date}, ${p.distance_m}m away` : 'No nearby permit'}</dd><dt>Address</dt><dd>${p ? p.address : ''}</dd></dl><textarea id="notes" placeholder="Reviewer notes"></textarea><div class="actions"><button class="action primary" onclick="review('confirmed')">Confirm</button><button class="action" onclick="review('rejected')">Reject</button><button class="action" onclick="review('field_check')">Field check</button><button class="action" onclick="review('bad_match')">Bad permit match</button></div></div></div>`;
      renderList();
    }
    window.review = async function(decision) {
      await fetch('/api/reviews', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({case_id:selected.case_id, decision, notes:byId('notes').value}) });
      selected.review_status = decision;
      renderList();
    }
    load();
  </script>
</body>
</html>"""


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/api/cases")
def cases() -> list[dict]:
    return json.loads(_cases_path().read_text(encoding="utf-8"))


@app.get("/api/run-meta")
def run_meta() -> dict:
    return json.loads(_run_artifact_path("run_meta.json").read_text(encoding="utf-8"))


@app.post("/api/reviews")
def review(payload: Review) -> dict[str, str]:
    REVIEWS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with REVIEWS_PATH.open("a", encoding="utf-8") as f:
        f.write(payload.model_dump_json() + "\n")
    return {"ok": "true"}


@app.get("/image")
def image(path: str) -> FileResponse:
    if is_gs_uri(path):
        _, _, object_name = path[5:].partition("/")
        destination = Path("/tmp/scaffold-review/images") / object_name
        download_to_path(path, destination)
        return FileResponse(destination)
    image_path = Path(path).resolve()
    if not image_path.exists() or image_path.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(image_path)
