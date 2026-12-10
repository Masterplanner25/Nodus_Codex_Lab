# Contributing to Nodus Codex Lab

This is an evaluation project, not a package: nothing is released, so there is no changelog.

## Setup

Python 3.11 or newer.

```bash
git clone https://github.com/Masterplanner25/Nodus_Codex_Lab.git
cd Nodus_Codex_Lab
pip install -e ".[dev]" ruff==0.17.6
```

## Testing

```bash
python -m pytest -q
python -m nodus check workflows/repo_change_request_v1.nd
ruff check --select E4,E7,E9,F .
```

## Rules worth knowing first

- **Nodus reasons; the host enforces.** Sequencing, planning and result shapes belong in
  `workflows/`. A check that has to hold belongs in `src/`.
- **Nothing is written without an approval, and one approval writes once.** A way around that is
  a security bug ([SECURITY.md](SECURITY.md)).
- **Anything new a tenant can read needs the tenant in the query.**
- **Do not cap nodus-lang.** CI finds a release that breaks this.
- **Found a Nodus bug?** Reporting those upstream is what this project is for.

## Submitting changes

`master` is protected: every change, the maintainer's included, goes through a pull
request, and nothing merges until the `test` check passes on a branch up to date with
`master`.

1. Create a branch from `master` (or from a fork).
2. Add a test for any new behaviour.
3. Run everything above.
4. Open a pull request saying what changes and why.
