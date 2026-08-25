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

Requires Python 3.10+.

Install dependencies in a virtual environment:

```powershell
python -m venv venv
.\venv\Scripts\python -m pip install -U pip
.\venv\Scripts\python -m pip install -e .[dev]
```

Install or upgrade Nodus explicitly if needed:

```powershell
.\venv\Scripts\python -m pip install --upgrade nodus-lang
```

Use the module form for CLI commands in this environment:

```powershell
.\venv\Scripts\python -m nodus check workflows\repo_change_request_v1.nd
.\venv\Scripts\python -m nodus run script.nd
```

The `nodus.exe` launcher may be blocked by local application control on some Windows setups, while `python -m nodus ...` still works.

## Verification

Workflow check:

```powershell
.\venv\Scripts\python -m nodus check workflows\repo_change_request_v1.nd
```

Tests:

```powershell
$env:PYTHONPATH='src'
.\venv\Scripts\python -m unittest tests.test_agent_service tests.test_agent_service_api -v
```

As of August 25, 2026, the current repo state passes:

- workflow check for `workflows/repo_change_request_v1.nd`
- `35/35` service and API tests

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
