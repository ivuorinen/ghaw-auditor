"""CLI interface for GitHub Actions & Workflows Auditor."""

from __future__ import annotations

import json
import logging
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

import typer
from pydantic import ValidationError
from rich.console import Console
from rich.logging import RichHandler
from rich.markup import escape
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from ghaw_auditor import __version__
from ghaw_auditor.differ import Differ
from ghaw_auditor.factory import AuditServiceFactory
from ghaw_auditor.models import ActionType, Policy, Violation
from ghaw_auditor.policy import SHA_RE
from ghaw_auditor.renderer import Renderer
from ghaw_auditor.services import DiffService, ScanResult

app = typer.Typer(
    name="ghaw-auditor",
    help="GitHub Actions & Workflows Auditor - analyze and audit GitHub Actions ecosystem",
)
# Results go to stdout; diagnostics (log records) go to stderr, so redirecting a
# command's output (`inventory > file`) captures only the result.
console = Console()
log_console = Console(stderr=True)

# Every value interpolated into console markup that comes from the scanned
# repository (paths, refs, keys, messages) goes through rich.markup.escape: a
# `[/x]` in a ref raised MarkupError and `[conceal]` hid output.

# References the resolver fetches no action manifest for: a docker image has
# none, and a reusable workflow call names a workflow, not an action.
_NO_MANIFEST_TYPES = frozenset({ActionType.DOCKER, ActionType.REUSABLE_WORKFLOW})


class FormatType(StrEnum):
    """Report formats `scan` can write."""

    JSON = "json"
    MD = "md"
    ALL = "all"


class _JsonFormatter(logging.Formatter):
    """One JSON object per record, so CI log collectors can parse `--log-json` output."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialise the record's time, level, logger, message and any traceback."""
        entry: dict[str, Any] = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            entry["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(entry)


def setup_logging(verbose: bool = False, quiet: bool = False, log_json: bool = False) -> None:
    """Configure logging on stderr.

    ``force=True`` replaces any handler a previous call installed, so the
    requested format always takes effect (basicConfig is otherwise a no-op
    after the first call in a process).
    """
    if quiet:
        level = logging.ERROR
    elif verbose:
        level = logging.DEBUG
    else:
        level = logging.INFO

    if log_json:
        handler: logging.Handler = logging.StreamHandler()
        handler.setFormatter(_JsonFormatter())
    else:
        handler = RichHandler(console=log_console, rich_tracebacks=True)
    logging.basicConfig(level=level, format="%(message)s", handlers=[handler], force=True)


def _resolve_repo(repo: str) -> Path:
    """Resolve --repo and exit 1 when it does not exist (the documented exit code).

    Without this, a mistyped path scanned nothing and `validate --enforce`
    reported success.
    """
    repo_path = Path(repo).resolve()
    if not repo_path.exists():
        console.print(f"[red]Repository not found: {escape(str(repo_path))}[/red]")
        raise typer.Exit(1)
    return repo_path


def _read_git_head(repo: Path) -> str | None:
    """Return the checked-out commit SHA of repo, or None when it cannot be read.

    Reads `.git/HEAD`, the ref file and `packed-refs` directly instead of
    running git: git honours repository-local config, so running it inside a
    repository under audit would let that repository execute commands. Handles
    a normal checkout and a detached HEAD; a `.git` file (worktree, submodule)
    returns None. So does metadata that cannot be read or is not UTF-8: the SHA
    is optional, and a `UnicodeDecodeError` from a stray byte used to escape
    and stop `scan --write-baseline` with exit 2 before the baseline was written.

    `.git` belongs to the repository under audit, and git did not necessarily
    write it (an unpacked archive). The ref was joined onto `.git` unchecked,
    so `ref: /etc/passwd` or `ref: ../../x` read that file into the baseline's
    `commit_sha`. Only a ref under `refs/` with no `..` is read, the way git
    itself only points HEAD under `refs/`, and only a full object id is
    returned, so a symlinked ref file still cannot put other text there.
    """
    git_dir = repo / ".git"
    head = git_dir / "HEAD"
    if not head.is_file():
        return None
    try:
        value = head.read_text(encoding="utf-8").strip()
        if not value.startswith("ref:"):
            return _object_id(value)
        ref = value.split(":", 1)[1].strip()
        if not ref.startswith("refs/") or ".." in PurePosixPath(ref).parts:
            return None
        ref_file = git_dir / ref
        if ref_file.is_file():
            return _object_id(ref_file.read_text(encoding="utf-8").strip())
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                sha, _, name = line.partition(" ")
                if name == ref:
                    return _object_id(sha)
    except (OSError, UnicodeError):
        return None
    return None


def _object_id(value: str) -> str | None:
    """Value when it is a full SHA-1 or SHA-256 object id, else None.

    What _read_git_head returns is recorded in the baseline, so anything but
    an object id, whatever file it came from, is dropped.
    """
    return value if SHA_RE.match(value) else None


def _load_policy(policy_file: Path | None) -> Policy | None:
    """Load a policy file into a Policy model.

    A path that was explicitly given but cannot be read is a hard error: silently
    falling back to the default policy would enforce rules the user never wrote
    while reporting success.
    """
    if policy_file is None:
        return None

    if not policy_file.exists():
        raise typer.BadParameter(f"Policy file not found: {policy_file}")

    yaml = YAML(typ="safe")
    try:
        with open(policy_file, encoding="utf-8") as f:
            data = yaml.load(f) or {}
    except YAMLError as e:
        raise typer.BadParameter(f"Invalid YAML in policy file {policy_file}: {e}") from e
    except (OSError, UnicodeError) as e:
        # A directory, a permissions problem or non-UTF-8 bytes. Without this,
        # scan reports a generic "Scan failed" and validate raises uncaught.
        raise typer.BadParameter(f"Cannot read policy file {policy_file}: {e}") from e

    if not isinstance(data, dict):
        raise typer.BadParameter(f"Policy file {policy_file} must contain a YAML mapping")

    try:
        return Policy.model_validate(data)
    except ValidationError as e:
        raise typer.BadParameter(f"Invalid policy in {policy_file}: {e}") from e


def _render_reports(renderer: Renderer, result: ScanResult, format_type: FormatType) -> None:
    """Render reports based on format type."""
    console.print("[cyan]Generating reports...[/cyan]")
    if format_type in (FormatType.JSON, FormatType.ALL):
        renderer.render_json(result.workflows, result.actions, result.violations, result.unresolved_actions)
    if format_type in (FormatType.MD, FormatType.ALL):
        renderer.render_markdown(
            result.workflows, result.actions, result.violations, result.analysis, result.unresolved_actions
        )


def _handle_diff_mode(
    result: ScanResult,
    baseline: Path,
    output: Path,
) -> None:
    """Handle diff mode comparison."""
    console.print("[cyan]Running diff...[/cyan]")
    diff_service = DiffService(Differ(baseline))
    try:
        workflow_diffs, action_diffs = diff_service.compare(result.workflows, result.actions)

        diff_dir = output / "diff"
        diff_dir.mkdir(exist_ok=True)
        diff_service.differ.render_diff_markdown(workflow_diffs, action_diffs, diff_dir / "report.diff.md")
        console.print(f"[green]Diff report written to {escape(str(diff_dir / 'report.diff.md'))}[/green]")
    except FileNotFoundError as e:
        # An explicitly requested diff that cannot run is a failure. Logging and
        # continuing would report success for a comparison that never happened.
        console.print(f"[red]Baseline not found: {escape(str(e))}[/red]")
        raise typer.Exit(1) from e


def _write_baseline(result: ScanResult, baseline_path: Path, commit_sha: str | None = None) -> None:
    """Write baseline snapshot."""
    differ = Differ(baseline_path)
    differ.save_baseline(result.workflows, result.actions, commit_sha)
    console.print(f"[green]Baseline saved to {escape(str(baseline_path))}[/green]")


def _report_parse_errors(parse_errors: dict[str, str]) -> None:
    """List files the run could not parse, so a partial result never reads as complete."""
    if not parse_errors:
        return
    console.print(f"[yellow]Could not parse {len(parse_errors)} file(s); they were not checked:[/yellow]")
    for path, reason in sorted(parse_errors.items()):
        console.print(f"  [yellow]•[/yellow] {escape(path)}: {escape(reason)}")


def _print_scan_summary(result: ScanResult, offline: bool) -> None:
    """Print counts, resolution coverage, violations and unparsed files for a scan.

    "Resolved" counts the references whose manifest is in the inventory, out of
    those that have one to fetch. It used to be every reference minus the
    failures, so a docker image or a reusable workflow call, which the resolver
    never fetches a manifest for and records no failure against, read as
    resolved: one reusable workflow call printed "Resolved 1 of 1".
    """
    console.print(f"Found {result.workflow_count} workflows and {result.action_count} actions")
    console.print(f"Found {result.unique_action_count} unique action references")
    if not offline:
        refs = result.unique_actions.values()
        resolvable = [ref for ref in refs if ref.type not in _NO_MANIFEST_TYPES]
        resolved = sum(1 for ref in resolvable if ref.canonical_key() in result.actions)
        console.print(f"Resolved {resolved} of {len(resolvable)} unique actions")
        if skipped := len(refs) - len(resolvable):
            console.print(f"Skipped {skipped} docker or reusable workflow references (no action manifest to fetch)")
        for key, reason in sorted(result.unresolved_actions.items()):
            console.print(f"  [yellow]unresolved[/yellow] {escape(key)}: {escape(reason)}")

    if result.violations:
        console.print(f"Found {len(result.violations)} policy violations")
    _report_parse_errors(result.parse_errors)


def _enforce_policy(violations: list[Violation], parse_errors: dict[str, str] | None = None) -> None:
    """Exit 1 on error-severity violations or on any file that could not be verified.

    An unparsed workflow or local action is treated as a failure, not skipped:
    passing enforcement on the files that happened to parse would let any
    unreadable workflow escape every rule.
    """
    if parse_errors:
        console.print(f"[red]Policy enforcement failed: {len(parse_errors)} file(s) could not be verified[/red]")
        raise typer.Exit(1)
    error_violations = [v for v in violations if v["severity"] == "error"]
    if error_violations:
        console.print(f"[red]Policy enforcement failed: {len(error_violations)} errors[/red]")
        raise typer.Exit(1)


@app.command()
def scan(
    repo: str = typer.Option(".", help="Repository path"),
    token: str | None = typer.Option(None, help="GitHub token", envvar="GITHUB_TOKEN"),
    output: Path = typer.Option(".ghaw-auditor", help="Output directory"),
    format_type: FormatType = typer.Option(FormatType.ALL, help="Output format"),
    cache_dir: Path | None = typer.Option(None, help="Cache directory"),
    offline: bool = typer.Option(False, help="Offline mode (no API calls)"),
    concurrency: int = typer.Option(4, min=1, help="Concurrency for API calls"),
    enforce: bool = typer.Option(False, help="Enforce policy (exit non-zero on violations)"),
    policy_file: Path | None = typer.Option(None, help="Policy file path"),
    exclude: list[str] = typer.Option(  # noqa: B006
        [], "--exclude", help="Glob pattern to exclude from scanning (repeatable)"
    ),
    diff: bool = typer.Option(False, help="Run in diff mode (requires --baseline)"),
    baseline: Path | None = typer.Option(None, help="Baseline path for diff"),
    write_baseline: bool = typer.Option(False, help="Write baseline after scan"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Verbose output"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="Quiet output"),
    log_json: bool = typer.Option(False, help="JSON logging"),
) -> None:
    """Scan repository for GitHub Actions and workflows."""
    setup_logging(verbose, quiet, log_json)
    logger = logging.getLogger(__name__)

    if diff and baseline is None:
        # An explicitly requested diff that cannot run must not end in success.
        raise typer.BadParameter("--diff requires --baseline")

    try:
        repo_path = _resolve_repo(repo)

        # Load policy if specified
        policy = _load_policy(policy_file)

        # Create service via factory. The `with` gives the service ownership of
        # the disk cache and HTTP pool it opened, so both are closed on exit.
        with AuditServiceFactory.create(
            repo_path=repo_path,
            token=token,
            offline=offline,
            cache_dir=cache_dir,
            concurrency=concurrency,
            policy=policy,
            exclude_patterns=exclude,
        ) as service:
            # Execute scan
            console.print("[cyan]Scanning repository...[/cyan]")
            result = service.scan(offline=offline)

            _print_scan_summary(result, offline)

            # Render reports
            renderer = Renderer(output)
            _render_reports(renderer, result, format_type)

            # Handle diff mode
            if diff and baseline:
                _handle_diff_mode(result, baseline, output)

            # Write baseline
            if write_baseline:
                baseline_path = baseline or (output / "baseline")
                _write_baseline(result, baseline_path, _read_git_head(repo_path))

        # Enforce policy before declaring success, so an enforced failure never
        # prints the success banner.
        if enforce:
            _enforce_policy(result.violations, result.parse_errors)

        console.print(f"[green]✓ Audit complete! Reports in {escape(str(output))}[/green]")

    except typer.Exit:
        # Deliberate exits (bad repo path, policy enforcement, missing baseline)
        # carry meaningful codes. typer.Exit subclasses RuntimeError, so without
        # this passthrough the handler below would rewrite every one of them to 2.
        raise
    except typer.BadParameter:
        raise
    except Exception as e:
        logger.exception(f"Scan failed: {e}")
        raise typer.Exit(2) from None


@app.command()
def inventory(
    repo: str = typer.Option(".", help="Repository path"),
    exclude: list[str] = typer.Option(  # noqa: B006
        [], "--exclude", help="Glob pattern to exclude from scanning (repeatable)"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Print deduplicated action inventory."""
    setup_logging(verbose)

    repo_path = _resolve_repo(repo)
    with AuditServiceFactory.create(repo_path=repo_path, offline=True, exclude_patterns=exclude) as service:
        result = service.scan(offline=True)

    _report_parse_errors(result.parse_errors)
    console.print(f"\n[cyan]Unique Actions: {len(result.unique_actions)}[/cyan]\n")
    for key in sorted(result.unique_actions):
        console.print(f"  • {escape(key)}")


@app.command()
def validate(
    repo: str = typer.Option(".", help="Repository path"),
    policy_file: Path | None = typer.Option(None, help="Policy file"),
    enforce: bool = typer.Option(False, help="Exit non-zero on violations"),
    exclude: list[str] = typer.Option(  # noqa: B006
        [], "--exclude", help="Glob pattern to exclude from scanning (repeatable)"
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
) -> None:
    """Validate workflows against policy."""
    setup_logging(verbose)

    repo_path = _resolve_repo(repo)
    # An explicit --policy-file is honoured; with none given, fall back to the
    # documented defaults.
    policy = _load_policy(policy_file) or Policy()

    with AuditServiceFactory.create(
        repo_path=repo_path, offline=True, policy=policy, exclude_patterns=exclude
    ) as service:
        result = service.scan(offline=True)

    violations = result.violations
    if violations:
        console.print(f"\n[yellow]Found {len(violations)} policy violations:[/yellow]\n")
        for v in violations:
            severity = v["severity"].upper()
            color = "red" if severity == "ERROR" else "yellow"
            console.print(f"[{color}]{severity}[/{color}] {escape(v['workflow'])}: {escape(v['message'])}")
    _report_parse_errors(result.parse_errors)

    if enforce:
        _enforce_policy(violations, result.parse_errors)

    if not violations and not result.parse_errors:
        console.print("[green]✓ No policy violations found[/green]")


@app.command()
def version() -> None:
    """Show version information."""
    console.print(f"ghaw-auditor version {__version__}")


if __name__ == "__main__":  # pragma: no cover
    app()
