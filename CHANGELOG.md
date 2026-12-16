# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- **`--policy-file` is now actually loaded.** It was validated for existence and
    then discarded, so every user-authored rule silently fell back to the built-in
    defaults. A path that does not exist, is not valid YAML, is not a mapping, or
    fails schema validation is now a hard error instead of a silent downgrade.
- **`permissions: write-all` / `read-all` are no longer erased.** Bare-string
    permissions were parsed into an empty `Permissions()`, making the most
    permissive setting in GitHub Actions indistinguishable from declaring none.
    They now expand across every scope.
- **Reusable workflow calls are subject to policy.** `require_pinned_actions`,
    `forbid_branch_refs`, `allowed_actions` and `denied_actions` filtered on
    `ActionType.GITHUB` only, so `org/repo/.github/workflows/x.yml@main` passed
    every check.
- **`min_permissions` is implemented.** It was documented as enforcing
    least-privilege and defaulted to `true`, but nothing read it.
- **Policy violations are no longer double-counted.** `WorkflowMeta.actions_used`
    already contains every job's actions; the validator also iterated jobs.
- **`--enforce` exits 1, not 2.** `typer.Exit` subclasses `RuntimeError`, so the
    blanket `except Exception` rewrote every deliberate exit to 2.
- **`diff --baseline` detects modified actions.** `diff_actions` hardcoded
    `unchanged` for every action present in both sides.
- **A missing baseline fails the run** instead of logging and reporting success.
- **The disk cache and HTTP client are closed.** Neither was ever closed outside
    tests, leaking an sqlite connection and a connection pool per run.
- **No more temp-file leak.** Remote manifests were written to
    `NamedTemporaryFile(delete=False)` and unlinked only on the success path; they
    are now parsed from memory.
- **Server errors are no longer reported as missing manifests.** The
    `action.yml` -> `action.yaml` fallback swallowed every exception; only a real
    404 now advances. `tenacity` uses `reraise=True` so callers see the original
    `httpx` error rather than an opaque `RetryError`.
- **Action allow/deny patterns are globs, not raw regexes.** A `.` in a pattern
    matched any character (silently widening an allowlist) and an unbalanced
    bracket crashed the validator.
- **SHA pin detection accepts uppercase hex and SHA-256** (64-char) object ids.
- **Scanning no longer descends into `.git`, `.venv`, `node_modules`** and
    similar, which both dominated scan time and reported vendored third-party
    `action.yml` files as belonging to the audited repository.
- **A job without `runs-on` is no longer recorded as `ubuntu-latest`**, and an
    action manifest with a null `runs:` block no longer raises `AttributeError`.
- **Unparseable files fail enforcement.** A workflow or local action that could
    not be parsed was logged and skipped, so `--enforce` judged only the files
    that parsed and exited 0. Such files are now listed, `--enforce` exits 1, and
    `validate` no longer prints "No policy violations found" while any exist.
- **Valid workflow syntax is accepted.** `${{ }}` expressions in
    `continue-on-error`, `timeout-minutes`, `strategy` and `env`, runner-group
    `runs-on` mappings, `host:container` port mappings and null env values raised
    `ValidationError`, which (with the skip above) exempted the workflow from policy.
    A plain date such as `2024-01-01` now loads as the string GitHub reads, not a
    `date` that failed every string field, and a tagged collection (`!!pairs`,
    `!!omap`, `!!set`) loads as the plain list or mapping GitHub reads.
- **One file can no longer abort the scan.** A `!!binary` value that is not
    UTF-8 failed report writing after every file had been parsed, so the run
    exited 2 and lost every other file's results. GitHub refuses the tag, and so
    does the parser now: the file is listed as unparsed. A recursive alias
    (`l: &l [*l]`) and an integer too long to write as text did the same; both
    are refused too. A `uses: ./dir` whose directory is a symlink loop or cannot
    be searched is recorded as unverified instead of ending the scan.
- **YAML aliases expand only as far as GitHub allows.** An alias loads as a
    shared object and is copied wherever the value is written out, so 841 bytes
    of `aN: &aN [*aPrev, *aPrev]` wrote a 1 GB `workflows.json` in 13 s. A
    document that expands past 50,000 nodes or 5,242,880 characters, the limits
    of GitHub's own workflow parser, is listed as unparsed.
- **Actions inside local composite actions are checked.** The action-level rules
    follow `uses: ./…` into composite actions, transitively; wrapping a denied or
    unpinned action in one bypassed every rule. A `uses: ./…` with no manifest
    in the checkout is recorded as unverified: a step can write one at run time,
    and skipping the reference left whatever it runs unchecked.
- **Allow/deny patterns match case-insensitively**, as GitHub resolves owner and
    repository names; `Evil/Action` slipped past `evil/*`.
- **`scan --enforce` without `--policy-file` enforces the default policy**, as
    `validate` does; it validated nothing and always exited 0.
- **Manifest parsing is thread-safe.** Resolver threads shared one ruamel `YAML`
    instance; concurrent parses failed or returned another manifest's inputs.
- **Baseline diffs report action and job changes:** each workflow's action
    references, and per job the permissions, runner, reusable-workflow call,
    container and service images. Swapping in an unpinned action or escalating a
    job's scopes read as "unchanged".
- **`validate` and `inventory` exit 1 for a missing `--repo`**, as documented.
- **Permission scopes `attestations`, `discussions` and `models` are kept**
    instead of being dropped as unrecognised.
- **The secrets inventory finds every reference form:** `||` fallbacks,
    `secrets['NAME']`, workflow-level `env`, and `toJSON(secrets)` (listed as `*`).
    An expression ends at the first `}}` outside a string literal, as GitHub
    reads it, so text in `${{ '}} ${{ secrets.X }}' }}` is not a reference.
- **`require_pinned_actions` covers `docker://` actions**, which must carry an
    `@sha256:` digest.
- **`--log-json` emits JSON**, one object per record; it printed plain text.
- **Resolved SHAs reach every occurrence** of an action, so "Used in Workflows"
    lists every workflow, not only the first.
- **Unresolved actions are reported** on the console, in `unresolved.json` and
    in the report, instead of disappearing from the inventory.
- **GitHub rate limits** are retried after `retry-after` / `x-ratelimit-reset`
    when that is at most 60 s away; a longer window fails at once instead of
    retrying early against a spent quota. Either way the action is reported as
    rate limited rather than as a token-permission error.
- **Baselines** are written atomically, record the package version and the
    checked-out commit (read from `.git`, no git process), and use UTC timestamps.
- **Strings from the scanned repository are escaped** before Rich renders them;
    a `[/x]` in a ref crashed `validate` and `inventory`.
- **Log records go to stderr**, so `inventory > file` holds only the inventory.
- **`--format-type` rejects unknown values, `--diff` requires `--baseline`, and
    `--concurrency` must be at least 1** (usage errors, exit 2) instead of a silent
    no-op or a traceback.
- **The disk cache never deserializes stored data.** diskcache unpickled cached
    rows (CVE-2025-69872, no fixed release); the cache is now a sqlite3 table of
    strings. A cache directory the auditor creates is owner-only; an existing
    `--cache-dir` keeps its permissions.
- Reusable-workflow call jobs are no longer counted as a runner with an empty
    label, and are rendered with the workflow they call.
- `report.md` and `report.diff.md` separate blocks with one blank line and end
    with a single newline; most sections were preceded by two blank lines
    (markdownlint MD012).
- Every link in `report.md` reaches the entry it names (markdownlint MD051): a
    job links to an action only when the action is in the inventory, "Used in
    Workflows" links to an anchor on the workflow's heading instead of a guessed
    slug, and two refs of one action no longer share an anchor.
- `report.md` opens with a markdownlint-configure-file comment naming the HTML
    it writes (`a`, `details`, `summary`, `b`), so markdownlint MD033 accepts
    those elements and still flags any other.
- Text copied from workflows, action manifests and error messages is written
    literally, on one line, in `report.md` and `report.diff.md`. A description
    with blank lines, tabs, a leading `#`, HTML or a bare URL no longer adds
    headings, lists or links (markdownlint MD009, MD010, MD012, MD022, MD025,
    MD032, MD033, MD034), and a changed value holding a backtick no longer
    breaks its code span (MD005, MD007, MD038).
- Blank values no longer leave a trailing space or an extra blank line in
    `report.md` (markdownlint MD009, MD012): a workflow without triggers shows
    `none`, a blank input description "No description", a blank action
    description is skipped, and a blank workflow name is linked by its path.
- No two sibling headings in `report.md` share their text (markdownlint
    MD024): workflow and action headings name the path or key, which replaces
    the separate **Path:** and **Key:** lines, and policy violations are list
    items instead of one heading each.
- A repository path reached through a symlink no longer makes every workflow
    fail to parse.

### Added

- `--exclude <glob>` on `scan` (repeatable). `Scanner` already supported
    exclusions but nothing could reach them from the CLI.
- `--exclude <glob>` on `validate` and `inventory`.
- `unresolved.json`, and Permissions / Containers subsections in the report's
    Analysis section.
- Resolved-action statistics in the analysis section (composite / docker /
    javascript counts, actions missing a description). `Analyzer.analyze_workflows`
    previously accepted the resolved manifests and discarded them.
- `LICENSE` file. The project declared MIT in metadata but shipped no terms.

### Changed

- **Breaking:** `PolicyValidator.validate(workflows, actions)` is now
    `validate(workflows)`. The second argument was never read.
- **Breaking:** `Policy.custom_rules` and the `PolicyRule` model are removed;
    nothing ever read them.
- Branch coverage is now measured (`--cov-branch`) and the floor is 100%
    (was 70%, line-only). Line coverage alone reported 100% while 18 branches
    were partial, which is how several of the defects above shipped green. Use
    `# pragma: no cover` for genuinely unreachable defensive code rather than
    lowering the floor.
- `Differ.diff_workflows` / `diff_actions`: the final `elif a and b` is now an
    `else`. The key comes from the union of both sides, so "in neither" cannot
    occur and the extra condition was an untestable branch.
- `GitHubClient`: the `elif 400 <= status_code < 600` log arm is now `else`.
    It is reached only from `raise_for_status`, so the code is 4xx/5xx by
    construction.
- Minimum dependency versions raised to the current releases: `typer>=0.29.0`,
    `httpx>=0.29.0`, `pydantic>=2.14.0`, `platformdirs>=4.14.0`,
    `tenacity>=9.2.0`; dev extras `pytest>=9.2.0`, `mypy>=2.4.0`,
    `ruff>=0.17.0`. Typer 0.29 validates parameters through Pydantic and prints
    typed metavars in `--help` (`<path>`, `<bool>`, `<list[str]>`).
- **Breaking:** without `--policy-file`, `scan` applies the default policy (its
    report now lists violations), and `--enforce` fails on any file that could
    not be parsed.
- **Breaking:** `GitHubClient` no longer accepts `base_url`; file content always
    came from raw.githubusercontent.com, so a custom API host would have sent its
    token to github.com.
- **Breaking:** model changes. `JobMeta.runs_on`, `timeout_minutes`,
    `continue_on_error`, `Strategy` fields, container/service `ports` and env
    mappings accept the wider types above; `Service` subclasses `Container`;
    `ActionManifest.actions_used` lists a composite's step references;
    `models.AuditReport` (unused) is removed; violations are typed as
    `models.Violation`; `PolicyValidator.validate` takes an optional mapping of
    local action manifests.
- README installs from this repository (`uvx --from
    git+https://github.com/ivuorinen/ghaw-auditor`): `ghaw-auditor` is not
    published on PyPI, so the bare name resolved to whoever registers it.
- `diskcache` is no longer a dependency; the cache directory now holds
    `cache.sqlite3` (files from earlier versions are ignored).
- Build requires `hatchling>=1.26.1`; the version is read from
    `ghaw_auditor/__init__.py`.
- Development setup is `uv sync --extra dev`. CI checks formatting, fails on a
    stale `uv.lock`, runs every pre-commit hook, and runs the self-audit with
    `--enforce`; pre-commit gains an EditorConfig hook and runs ruff from the lock.

## [1.0.0] - 2025-10-02

### Added

- Initial release
- Full workflow and action scanning
- GitHub API integration with caching and retries
- Action reference resolution (local, GitHub, Docker)
- Monorepo action support (owner/repo/path@ref)
- Diff mode with baseline comparison
- Policy validation with enforcement
- JSON and Markdown report generation
- Comprehensive metadata extraction: triggers, permissions, concurrency; jobs,
    steps, actions used; secrets, environment variables; containers, services,
    strategies
- `scan`, `inventory`, and `validate` commands
- uv-based dependency management
- Disk caching with configurable TTL
- Parallel API calls with configurable concurrency
- Reusable workflow detection and contract parsing
- Support for empty workflow_call declarations
- Robust error handling for malformed YAML

### Technical

- Python 3.11+ with type hints
- Pydantic v2 models
- ruamel.yaml parser
- httpx client with tenacity retries
- Rich console output
- Typer CLI framework
- diskcache for persistent caching
- Test coverage with pytest
