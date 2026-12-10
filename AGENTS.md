# AGENTS.md

This project tests whether Codex can work effectively in **Nodus** (`nodus-lang`; floor in
`pyproject.toml`). What it is and how to run it are in `README.md`, the contract in `agent.md`,
and the rules for changes in `CONTRIBUTING.md`.

```bash
pip install -e ".[dev]"
python -m nodus check workflows/repo_change_request_v1.nd
python -m pytest -q
```

Use `python -m nodus`: the `nodus.exe` launcher may be blocked on Windows.

## Nodus

For the language, use the Codex skill, `skills/nodus/` in the
[Nodus repo](https://github.com/Masterplanner25/Nodus/tree/main/skills). Install it by copying
that folder to `$CODEX_HOME/skills/nodus` or `~/.codex/skills/nodus`. Do not copy language
rules into this file: the last set was for 5.13.0, and several had stopped being true.

Two that this project runs into:

- **`nodus check` takes a variable's type from its first value.** `let x = "a"` then `x = nil`
  fails the check, though it runs. Annotate it (`let x: any = "a"`) or keep it in a map.
- **Step results should be JSON-serializable.** Prefer maps, not records.

## This project

- Nodus owns policy assessment, planning, approval shaping, result contracts and memory intent.
  The host hydrates external facts and enforces the hard security boundaries.
- **Check where the work happens, not on the way in.** A path check in the HTTP layer alone was
  a hole: the service could be called without it.
- **Check the thing that runs.** The validation policy and the code that runs the command share
  one parser, `split_command`, so they cannot disagree about which program it is.
- **One Nodus run at a time**, through `WorkflowRuntime`: Nodus collects output by replacing
  `sys.stdout`, which is one per process.
