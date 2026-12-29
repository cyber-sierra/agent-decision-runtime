# Contributing

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
.venv/bin/mypy
.venv/bin/lint-imports
```

`lint-imports` enforces the package boundaries: `adr.adapters` imports only
`adr.core`, and `adr.core` imports nothing else from `adr`. Adding a harness must
never touch the core.

Every contract is a Pydantic model in `adr/core/`. Change one only together with
its round-trip test in `tests/core/`.

To release, bump the version in both `adr/__init__.py` and
`plugin/.claude-plugin/plugin.json`; a test checks that they match.
