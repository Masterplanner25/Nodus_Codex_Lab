# AGENTS.md

## Language

This project uses **Nodus** (`nodus-lang 5.3.0` in the local venv as of August 25, 2026).

Install: `pip install nodus-lang`

## Running scripts

```bash
python -m nodus run script.nd
python -m nodus run --time-limit 5000 script.nd
python -m nodus check script.nd
python -m nodus fmt script.nd
python -m nodus repl
```

## Critical rules

- `{k: v}` is a record. Use dot access: `r.key`.
- `{"k": v}` is a map. Use bracket access: `m["key"]`.
- `json.parse()` returns a map. Never use dot access on parsed JSON.
- `+=`, `-=`, `*=`, `/=` work. `**` does not - use `math.pow()`.
- `print()` is single-argument. Use interpolation: `print("value: \(x)")`.
- Prefer interpolating simple identifiers. Bind complex expressions like map indexing or `len(...)` to locals before `\(x)`.
- Expressions cannot span newlines. Keep calls and list literals on one line.
- Bare numbers are floats. Use `i` suffix for counters, indices, loop bounds, and workflow state.
- Imports must be top-level only.
- Avoid reserved words like `record` as loop variables or local identifiers.
- Assigning to an outer `let` inside a closure creates a nil local shadow. Use a map for shared mutable state.
- `spawn()` takes a coroutine value, not a function literal.
- Channels are built in. Use `channel()`, `send()`, `recv()`, `close()`. Do not import `std:channel`.
- Workflow results are maps. Use `r["steps"]["name"]` and `r["state"]["name"]`.
- `checkpoint` is valid only inside step bodies.
- Step results should be JSON-serializable. Prefer maps, not records.
- For this repo's agent-service slice: let Nodus own policy assessment, planning, approval shaping, result contracts, and memory intent; let the host only hydrate external execution facts and enforce hard security boundaries.
- Default execution deadline is 200ms wall-clock. Raise it with `nodus run --time-limit N script.nd` when needed.

## Codex skill

A Codex skill for Nodus lives at `skills/nodus/` in the Nodus repo.

Install it by copying that folder to `$CODEX_HOME/skills/nodus` or `~/.codex/skills/nodus`.
Codex can then invoke `$nodus` for deep Nodus-specific guidance.

## Useful links

- Nodus on PyPI: https://pypi.org/project/nodus-lang/
- GitHub: https://github.com/Masterplanner25/Nodus
- Wiki: https://github.com/Masterplanner25/Nodus/wiki
