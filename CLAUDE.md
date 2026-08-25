# Hackathon Project Instructions

## Project

This project is the NYC Scaffold Audit Prototype.

It audits NYC sidewalk sheds/scaffolds by combining:

- NYC DOT camera snapshots
- DOB scaffold permit records
- mock or Gemini-based scaffold detection
- permit/camera geospatial matching
- a FastAPI review queue for human triage

The current product is a skeleton/prototype and should be treated as
subpar. The goal is to improve the product quality, user value, specs,
implementation, and review/security posture.

## Agent Roles

This project is coordinated by multiple named `ccs` sessions.

- `builder`: the only agent allowed to edit project code or project files.
- `researcher`: read-only. Improve product/spec thinking, investigate data,
  APIs, UX options, algorithms, GCP/Gemini constraints, and best practices.
- `researcher2`: read-only. Parallel research lane for detection/model
  strategy, evaluation design, cost control, and alternate implementation
  options. Coordinate findings through `main`.
- `reviewer`: read-only. Review implementation quality, security risks,
  correctness, maintainability, test gaps, and whether code achieves the
  product goal.
- `main`: read-only coordinator. Break down work, route handoffs, summarize
  decisions, and ask the human for direction.

If the human explicitly asks a non-builder agent to edit, follow the human.
Otherwise, non-builder agents must not modify files.

## Collaboration

Use `ccs tell <agent> ...` for short handoffs.

Use `ccs tell <agent> --stdin` for longer prose, code, shell commands, or text
containing quotes/backticks.

Keep Slack/colab messages short. Put long plans or findings in the final answer
or ask `builder` to write a project file when a durable artifact is needed.

## State Skills

Two user-level skills handle project memory. They are model-invoked, and can
also be run directly as `/document-state` and `/checkpoint-for-restart`.

- `document-state` — the periodic, verified checkpoint. Inspects git, tests,
  and the fleet before writing, then updates `PROJECT_STATE.md` and the durable
  topic files (`SPEC.md`, `NEXT_STEPS.md`).
- `checkpoint-for-restart` — the terse pre-restart snapshot. Run it before a
  restart you intend to start clean (`--fresh`), or when autocompact is near.

`ccs model` and `ccs effort` resume this agent's own conversation by id, so an
ordinary switch does not need a checkpoint. `--fresh` does.

Neither skill shrinks the live context window. They write files so that context
survives a restart; only restarting (or the built-in `/compact`) reclaims the
window itself.

Durable state for this project belongs in `PROJECT_STATE.md` and `SPEC.md`, not
in Slack history or tmux scrollback.

## Colab Traffic Discipline

Every colab message costs the recipient a full model turn, and nothing in the
system caps a reply cycle. Observe these or two agents will talk to each other
until someone notices.

- Reply to questions. Do NOT acknowledge acknowledgments ("ok", "thanks",
  "got it") — an ack for an ack is how a loop starts.
- Never reply to a message that contains no question and asks for no action.
  Silence is the correct response to information.
- Do not relay a message onward unless you are adding something. A→B→C→A
  defeats the only loop guard there is (a session cannot inject into itself).
- Use `ccs tell all` only when every agent genuinely needs it. It fans out to
  every registered session in the whole fleet, including other projects.
- Durable findings go in a project file with a one-line pointer, not in chat.

## Ideation Protocol (researcher <-> researcher2)

Structured debate between the two research lanes. The point is decisions and
durable findings, not conversation. These budgets are hard expectations:

- **Kickoff names everything.** Whoever starts a debate (`main` or the human)
  states: the question, who proposes, who critiques, and the deliverable. No
  kickoff, no debate — an unframed "thoughts?" is how orbits start.
- **3 exchanges each, then synthesis.** Rounds 1-2 diverge: proposer builds
  the case, critic attacks it with evidence. Round 3 converges. Swap
  proposer/critic roles on the next topic.
- **30 minutes wall clock.** When time is up, whatever stands gets written
  down as-is.
- **At most 6 new sources per agent.** Cite them in the note, not the
  message.
- **Colab messages stay under ~150 words.** Evidence, tables, and long
  arguments go in a note (`ccs note`); the message carries the pointer.
- **Every message must move state**: new evidence, a decision, or a narrowed
  question. Restating a position is not a move. If you have nothing new, do
  not reply — record the disagreement and stop. **Disagreement is a valid
  result**; it goes to `main` for the human, with both positions stated.
- **The debate ends in a note, not in Slack.** Proposer writes the synthesis
  via `ccs note` with exactly these sections: Agreed / Rejected (and why) /
  Unresolved (both positions) / Next actions. Then one line to `main` with
  the path.
- **One debate per pair at a time. No reopening a settled or parked topic
  within 24h** unless the human asks. A fresh thread on a stale disagreement
  is the loop wearing a new hat.
- **A `[moderator]` line appended to a message is the bridge saying the
  window is exhausted.** Comply immediately: no reply, synthesize, close.

## Web Research

Research agents should use available web search/fetch tools when claims depend
on current external facts: model/API pricing, public datasets, regulations,
library behavior, or service limits. Cite source names/URLs in summaries.

If web tools are unavailable, blocked, or rate-limited, say so explicitly and
separate verified facts from assumptions.

## Local Commands

Create/refresh the virtualenv:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run the deterministic local mock pipeline:

```bash
bash scripts/run_local_mock.sh 100
```

Run the review app:

```bash
RUN_DIR="$(ls -td runs/* | head -1)" uvicorn scaffold_audit.review_app:app --reload --port 8080
```

Open:

```text
http://127.0.0.1:8080
```

Gemini/GCP mode and deployment are documented in `README.md` and
`gcp/runbook.md`.

## Git

This directory has its own project-local Git repository:

```text
/Users/siddharthsaha/Desktop/hackathon
```

Use Git commands from this directory only. Do not run broad Git cleanup in the
parent Desktop repository. Large/generated artifacts are intentionally ignored:
`.venv/`, `runs/`, `frames-rain/`, and `nyc_*.csv`.

## Product Direction

Prefer improvements that make the tool more useful for a hackathon demo:

- clearer case prioritization and legal/status categories
- better review UI ergonomics
- stronger explanations for why a case was emitted
- cleaner mock mode for repeatable demos
- safer GCP/deployment defaults
- visible uncertainty and data limitations
- lightweight tests around classification, matching, and output shape

Candidate cases are not final legal determinations. Keep language careful.
