# GitHub Actions & Workflows Auditor

A Python CLI tool for analyzing, auditing, and tracking
GitHub Actions workflows and actions.

## Features

- **Comprehensive Scanning**: Discovers workflows (`.github/workflows/*.yml`)
    and action manifests (`action.yml`)
- **Action Resolution**: Resolves GitHub action references to specific SHAs
    via GitHub API
- **Monorepo Support**: Handles monorepo actions like `owner/repo/path@ref`
- **Policy Validation**: Enforces security and best practice policies
- **Diff Mode**: Compare current state against baselines to track changes
    over time
- **Multiple Output Formats**: JSON and Markdown reports
- **Fast & Cached**: Uses `uv` for dependency management and disk caching
    for API responses
- **Rich Analysis**: Extracts triggers, permissions, secrets, runners,
    containers, services, and more

## Usage (Recommended)

Run directly from this repository with `uvx`, without installation:

```bash
alias ghaw-auditor='uvx --from git+https://github.com/ivuorinen/ghaw-auditor ghaw-auditor'
```

> **Why `--from`:** `ghaw-auditor` is not published on PyPI. A bare
> `uvx ghaw-auditor` or `pip install ghaw-auditor` resolves the name from
> PyPI, where anyone could register it. Always install from this repository,
> and in CI pin the source to a commit SHA, as you would an action.

The examples below use that alias:

```bash
# Scan current directory
ghaw-auditor scan

# Scan specific repository
ghaw-auditor scan --repo /path/to/repo

# With GitHub token for better rate limits
GITHUB_TOKEN=ghp_xxx ghaw-auditor scan --repo /path/to/repo

# List unique actions
ghaw-auditor inventory --repo /path/to/repo

# Validate against policy
ghaw-auditor validate --policy-file policy.yml --enforce
```

> **Note:** `uvx` runs the tool directly without installation.
> For frequent use or CI pipelines, see
> [Installation](#installation-optional) below.

## Installation (Optional)

### Using uv (recommended)

```bash
# Install uv if you don't have it
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install the CLI from this repository
uv tool install git+https://github.com/ivuorinen/ghaw-auditor
```

### From a clone

```bash
git clone https://github.com/ivuorinen/ghaw-auditor.git
cd ghaw-auditor
uv sync --extra dev
uv run ghaw-auditor --help
```

### Using pipx

```bash
pipx install git+https://github.com/ivuorinen/ghaw-auditor
```

> **When to install:** Install locally if you use the tool frequently,
> need it in CI pipelines, or want faster execution (no download on each run).

## Commands

> **Note:** Examples use the `ghaw-auditor` alias defined in
> [Usage](#usage-recommended), or the installed command.

### `scan` - Full Analysis

Analyzes workflows, resolves actions, generates reports.

```bash
# Basic scan
ghaw-auditor scan --repo .

# Full scan with all options
ghaw-auditor scan \
    --repo . \
    --output .audit \
    --format-type all \
    --token $GITHUB_TOKEN \
    --concurrency 8 \
    --write-baseline

# Offline mode (no API calls)
ghaw-auditor scan --offline --format-type md
```

**Options:**

- `--repo <path>` - Repository path (default: `.`)
- `--token <str>` - GitHub token (env: `GITHUB_TOKEN`)
- `--output <dir>` - Output directory (default: `.ghaw-auditor`)
- `--format-type <json|md|all>` - Output format (default: `all`); any other
    value is a usage error
- `--cache-dir <dir>` - Cache directory
- `--offline` - Skip API resolution
- `--concurrency <int>` - API concurrency (default: 4, minimum 1)
- `--exclude <glob>` - Exclude paths from scanning (repeatable)
- `--policy-file <file>` - Policy file path (YAML; see Policy Configuration);
    without it the default policy applies
- `--enforce` - Exit 1 when any `error`-severity violation is found, or when
    any workflow or local action could not be parsed or verified
- `--diff`, `--baseline <dir>` - Compare against a baseline (see Diff Mode);
    `--diff` requires `--baseline`
- `--write-baseline` - Save the scan as a baseline
- `--verbose`, `--quiet`, `--log-json` - Logging levels and format; log
    records go to stderr (`--log-json`: one JSON object per line)

### `inventory` - List Actions

Print deduplicated action inventory.

```bash
ghaw-auditor inventory --repo /path/to/repo

# Output:
# Unique Actions: 15
#   • actions/checkout@08c6903cd8c0fde910a37f88322edcfb5dd907a8
#   • actions/setup-go@44694675825211faa026b3c33043df3e48a5fa00
#   ...
```

**Options:** `--repo <path>`, `--exclude <glob>` (repeatable), `--verbose`.

### `validate` - Policy Validation

Validate workflows against policies.

```bash
# Validate with default policy
ghaw-auditor validate --repo .

# Validate with custom policy
ghaw-auditor validate --policy-file policy.yml --enforce
```

**Options:**

- `--repo <path>` - Repository path (default: `.`)
- `--policy-file <file>` - Policy file path (YAML; see Policy Configuration)
- `--enforce` - Exit 1 when any `error`-severity violation is found, or when
    any workflow or local action could not be parsed or verified
- `--exclude <glob>` - Exclude paths from scanning (repeatable)
- `--verbose` - Verbose output

**Exit codes:**

| Code | Meaning |
| --- | --- |
| 0 | Completed; no enforced violations |
| 1 | Policy enforcement failed, repository not found, or baseline missing |
| 2 | Unexpected error, or invalid command-line usage |

## Diff Mode

Track changes over time by comparing against baselines.

```bash
# Create initial baseline
ghaw-auditor scan --write-baseline --output .audit

# Later, compare against baseline (--diff requires --baseline)
ghaw-auditor scan --output .audit --diff --baseline .audit/baseline

# Output: .audit/diff/report.diff.md
```

**Baseline contents:**

- `baseline/actions.json` - Action inventory snapshot
- `baseline/workflows.json` - Workflow metadata snapshot
- `baseline/meta.json` - Auditor version, commit SHA, timestamp

**Diff reports show:**

- Added/removed/modified workflows
- Added/removed/modified actions
- Per workflow: changes to triggers, permissions, concurrency, secrets and the
    actions it uses (`owner/repo@ref` as written)
- Per job: changes to permissions, runner, reusable-workflow call, container
    and service images, including jobs that were added or removed

## Output

The tool generates structured reports in the output directory:

### JSON Files

- **`actions.json`** - Deduplicated action inventory with manifests
- **`workflows.json`** - Complete workflow metadata
- **`violations.json`** - Policy violations
- **`unresolved.json`** - Actions an online scan could not resolve, with the
    reason (empty offline)

### Markdown Report

**`report.md`** includes:

- Summary (workflow count, action count, violations)
- Analysis (triggers, runners, resolved-action statistics, permissions,
    containers, secrets)
- Per-workflow details (jobs, actions used, configuration)
- Action inventory with inputs
- Unresolved actions, when any
- Policy violations

Files the scan could not parse are listed on the console; they are not
checked, and `--enforce` fails when any exist.

### Example Output

```text
.ghaw-auditor/
├── actions.json
├── workflows.json
├── violations.json
├── unresolved.json
├── report.md
├── baseline/
│   ├── actions.json
│   ├── workflows.json
│   └── meta.json
└── diff/
    └── report.diff.md
```

## Policy Configuration

Create `policy.yml` to enforce policies:

```yaml
require_pinned_actions: true      # Actions must use SHA refs
forbid_branch_refs: true          # Forbid branch refs (main, master, etc.)
require_concurrency_on_pr: true   # PR workflows must have concurrency

allowed_actions:                  # Whitelist
    - actions/*
    - github/*
    - docker/*

denied_actions:                   # Blacklist
    - dangerous/action

min_permissions: true             # Enforce least-privilege
```

**Policy rules:**

- `min_permissions` - Flag `write-all` (error) and workflows that declare no
    permissions at all (warning, since the token inherits the repository default)
- `require_pinned_actions` - Actions must be pinned to a full SHA (40-char
    SHA-1 or 64-char SHA-256, either case). Applies to reusable workflow calls
    too. `docker://` actions must be pinned to a digest (`@sha256:<64 hex>`)
- `forbid_branch_refs` - Forbid branch references (main, master, develop, dev).
    Applies to reusable workflow calls too
- `allowed_actions` - Whitelist of allowed actions (glob patterns: `*`, `?`, `[seq]`)
- `denied_actions` - Blacklist of forbidden actions (same glob syntax)
- `require_concurrency_on_pr` - PR workflows must set concurrency groups

The four action-level rules — `require_pinned_actions`, `forbid_branch_refs`,
`allowed_actions` and `denied_actions` — apply to `owner/repo@ref` actions,
`owner/repo/.github/workflows/wf.yml@ref` reusable workflow calls, and the
actions run by local composite actions a workflow uses (`uses: ./…`, followed
transitively; violations name the composite as `(via ./path)`). A `uses: ./…`
with no `action.yml` or `action.yaml` in the checkout cannot be followed, so it
counts as unverified. That includes an action an earlier step writes, or checks
out from another repository, at run time. Allow and deny patterns match
case-insensitively, because GitHub resolves owner and repository names
case-insensitively. `min_permissions` and `require_concurrency_on_pr` are
workflow-level rules and have no per-action form.

Without `--policy-file`, both `validate` and `scan` apply the built-in defaults:
`min_permissions` and `require_pinned_actions` on, `forbid_branch_refs` and
`require_concurrency_on_pr` off, and no allowed or denied actions. Pass
`--policy-file` to apply a policy such as the example above.

**Enforcement:**

```bash
# Warn on violations
ghaw-auditor validate --policy-file policy.yml

# Fail CI on violations, or on any workflow or local action that cannot be parsed or verified
ghaw-auditor validate --policy-file policy.yml --enforce
# Exit code: 0 (pass), 1 (violations or unverifiable files), 2 (error)
```

## Extracted Metadata

### Workflows

- Name, path, triggers (push, PR, schedule, etc.)
- Permissions (workflow & job-level)
- Concurrency groups
- Environment variables
- Reusable workflow contracts (inputs, outputs, secrets)

### Jobs

- Runner (`runs-on`)
- Dependencies (`needs`)
- Conditions (`if`)
- Timeouts
- Container & service configurations
- Matrix strategies
- Actions used per job

### Actions

- Type (GitHub, local, Docker)
- Resolved SHAs for GitHub actions
- Input/output definitions
- Runtime (composite, Docker, Node.js)
- Monorepo path support

### Security

- Secrets used: every `secrets.NAME` or `secrets['NAME']` inside any
    `${{ … }}` expression, including workflow-level `env`; `*` marks
    `toJSON(secrets)`, which exposes all secrets
- Permissions (contents, packages, issues, etc.)
- Service containers (databases, caches)
- External actions (owner/repo resolution)

## Architecture

**Layers:**

- `cli` - Typer-based CLI interface
- `scanner` - File discovery
- `parser` - YAML parsing (ruamel.yaml)
- `resolver` - GitHub API integration
- `analyzer` - Pattern extraction
- `policy` - Policy validation
- `renderer` - JSON/Markdown reports
- `differ` - Baseline comparison
- `markdown` - Escaping for text the reports copy from repositories
- `cache` - Disk cache (sqlite3, text values only)
- `github_client` - HTTP client with retries

**Models (Pydantic):**

- `ActionRef`, `ActionManifest`
- `WorkflowMeta`, `JobMeta`
- `Permissions`, `Strategy`, `Container`, `Service`
- `Policy`, `Baseline`, `DiffEntry`

## Development

```bash
# Install dependencies (the dev extra carries pytest, mypy and ruff)
uv sync --extra dev

# Run locally
uv run ghaw-auditor scan --repo .

# Run tests
uv run -m pytest

# Lint
uv run ruff check .

# Format
uv run ruff format .

# Type check
uv run mypy .

# Coverage
uv run -m pytest --cov --cov-report=html
```

## CI Integration

### GitHub Actions

Pin the tool to a commit of this repository, the same way you pin actions
(replace `<commit-sha>` with a full SHA):

```yaml
-   name: Audit GitHub Actions
    env:
        GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
        GHAW_AUDITOR: git+https://github.com/ivuorinen/ghaw-auditor@<commit-sha>
    run: |
        uvx --from "$GHAW_AUDITOR" ghaw-auditor scan --output audit-results
        uvx --from "$GHAW_AUDITOR" ghaw-auditor validate --policy-file policy.yml --enforce

-   name: Upload Audit Results
    uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9 # v7.0.2
    with:
        name: audit-results
        path: audit-results/
```

> **Alternative:** For faster CI runs, install once:
> `uv tool install "git+https://github.com/ivuorinen/ghaw-auditor@<commit-sha>"`
> then use `ghaw-auditor` directly.

### Baseline Tracking

```yaml
-   name: Compare Against Baseline
    env:
        GHAW_AUDITOR: git+https://github.com/ivuorinen/ghaw-auditor@<commit-sha>
    run: |
        uvx --from "$GHAW_AUDITOR" ghaw-auditor scan --output .audit --diff --baseline .audit/baseline
        cat .audit/diff/report.diff.md >> $GITHUB_STEP_SUMMARY
```

## Examples

### Analyze a Repository

```bash
ghaw-auditor scan --repo ~/projects/myrepo
```

Output:

```text
Scanning repository...
Found 7 workflows and 2 actions
Parsing workflows...
Found 15 unique action references
Resolving actions...
Analyzing workflows...
Generating reports...
✓ Audit complete! Reports in .ghaw-auditor
```

### Track Changes Over Time

```bash
# Day 1: Create baseline
ghaw-auditor scan --write-baseline

# Day 7: Check for changes
ghaw-auditor scan --diff --baseline .ghaw-auditor/baseline

# View diff
cat .ghaw-auditor/diff/report.diff.md
```

### Validate Security Policies

```bash
# Check for unpinned actions
ghaw-auditor validate --enforce

# Output:
# ERROR .github/workflows/ci.yml: Action actions/checkout
# is not pinned to SHA: v4
# Policy enforcement failed: 1 errors
```

### Generate Inventory

```bash
ghaw-auditor inventory --repo . > actions-inventory.txt
```

## Performance

- **Parallel API calls** - Configurable concurrency (default: 4)
- **Disk caching** - API responses cached with TTL
- **Fast parsing** - Efficient YAML parsing with ruamel.yaml
- **Target**: 100+ workflows in < 60 seconds (with warm cache)

## Configuration

Optional `auditor.yaml` in repo root:

```yaml
exclude_paths:
    - "**/node_modules/**"
    - "**/vendor/**"

cache:
    dir: ~/.cache/ghaw-auditor
    ttl: 3600  # 1 hour

policies:
    require_pinned_actions: true
    forbid_branch_refs: true
```

## Troubleshooting

### Rate Limiting

```bash
# Set GitHub token for higher rate limits
export GITHUB_TOKEN=ghp_xxx
ghaw-auditor scan
```

### Large Repositories

```bash
# Increase concurrency
ghaw-auditor scan --concurrency 10

# Use offline mode for local analysis
ghaw-auditor scan --offline
```

### Debugging

```bash
# Verbose output
ghaw-auditor scan --verbose

# JSON logging for CI
ghaw-auditor scan --log-json
```

## License

MIT

## Contributing

Contributions welcome! Please ensure:

- Tests pass: `uv run -m pytest`
- Code formatted: `uv run ruff format .`
- Linting clean: `uv run ruff check .`
- Type hints valid: `uv run mypy .`
- Coverage: 100% branch (enforced by `pytest`)
