# Nodus Codex Lab

Working title for a repo that tests a simple question:

Can Codex work effectively in Nodus?

This project is not primarily a product repo. It is an evaluation repo for the Nodus language, runtime, workflow model, and Codex-facing developer experience.

The current vertical slice is a workflow-native agent service where:

- Nodus owns workflow sequencing, policy assessment, planning, approval shaping, result contracts, and memory intent
- the Python host owns persistence, HTTP/API, tool execution, approval storage, and hard security boundaries

## Why This Repo Exists

The purpose of this repo is to exercise Nodus under realistic agent-style work instead of toy scripts.

It is being used to answer questions like:

- Can Codex reliably read, write, and debug `.nd` workflows?
- Are the Nodus language rules clear enough for iterative agent development?
- Can durable pause/resume, approval gates, memory, and audit trails be expressed cleanly with Nodus as the execution layer?
- Where are the rough edges in the Nodus ecosystem, skills, docs, runtime, and package compatibility story?

When this repo exposes friction, parser traps, runtime gaps, packaging issues, or skill/documentation problems, those findings are intended to flow back into the main Nodus repo and ecosystem work.

## Current Slice

The implemented slice is `repo_change_request_v1`.

It supports:

- durable run persistence in SQLite
- approval-driven pause and resume
- tool invocation auditing
- artifact persistence and inspection
- memory recall and persisted memory writes
- tenant-scoped policy enforcement
- restart-path durability across service instances

Most of the reasoning-heavy behavior has already been pushed into the Nodus workflow.

## Repo Layout

- `workflows/`
  Nodus workflow definitions, including `repo_change_request_v1.nd`
- `src/nodus_codex_lab/`
  Python host service, API layer, store, runtime bridge, and repo tools
- `tests/`
  service-layer and API-layer coverage
- `docs/`
  workflow spec, API contract, and planning material
- `AGENTS.md`
  repo-local instructions for Codex working in this codebase
- `agent.md`
  short project contract and architectural boundary

## Local Setup

Requires Python 3.11 or newer and Nodus 6.6.1 or newer.

```powershell
git clone https://github.com/Masterplanner25/Nodus_Codex_Lab.git
cd Nodus_Codex_Lab
python -m venv venv
.\venv\Scripts\python -m pip install -e ".[dev,server]"
```

Run the service:

```powershell
.\venv\Scripts\python -m uvicorn main:app --port 8000
```

It answers on loopback only, and has no login: see [SECURITY.md](SECURITY.md). Out of the
box there is one tenant, `tenant_acme`, which may change files in this repository.

Use `python -m nodus` for CLI commands. The `nodus.exe` launcher may be blocked by local
application control on some Windows setups.

## Verification

```powershell
.\venv\Scripts\python -m nodus check workflows\repo_change_request_v1.nd
.\venv\Scripts\python -m pytest -q
```

CI runs both on every pull request, against the latest nodus-lang on PyPI.

## What Is Still A Placeholder

The workflow plans a change, waits for approval and shapes the result. Its `apply_change` and
`validate_change` steps return placeholders: the host writes the files and runs the validation
commands after the workflow has finished.

## What Success Looks Like

This repo is successful if it helps improve Nodus and the Codex-on-Nodus workflow by making the real problems visible:

- language ergonomics issues
- workflow authoring traps
- resume/durability edge cases
- packaging and versioning mismatches
- ecosystem compatibility gaps
- missing docs or skill guidance

If the repo produces a solid testbed and useful feedback into the upstream Nodus project, it is doing its job.

## Naming

`Nodus Codex Lab` is the chosen repo name for this testbed.

The repo is closer to:

- a Nodus compatibility and workflow testbed for Codex
- an agent-workflow proving ground for Nodus
- a feedback loop from real Codex use back into the Nodus ecosystem

The repo purpose stays the same even if the surrounding implementation evolves.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md), and [SECURITY.md](SECURITY.md) to report a
vulnerability. MIT, see [LICENSE](LICENSE).
