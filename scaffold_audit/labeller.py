"""A minimal local labelling view.

The human's time is the scarce resource, so the task is bounded and the
interaction is one keystroke: **y** shed, **n** no shed, **a** ambiguous.
One frame at a time, a visible "N of M" counter, no login, no scroll, and every
answer written to a JSONL immediately so quitting halfway loses nothing.

    python -m scaffold_audit.labeller --sample runs/<run>/label_sample.json

Resuming is automatic: frames already in the labels file are skipped, so the
counter always shows real remaining work.

**What the resulting labels can support.** With n=40 the honest output is a
qualitative statement, not a number; n=100 supports a figure at roughly +-6
points; n=300 buys little beyond n=100. n=40 cannot support separate
sensitivity and specificity figures at all — per-class intervals run about +-27
points. When a number is finally printed it must carry its interval, never a
bare percentage. Until labels exist, SPEC.md decision 4 stands unchanged.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from random import Random
from typing import Any

from pydantic import BaseModel

ANSWERS = {"yes_shed", "no_shed", "ambiguous"}

# The question is FRAME-LEVEL and building attribution must not leak into it:
# attribution is separately unsolved (92 attributable cameras of 963), and a
# label that mixes the two is unusable for anything at all.
QUESTION = "Does this frame show a sidewalk shed or scaffold structure anywhere?"

# Defined tightly or it becomes a dumping ground. Both exclusions matter:
# darkness is a tier-0 drop rather than a label, and "which building" is not
# the labeller's job.
AMBIGUOUS_DEFINITION = (
    "I can see the relevant area but cannot tell whether the structure is a "
    "sidewalk shed. NOT for frames that are too dark to read — those are a "
    "frame-quality drop, not a label. NOT for 'I cannot tell which building' — "
    "that is not this task."
)

# Pre-registered abort, fixed before any labelling so it cannot be chosen after
# seeing results. At n=30 the lower bound holds >= 0.70 only while ambiguous
# <= 4: at 4 ambiguous, 26/30 gives a lower bound of 0.70, exactly at the line;
# at 5 it falls to 0.66 and the result is inconclusive.
AMBIGUITY_BUDGET = 4
AMBIGUITY_BUDGET_BASIS = 30

# Blind re-label pass. One labeller otherwise gives zero inter-rater signal,
# and this is the only handle on label noise available.
RELABEL_COUNT = 10


@dataclass(frozen=True)
class SampleFrame:
    frame_id: str
    image_path: str
    camera_id: str = ""
    stratum: str = ""
    order: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "image_path": self.image_path,
            "camera_id": self.camera_id,
            "stratum": self.stratum,
            "order": self.order,
        }


def load_sample(path: Path) -> list[SampleFrame]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload["frames"] if isinstance(payload, dict) else payload
    return [
        SampleFrame(
            frame_id=row["frame_id"],
            image_path=row["image_path"],
            camera_id=row.get("camera_id", ""),
            stratum=row.get("stratum", ""),
            order=row.get("order", index),
        )
        for index, row in enumerate(rows)
    ]


def load_labels(path: Path, pass_name: str = "main") -> dict[str, dict[str, Any]]:
    """Existing answers for one pass, keyed by frame_id.

    Passes are kept separate so the blind re-label does not overwrite the
    original answer — comparing the two is the only inter-rater signal
    available with a single labeller.
    """
    if not path.exists():
        return {}
    labels: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue  # a partially-written final line; the rest is still good
        if row.get("frame_id") and row.get("pass", "main") == pass_name:
            labels[row["frame_id"]] = row
    return labels


def append_label(
    path: Path,
    frame: SampleFrame,
    answer: str,
    elapsed_ms: int = 0,
    pass_name: str = "main",
) -> dict[str, Any]:
    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {sorted(ANSWERS)}, got {answer!r}")
    row = {
        "frame_id": frame.frame_id,
        "camera_id": frame.camera_id,
        "stratum": frame.stratum,
        "answer": answer,
        "pass": pass_name,
        "labelled_at": datetime.now(UTC).isoformat(),
        "elapsed_ms": elapsed_ms,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")
    return row


def summarise_labels(labels: dict[str, dict[str, Any]], total: int = 0) -> dict[str, Any]:
    """Counts only. No rate is derived here.

    A proportion computed off 40 labels reads like a measurement and is not one;
    the interval belongs with it or the number does not get printed.

    Ambiguous frames are counted and reported, and are **never excluded** —
    dropping them would remove exactly the hard cases and bias the result
    optimistically. The headline treats ambiguous as an error.
    """
    counts = {answer: 0 for answer in sorted(ANSWERS)}
    for row in labels.values():
        if row.get("answer") in counts:
            counts[row["answer"]] += 1
    ambiguous = counts["ambiguous"]
    budget = ambiguity_budget_for(total or len(labels))
    return {
        "labelled": len(labels),
        "counts": counts,
        "ambiguous": ambiguous,
        "ambiguity_budget": budget,
        "over_ambiguity_budget": ambiguous > budget,
        "note": (
            "Counts only. Any rate derived from these must be reported with a "
            "confidence interval; a sample of this size supports a qualitative "
            "statement, not a bare percentage. Ambiguous frames are counted as "
            "errors in the headline and are never excluded."
        ),
    }


def ambiguity_budget_for(total: int) -> int:
    """Scale the pre-registered budget to the sample actually drawn.

    Fixed in advance, so the abort cannot be chosen after seeing results.
    """
    if total <= 0:
        return AMBIGUITY_BUDGET
    return max(1, round(AMBIGUITY_BUDGET * total / AMBIGUITY_BUDGET_BASIS))


class LabelAnswer(BaseModel):
    """Declared at module scope deliberately.

    With ``from __future__ import annotations`` every annotation is a string,
    and FastAPI cannot resolve one naming a class local to a factory function —
    it silently falls back to reading the parameter as a query scalar, so every
    POST 422s on a "missing query parameter".
    """

    frame_id: str
    answer: str
    elapsed_ms: int = 0
    pass_name: str = "main"


def _relabel_frames(
    frames: list[SampleFrame], main_labels: dict[str, dict[str, Any]]
) -> list[SampleFrame]:
    """Deterministic subset of already-labelled frames for the blind re-pass.

    Seeded on the frame ids so the same set comes back on a resume; the human
    is never shown their earlier answer.
    """
    labelled = [f for f in frames if f.frame_id in main_labels]
    rng = Random("relabel:" + ",".join(sorted(f.frame_id for f in labelled)))
    chosen = labelled[:]
    rng.shuffle(chosen)
    return chosen[:RELABEL_COUNT]


def build_app(sample_path: Path, labels_path: Path, frames_root: Path):
    """FastAPI app serving the one-frame-at-a-time view."""
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse

    frames = load_sample(sample_path)
    by_id = {frame.frame_id: frame for frame in frames}
    app = FastAPI(title="Scaffold frame labelling")

    @app.get("/api/queue")
    def queue() -> dict[str, Any]:
        main_labels = load_labels(labels_path, pass_name="main")
        remaining = [f.to_dict() for f in frames if f.frame_id not in main_labels]
        summary = summarise_labels(main_labels, total=len(frames))
        payload: dict[str, Any] = {
            "question": QUESTION,
            "ambiguous_definition": AMBIGUOUS_DEFINITION,
            "pass": "main",
            "total": len(frames),
            "done": len(frames) - len(remaining),
            "remaining": remaining,
            "summary": summary,
        }
        if remaining:
            return payload

        # Main pass complete: serve the blind re-label. The previous answer is
        # never sent to the client, so the human cannot see what they said.
        relabel_order = _relabel_frames(frames, main_labels)
        done_relabel = load_labels(labels_path, pass_name="relabel")
        payload.update(
            {
                "pass": "relabel",
                "total": len(relabel_order),
                "done": len(relabel_order) - len([f for f in relabel_order if f.frame_id not in done_relabel]),
                "remaining": [
                    f.to_dict() for f in relabel_order if f.frame_id not in done_relabel
                ],
            }
        )
        return payload

    @app.post("/api/label")
    def label(answer: LabelAnswer) -> dict[str, Any]:
        frame = by_id.get(answer.frame_id)
        if frame is None:
            raise HTTPException(status_code=404, detail=f"unknown frame {answer.frame_id}")
        try:
            append_label(
                labels_path, frame, answer.answer, answer.elapsed_ms, pass_name=answer.pass_name
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        labels = load_labels(labels_path, pass_name=answer.pass_name)
        return {"ok": True, "done": len(labels), "total": len(frames)}

    @app.get("/frame/{frame_id}")
    def frame_image(frame_id: str) -> FileResponse:
        frame = by_id.get(frame_id)
        if frame is None:
            raise HTTPException(status_code=404, detail="unknown frame")
        path = Path(frame.image_path)
        if not path.is_absolute():
            path = frames_root / path
        path = path.resolve()
        # Confine to the frames root: image_path comes from a sample file.
        if not path.is_file() or not str(path).startswith(str(frames_root.resolve())):
            raise HTTPException(status_code=404, detail="frame not found")
        return FileResponse(path)

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return INDEX_HTML

    return app


INDEX_HTML = """<!doctype html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Label frames</title>
<style>
  :root { color-scheme: light dark; }
  * { box-sizing: border-box; }
  body { margin:0; height:100vh; overflow:hidden; display:flex; flex-direction:column;
         font:15px/1.5 ui-sans-serif,system-ui,-apple-system,sans-serif;
         background:#0f1115; color:#e8eaed; }
  header { padding:.7rem 1.25rem; border-bottom:1px solid #262a33; }
  .row { display:flex; align-items:baseline; gap:1rem; }
  h1 { font-size:1.02rem; margin:0; font-weight:600; }
  .counter { font-variant-numeric:tabular-nums; color:#9aa4b2; margin-left:auto; }
  .amb { font-variant-numeric:tabular-nums; color:#9aa4b2; }
  .amb.warn { color:#f0b849; } .amb.over { color:#f2665e; font-weight:600; }
  .badge { font-size:11px; letter-spacing:.04em; text-transform:uppercase;
           background:#2a3040; color:#9aa4b2; border-radius:4px; padding:.15rem .45rem; }
  .bar { height:3px; background:#262a33; }
  .bar > div { height:100%; background:#4f9cf9; transition:width .15s ease; }
  main { flex:1; display:flex; align-items:center; justify-content:center; padding:1rem; min-height:0; }
  img { max-width:100%; max-height:100%; object-fit:contain; border-radius:6px; background:#000; }
  footer { padding:.7rem 1.25rem; border-top:1px solid #262a33; }
  .buttons { display:flex; gap:.5rem; align-items:center; flex-wrap:wrap; }
  button { font:inherit; padding:.5rem 1rem; border-radius:6px; border:1px solid #333a47;
           background:#1a1e26; color:#e8eaed; cursor:pointer; }
  button:hover { background:#232833; }
  kbd { font:600 12px ui-monospace,monospace; background:#2a3040; border-radius:4px;
        padding:.1rem .35rem; margin-right:.4rem; }
  .def { color:#7c8698; font-size:12.5px; margin-top:.5rem; max-width:70ch; }
  .done { text-align:center; padding:3rem 1rem; }
  .done h2 { margin:0 0 .5rem; }
  .caveat { max-width:40rem; margin:1rem auto 0; color:#9aa4b2; font-size:13px; text-align:left; }
</style>
</head>
<body>
  <header>
    <div class="row">
      <h1 id="question">&nbsp;</h1>
      <span class="badge" id="passBadge" hidden></span>
      <span class="counter" id="counter"></span>
    </div>
    <div class="def" id="ambDef"></div>
  </header>
  <div class="bar"><div id="bar" style="width:0%"></div></div>
  <main id="main"></main>
  <footer id="footer">
    <div class="buttons">
      <button onclick="answer('yes_shed')"><kbd>Y</kbd>Yes, structure present</button>
      <button onclick="answer('no_shed')"><kbd>N</kbd>No structure</button>
      <button onclick="answer('ambiguous')"><kbd>A</kbd>Ambiguous</button>
      <span class="amb" id="ambCount"></span>
    </div>
  </footer>
<script>
let queue = [], total = 0, done = 0, shownAt = 0, pass = 'main';
let ambiguous = 0, ambBudget = 0;

async function loadQueue() {
  const d = await (await fetch('/api/queue')).json();
  queue = d.remaining; total = d.total; done = d.done; pass = d.pass;
  ambiguous = d.summary.ambiguous; ambBudget = d.summary.ambiguity_budget;
  document.getElementById('question').textContent = d.question;
  document.getElementById('ambDef').textContent = 'Ambiguous means: ' + d.ambiguous_definition;
  render();
}

function renderAmbiguity() {
  const el = document.getElementById('ambCount');
  el.textContent = `ambiguous ${ambiguous} / budget ${ambBudget}`;
  el.className = 'amb' + (ambiguous > ambBudget ? ' over'
                        : ambiguous >= ambBudget - 1 ? ' warn' : '');
}

function render() {
  const badge = document.getElementById('passBadge');
  badge.hidden = pass !== 'relabel';
  badge.textContent = 'blind re-label';
  document.getElementById('bar').style.width = total ? (done / total * 100) + '%' : '0%';
  renderAmbiguity();
  const counter = document.getElementById('counter');

  if (!queue.length) {
    counter.textContent = `${done} of ${total} \u2014 done`;
    document.getElementById('footer').style.display = 'none';
    const over = ambiguous > ambBudget;
    document.getElementById('main').innerHTML =
      `<div class="done"><h2>${total} frames labelled.</h2>
       <p class="counter">Answers are in the labels file. You can close this tab.</p>
       ${over ? `<p class="caveat" style="color:#f2665e"><strong>Over the ambiguity
       budget: ${ambiguous} of ${total}, budget ${ambBudget}.</strong> The
       pre-registered outcome here is INCONCLUSIVE \u2014 frame quality or the
       instruction gets fixed and the set is re-run. Do not relabel after seeing
       this.</p>` : ''}
       <p class="caveat">A sample this size supports a qualitative statement, not a
       precision figure. Ambiguous frames count as errors in the headline and are
       never excluded \u2014 dropping them would remove the hard cases and bias the
       result optimistically. Any rate must be reported with its interval, computed
       at the n actually reached.</p></div>`;
    return;
  }
  counter.textContent = `${done + 1} of ${total}`;
  const f = queue[0];
  document.getElementById('main').innerHTML =
    `<img src="/frame/${encodeURIComponent(f.frame_id)}" alt="camera frame" />`;
  shownAt = performance.now();
  if (queue[1]) new Image().src = `/frame/${encodeURIComponent(queue[1].frame_id)}`;
}

async function answer(value) {
  if (!queue.length) return;
  const f = queue.shift();
  done += 1;
  if (value === 'ambiguous') ambiguous += 1;
  render();
  await fetch('/api/label', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      frame_id: f.frame_id, answer: value, pass_name: pass,
      elapsed_ms: Math.round(performance.now() - shownAt)
    })
  });
  if (!queue.length) loadQueue();   // main pass done -> pick up the re-label pass
}

addEventListener('keydown', (e) => {
  const k = e.key.toLowerCase();
  if (k === 'y') answer('yes_shed');
  else if (k === 'n') answer('no_shed');
  else if (k === 'a') answer('ambiguous');
});

loadQueue();
</script>
</body>
</html>
"""


def build_placeholder_sample(
    frames_dir: Path, out_path: Path, size: int = 60
) -> list[SampleFrame]:
    """A uniform sample so the UI is clickable before the design lands.

    Explicitly a placeholder: uniform sampling is known to be the wrong design
    here, because a high base rate makes most draws uninformative. The stratum
    is recorded as ``placeholder_uniform`` so any labels collected against it
    can be identified and set aside once the stratified design arrives.
    """
    from .frames import collect_frames, triage_frames

    kept = triage_frames(collect_frames(frames_dir)).kept
    step = max(1, len(kept) // size)
    chosen = kept[::step][:size]
    frames = [
        SampleFrame(
            frame_id=path.stem,
            image_path=path.name,
            camera_id=path.stem,
            stratum="placeholder_uniform",
        )
        for path in chosen
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(
            {
                "design": "placeholder_uniform",
                "warning": (
                    "Uniform sample built so the labelling UI is usable before the "
                    "stratified design lands. Not a valid basis for a measured claim."
                ),
                "frames": [f.to_dict() for f in frames],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return frames


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", default="", help="Path to a sample JSON file.")
    parser.add_argument("--labels", default="labels.jsonl", help="Where answers are appended.")
    parser.add_argument("--frames-dir", default="frames-rain")
    parser.add_argument("--port", type=int, default=8090)
    parser.add_argument(
        "--build-placeholder-sample",
        type=int,
        default=0,
        metavar="N",
        help="Write a uniform placeholder sample of N frames and exit.",
    )
    args = parser.parse_args()

    frames_dir = Path(args.frames_dir).resolve()
    sample_path = Path(args.sample) if args.sample else Path("label_sample.json")

    if args.build_placeholder_sample:
        frames = build_placeholder_sample(
            frames_dir, sample_path, size=args.build_placeholder_sample
        )
        print(f"wrote {len(frames)} frames to {sample_path} (placeholder uniform sample)")
        return

    if not sample_path.exists():
        raise SystemExit(
            f"no sample at {sample_path}. Build a placeholder with:\n"
            f"  python -m scaffold_audit.labeller --build-placeholder-sample 60"
        )

    import uvicorn

    app = build_app(sample_path, Path(args.labels), frames_dir)
    print(f"labelling {len(load_sample(sample_path))} frames -> {args.labels}")
    print(f"open http://127.0.0.1:{args.port}")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
