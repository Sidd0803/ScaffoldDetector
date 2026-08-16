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
from typing import Any

from pydantic import BaseModel

ANSWERS = {"yes_shed", "no_shed", "ambiguous"}


@dataclass(frozen=True)
class SampleFrame:
    frame_id: str
    image_path: str
    camera_id: str = ""
    stratum: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "image_path": self.image_path,
            "camera_id": self.camera_id,
            "stratum": self.stratum,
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
        )
        for row in rows
    ]


def load_labels(path: Path) -> dict[str, dict[str, Any]]:
    """Existing answers keyed by frame_id. Last write wins on a re-label."""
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
        if row.get("frame_id"):
            labels[row["frame_id"]] = row
    return labels


def append_label(path: Path, frame: SampleFrame, answer: str, elapsed_ms: int = 0) -> dict[str, Any]:
    if answer not in ANSWERS:
        raise ValueError(f"answer must be one of {sorted(ANSWERS)}, got {answer!r}")
    row = {
        "frame_id": frame.frame_id,
        "camera_id": frame.camera_id,
        "stratum": frame.stratum,
        "answer": answer,
        "labelled_at": datetime.now(UTC).isoformat(),
        "elapsed_ms": elapsed_ms,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")
    return row


def summarise_labels(labels: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Counts only. No rate is derived here.

    A proportion computed off 40 labels reads like a measurement and is not one;
    the interval belongs with it or the number does not get printed.
    """
    counts = {answer: 0 for answer in sorted(ANSWERS)}
    for row in labels.values():
        if row.get("answer") in counts:
            counts[row["answer"]] += 1
    return {
        "labelled": len(labels),
        "counts": counts,
        "note": (
            "Counts only. Any rate derived from these must be reported with a "
            "confidence interval; a sample of this size supports a qualitative "
            "statement, not a bare percentage."
        ),
    }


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


def build_app(sample_path: Path, labels_path: Path, frames_root: Path):
    """FastAPI app serving the one-frame-at-a-time view."""
    from fastapi import FastAPI, HTTPException
    from fastapi.responses import FileResponse, HTMLResponse

    frames = load_sample(sample_path)
    by_id = {frame.frame_id: frame for frame in frames}
    app = FastAPI(title="Scaffold frame labelling")

    @app.get("/api/queue")
    def queue() -> dict[str, Any]:
        labels = load_labels(labels_path)
        remaining = [f.to_dict() for f in frames if f.frame_id not in labels]
        return {
            "total": len(frames),
            "done": len(frames) - len(remaining),
            "remaining": remaining,
            "summary": summarise_labels(labels),
        }

    @app.post("/api/label")
    def label(answer: LabelAnswer) -> dict[str, Any]:
        frame = by_id.get(answer.frame_id)
        if frame is None:
            raise HTTPException(status_code=404, detail=f"unknown frame {answer.frame_id}")
        try:
            append_label(labels_path, frame, answer.answer, answer.elapsed_ms)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        labels = load_labels(labels_path)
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
  header { display:flex; align-items:baseline; gap:1rem; padding:.75rem 1.25rem;
           border-bottom:1px solid #262a33; }
  h1 { font-size:1rem; margin:0; font-weight:600; }
  .counter { font-variant-numeric:tabular-nums; color:#9aa4b2; }
  .bar { height:3px; background:#262a33; }
  .bar > div { height:100%; background:#4f9cf9; transition:width .15s ease; }
  main { flex:1; display:flex; align-items:center; justify-content:center; padding:1rem; min-height:0; }
  img { max-width:100%; max-height:100%; object-fit:contain; border-radius:6px;
        image-rendering:auto; background:#000; }
  footer { padding:.75rem 1.25rem; border-top:1px solid #262a33;
           display:flex; gap:.5rem; align-items:center; flex-wrap:wrap; }
  button { font:inherit; padding:.5rem 1rem; border-radius:6px; border:1px solid #333a47;
           background:#1a1e26; color:#e8eaed; cursor:pointer; }
  button:hover { background:#232833; }
  kbd { font:600 12px ui-monospace,monospace; background:#2a3040; border-radius:4px;
        padding:.1rem .35rem; margin-right:.4rem; }
  .hint { color:#7c8698; margin-left:auto; font-size:13px; }
  .done { text-align:center; padding:3rem 1rem; }
  .done h2 { margin:0 0 .5rem; }
  .caveat { max-width:38rem; margin:1rem auto 0; color:#9aa4b2; font-size:13px; text-align:left; }
</style>
</head>
<body>
  <header>
    <h1>Is there a sidewalk shed or scaffold in this frame?</h1>
    <span class="counter" id="counter"></span>
  </header>
  <div class="bar"><div id="bar" style="width:0%"></div></div>
  <main id="main"></main>
  <footer id="footer">
    <button onclick="answer('yes_shed')"><kbd>Y</kbd>Shed</button>
    <button onclick="answer('no_shed')"><kbd>N</kbd>No shed</button>
    <button onclick="answer('ambiguous')"><kbd>A</kbd>Ambiguous</button>
    <span class="hint">Answer what you can see. Ambiguous is a real answer, not a failure.</span>
  </footer>
<script>
let queue = [], total = 0, done = 0, shownAt = 0;

async function loadQueue() {
  const r = await fetch('/api/queue');
  const d = await r.json();
  queue = d.remaining; total = d.total; done = d.done;
  render();
}

function render() {
  const counter = document.getElementById('counter');
  const bar = document.getElementById('bar');
  bar.style.width = total ? (done / total * 100) + '%' : '0%';
  if (!queue.length) {
    counter.textContent = `${done} of ${total} — done`;
    document.getElementById('footer').style.display = 'none';
    document.getElementById('main').innerHTML =
      `<div class="done"><h2>All ${total} frames labelled.</h2>
       <p class="counter">Answers are in the labels file. You can close this tab.</p>
       <p class="caveat">A sample this size supports a qualitative statement about the
       detector, not a precision figure. Any rate computed from it must be reported
       with its interval.</p></div>`;
    return;
  }
  counter.textContent = `${done + 1} of ${total}`;
  const f = queue[0];
  document.getElementById('main').innerHTML =
    `<img src="/frame/${encodeURIComponent(f.frame_id)}" alt="camera frame" />`;
  shownAt = performance.now();
  // Warm the next image so the keystroke feels instant.
  if (queue[1]) new Image().src = `/frame/${encodeURIComponent(queue[1].frame_id)}`;
}

async function answer(value) {
  if (!queue.length) return;
  const f = queue.shift();
  done += 1;
  render();  // advance immediately; the write is not on the critical path
  await fetch('/api/label', {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      frame_id: f.frame_id, answer: value,
      elapsed_ms: Math.round(performance.now() - shownAt)
    })
  });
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
