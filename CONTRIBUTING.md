# Contributing

## Setup

```bash
uv sync --extra dev
uv tool install pre-commit==4.7.0
pre-commit install
```

`uv sync --extra dev` installs the project (editable) plus pytest, mypy and
ruff; plain `uv sync` removes them again. pre-commit is not in the dev extra:
`uv tool install` puts the version CI runs in uv's tool directory
(`uv tool dir --bin`). If uv warns that this directory is not on your `PATH`,
run `uv tool update-shell` and open a new shell before `pre-commit install`.
Install it as a tool rather than through `uvx`, because the git hook records
the interpreter it was installed with and `uv cache clean` deletes `uvx`
environments.
`pre-commit install` enables the formatting, Markdown/YAML lint, workflow lint,
checkov, gitleaks and EditorConfig hooks that run on every commit.

## Development

```bash
# Run locally
uv run ghaw-auditor scan --repo .

# Tests
uv run -m pytest
uv run -m pytest -k test_name

# Coverage
uv run -m pytest --cov --cov-report=html

# Lint & format
uv run ruff check .
uv run ruff format .

# Type check
uv run mypy .

# Every pre-commit hook over the whole tree
pre-commit run --all-files
```

## Code Style

- Python 3.11+ with type hints
- Max line length: 120 characters
- Follow PEP 8
- Use Pydantic for models
- Add docstrings to public functions

## Testing

- Write tests for new features
- Maintain 100% branch coverage (enforced: `--cov-branch --cov-fail-under=100`)
- Use pytest fixtures
- Mock external API calls

## Pull Requests

1. Fork and create a feature branch
2. Add tests
3. Ensure all checks pass
4. Update CHANGELOG.md
5. Submit PR with clear description

## Commit Messages

Follow [Conventional Commits](https://www.conventionalcommits.org/):
`<type>(<optional scope>): <description>`.

- `feat:` new feature
- `fix:` bug fix
- `docs:` documentation
- `test:` tests
- `refactor:` code refactoring
- `style:` formatting and whitespace only, no change in behavior
- `perf:` performance improvement
- `build:` build system
- `ci:` CI configuration
- `chore:` maintenance (tooling, dependency updates)

Mark a change to this project's own code that breaks users (CLI flags or exit
codes, policy keys, report format, public Python API) with `!` after the type,
or a `BREAKING CHANGE:` footer, so the release is versioned as a major bump.
Dependency updates are never marked breaking, whatever the dependency's own
version change.

## Questions?

Open an issue for discussion.
