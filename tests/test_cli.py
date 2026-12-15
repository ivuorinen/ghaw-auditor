"""Integration tests for CLI commands."""

import json
import logging
import re
import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from typer.testing import CliRunner

from ghaw_auditor.cli import _JsonFormatter, app, setup_logging

runner = CliRunner()


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m|\x1b\]8;[^\x1b]*\x1b\\")


def _flat(output: str) -> str:
    """Collapse Rich styling, panel borders and line wraps so assertions see one line.

    Rich wraps output at the terminal width (80 under CliRunner), draws error
    panels with box characters, and highlights numbers and brackets with ANSI
    codes, so a phrase can be split across lines or interrupted by escapes;
    assertions compare against this plain form instead.
    """
    plain = _ANSI_RE.sub("", output)
    return " ".join(re.sub(r"[│╭╮╰╯─]", " ", plain).split())


def _write_repo(root: Path, files: dict[str, str]) -> Path:
    """Create the given files (relative path -> content) under root."""
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    return root


_READ_ONLY = "on: push\npermissions: {contents: read}\n"


def test_scan_command_basic(tmp_path: Path) -> None:
    """Test basic scan command."""
    output_dir = tmp_path / "output"

    result = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--output", str(output_dir), "--offline"])

    assert result.exit_code == 0
    assert "Scanning repository" in result.stdout


def test_scan_command_with_token(tmp_path: Path) -> None:
    """Test scan with GitHub token."""

    result = runner.invoke(
        app,
        ["scan", "--repo", str(tmp_path), "--token", "test_token", "--offline"],
    )

    assert result.exit_code == 0


def test_inventory_command(tmp_path: Path) -> None:
    """Test inventory command."""

    result = runner.invoke(app, ["inventory", "--repo", str(tmp_path)])

    assert result.exit_code == 0
    assert "Unique Actions" in result.stdout


def test_validate_command(tmp_path: Path) -> None:
    """Test validate command."""

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path)])

    assert result.exit_code == 0


def test_version_command() -> None:
    """Test version command."""
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert "ghaw-auditor version" in result.stdout


def test_scan_command_verbose(tmp_path: Path) -> None:
    """Test scan with verbose flag."""

    result = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--verbose", "--offline"])

    assert result.exit_code == 0


def test_scan_command_quiet(tmp_path: Path) -> None:
    """Test scan with quiet flag."""

    result = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--quiet", "--offline"])

    assert result.exit_code == 0


def test_scan_command_nonexistent_repo() -> None:
    """Test scan with nonexistent repository."""
    result = runner.invoke(app, ["scan", "--repo", "/nonexistent/path"])

    assert result.exit_code in (1, 2)  # Either repo not found or other error
    assert "Repository not found" in result.stdout or result.exit_code == 2


def test_scan_command_with_log_json(tmp_path: Path) -> None:
    """Test scan with JSON logging."""

    result = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--log-json", "--offline"])

    assert result.exit_code == 0


def test_scan_command_with_policy_file(tmp_path: Path) -> None:
    """Test scan with policy file."""
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true")

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--policy-file",
            str(policy_file),
            "--offline",
        ],
    )

    assert result.exit_code == 0


def test_scan_command_with_violations(tmp_path: Path) -> None:
    """Test scan with policy violations."""
    # Create workflow with unpinned action
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@main
"""
    )

    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true")

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--policy-file",
            str(policy_file),
            "--offline",
        ],
    )

    assert result.exit_code == 0
    assert "policy violations" in result.stdout


def test_scan_command_with_enforcement(tmp_path: Path) -> None:
    """Test scan with policy enforcement."""
    # Create workflow with unpinned action
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@main
"""
    )

    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true")

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--policy-file",
            str(policy_file),
            "--enforce",
            "--offline",
        ],
    )

    # Should exit with error due to violations
    assert result.exit_code in (1, 2)  # Exit code 1 from policy, or 2 from exception handling
    # Check that enforcement was triggered
    assert "policy violations" in result.stdout or "Policy enforcement failed" in result.stdout


def test_scan_command_with_diff_mode(tmp_path: Path) -> None:
    """Test scan in diff mode."""
    # Create baseline
    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()

    from ghaw_auditor.differ import Differ
    from ghaw_auditor.models import WorkflowMeta

    differ = Differ(baseline_dir)
    workflow = WorkflowMeta(name="Test", path="test.yml", triggers=["push"], jobs={})
    differ.save_baseline({"test.yml": workflow}, {})

    # Create workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "test.yml").write_text("name: Test\non: push\njobs: {}")

    output_dir = tmp_path / "output"

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--diff",
            "--baseline",
            str(baseline_dir),
            "--output",
            str(output_dir),
            "--offline",
        ],
    )

    assert result.exit_code == 0
    assert "Running diff" in result.stdout


def test_scan_command_with_write_baseline(tmp_path: Path) -> None:
    """Test scan with baseline writing."""
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text("name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest")

    baseline_dir = tmp_path / "baseline"

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--write-baseline",
            "--baseline",
            str(baseline_dir),
            "--offline",
        ],
    )

    assert result.exit_code == 0
    assert "Baseline saved" in result.stdout
    assert baseline_dir.exists()


def test_scan_command_with_format_json(tmp_path: Path) -> None:
    """Test scan with JSON format only."""

    result = runner.invoke(
        app,
        ["scan", "--repo", str(tmp_path), "--format-type", "json", "--offline"],
    )

    assert result.exit_code == 0


def test_scan_command_with_format_md(tmp_path: Path) -> None:
    """Test scan with Markdown format only."""

    result = runner.invoke(
        app,
        ["scan", "--repo", str(tmp_path), "--format-type", "md", "--offline"],
    )

    assert result.exit_code == 0


def test_inventory_command_with_error(tmp_path: Path) -> None:
    """Test inventory command with parse error."""
    # Create invalid workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "invalid.yml").write_text("invalid: yaml: {{{")

    result = runner.invoke(app, ["inventory", "--repo", str(tmp_path)])

    assert result.exit_code == 0
    assert "Unique Actions" in result.stdout


def test_inventory_command_verbose_with_error(tmp_path: Path) -> None:
    """Test inventory command verbose mode with error."""
    # Create invalid workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "invalid.yml").write_text("invalid: yaml: {{{")

    result = runner.invoke(app, ["inventory", "--repo", str(tmp_path), "--verbose"])

    assert result.exit_code == 0


def test_validate_command_with_violations(tmp_path: Path) -> None:
    """Test validate command with violations."""
    # Create workflow with unpinned action
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@main
"""
    )

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path)])

    assert result.exit_code == 0
    assert "policy violations" in result.stdout


def test_validate_command_with_enforcement(tmp_path: Path) -> None:
    """Test validate command with enforcement."""
    # Create workflow with unpinned action
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@main
"""
    )

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path), "--enforce"])

    # Should exit with error
    assert result.exit_code == 1


def test_validate_command_no_violations(tmp_path: Path) -> None:
    """Test validate command with no violations."""
    # Pinned action AND an explicit least-privilege permissions block: both
    # default rules (require_pinned_actions, min_permissions) must be satisfied.
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
permissions:
    contents: read
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@a81bbbf8298c0fa03ea29cdc473d45769f953675
"""
    )

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path)])

    assert result.exit_code == 0
    assert "No policy violations found" in result.stdout


def test_validate_command_with_error(tmp_path: Path) -> None:
    """Test validate command with parse error."""
    # Create invalid workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "invalid.yml").write_text("invalid: yaml: {{{")

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path)])

    assert result.exit_code == 0


def test_validate_command_verbose_with_error(tmp_path: Path) -> None:
    """Test validate command verbose mode with error."""
    # Create invalid workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "invalid.yml").write_text("invalid: yaml: {{{")

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path), "--verbose"])

    assert result.exit_code == 0


def test_scan_command_diff_baseline_not_found(tmp_path: Path) -> None:
    """Test scan with diff mode when baseline doesn't exist."""
    # Create workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text("name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest")

    # Non-existent baseline
    baseline_dir = tmp_path / "nonexistent_baseline"
    output_dir = tmp_path / "output"

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(tmp_path),
            "--diff",
            "--baseline",
            str(baseline_dir),
            "--output",
            str(output_dir),
            "--offline",
        ],
    )

    # An explicitly requested diff that cannot run must fail, not report success.
    # Exit 1 (not 2) proves the deliberate exit survives the generic handler.
    assert result.exit_code == 1
    assert "Baseline not found" in result.output


def test_scan_command_general_exception(tmp_path: Path) -> None:
    """Test scan command with general exception."""
    # Mock the factory to raise an exception
    with patch("ghaw_auditor.cli.AuditServiceFactory") as mock_factory:
        mock_factory.create.side_effect = RuntimeError("Factory failed")

        result = runner.invoke(
            app,
            ["scan", "--repo", str(tmp_path), "--offline"],
        )

        # Should exit with code 2 (exception)
        assert result.exit_code == 2


def test_inventory_command_parse_error_verbose(tmp_path: Path) -> None:
    """Test inventory command logs exceptions in verbose mode."""
    # Create workflow that will cause parse exception
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "bad.yml").write_text("!!invalid yaml!!")

    result = runner.invoke(
        app,
        ["inventory", "--repo", str(tmp_path), "--verbose"],
    )

    # Should complete (exception is caught)
    assert result.exit_code == 0
    # Check for error message in output or logs


def test_validate_command_parse_error_verbose(tmp_path: Path) -> None:
    """Test validate command logs exceptions in verbose mode."""
    # Create workflow that will cause parse exception
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "bad.yml").write_text("!!invalid yaml!!")

    result = runner.invoke(
        app,
        ["validate", "--repo", str(tmp_path), "--verbose"],
    )

    # Should complete (exception is caught)
    assert result.exit_code == 0


def test_scan_command_with_resolver_exception(tmp_path: Path) -> None:
    """Test scan with resolver that raises exception."""
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@v4
"""
    )

    # Mock resolver to raise exception
    with patch("ghaw_auditor.cli.AuditServiceFactory") as mock_factory:
        mock_service = Mock()
        mock_service.scan.side_effect = Exception("Resolver error")
        mock_factory.create.return_value = mock_service

        result = runner.invoke(
            app,
            ["scan", "--repo", str(tmp_path), "--offline"],
        )

        # Should exit with code 2
        assert result.exit_code == 2


def test_inventory_command_with_actions(tmp_path: Path) -> None:
    """Test inventory command with workflow that has actions."""
    # Create workflow with actions
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@v4
            - uses: actions/setup-node@v4
"""
    )

    result = runner.invoke(app, ["inventory", "--repo", str(tmp_path)])

    assert result.exit_code == 0
    assert "Unique Actions" in result.stdout
    # Should list the actions
    assert "actions/checkout" in result.stdout or "•" in result.stdout


def test_validate_command_with_policy_file(tmp_path: Path) -> None:
    """Test validate command with policy file."""
    # Create workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on: push
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - uses: actions/checkout@v4
"""
    )

    # Create policy file
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true")

    result = runner.invoke(
        app,
        ["validate", "--repo", str(tmp_path), "--policy-file", str(policy_file)],
    )

    assert result.exit_code == 0
    # Policy file exists, so TODO block executes


# ============================================================================
# Regression tests for defects found by the /nitpicker audit.
# ============================================================================


def _repo_with_unpinned_action(tmp_path: Path) -> Path:
    """Create a repo whose only workflow uses an unpinned action."""
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
        "    steps:\n      - uses: actions/checkout@v4\n"
    )
    return tmp_path


def test_validate_honours_denied_actions_from_policy_file(tmp_path: Path) -> None:
    """A rule written in the policy file must actually be enforced.

    The loader was a TODO: the file was checked for existence and discarded, so
    every user-authored rule silently became the built-in default.
    """
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: false\ndenied_actions:\n  - actions/checkout\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code == 0
    assert "denied by policy" in result.output


def test_validate_policy_file_can_disable_a_default_rule(tmp_path: Path) -> None:
    """Setting require_pinned_actions: false must suppress the default violation."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: false\nmin_permissions: false\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code == 0
    assert "No policy violations found" in result.output


def test_missing_policy_file_is_an_error_not_a_silent_default(tmp_path: Path) -> None:
    """A --policy-file path that does not exist must fail loudly."""
    repo = _repo_with_unpinned_action(tmp_path)

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(tmp_path / "nope.yml")])

    assert result.exit_code != 0
    assert "not found" in result.output.lower()


def test_scan_enforce_exits_1_not_2(tmp_path: Path) -> None:
    """Policy enforcement failure must exit 1, distinct from a crash (2).

    typer.Exit subclasses RuntimeError, so the blanket `except Exception`
    rewrote every deliberate exit to 2 and made --enforce unusable as a gate.
    """
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true\n")

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(repo),
            "--offline",
            "--enforce",
            "--policy-file",
            str(policy_file),
            "--output",
            str(tmp_path / "out"),
        ],
    )

    assert result.exit_code == 1


def test_scan_enforce_does_not_print_success_banner_on_failure(tmp_path: Path) -> None:
    """The success banner must not appear when enforcement fails."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: true\n")

    result = runner.invoke(
        app,
        [
            "scan",
            "--repo",
            str(repo),
            "--offline",
            "--enforce",
            "--policy-file",
            str(policy_file),
            "--output",
            str(tmp_path / "out"),
        ],
    )

    assert "Audit complete" not in result.output


def test_policy_file_with_invalid_yaml_is_rejected(tmp_path: Path) -> None:
    """Malformed YAML in a policy file fails with a clear message."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("denied_actions: [unclosed\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code != 0
    assert "Invalid YAML" in result.output


def test_policy_file_that_is_not_a_mapping_is_rejected(tmp_path: Path) -> None:
    """A policy file holding a list rather than a mapping is rejected."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("- just\n- a\n- list\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code != 0
    assert "must contain a YAML mapping" in _flat(result.output)


def test_policy_file_with_wrong_field_type_is_rejected(tmp_path: Path) -> None:
    """A policy whose field has the wrong type fails validation, not silently."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("denied_actions: 42\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code != 0
    assert "Invalid policy" in result.output


def test_scan_rejects_bad_policy_file_with_a_specific_message(tmp_path: Path) -> None:
    """scan explains *why* a policy file was rejected rather than crashing opaquely.

    The exit code here is click's usage-error convention (2); what matters is
    that the generic handler did not swallow the reason and log an
    unexplained "Scan failed".
    """
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("- not a mapping\n")

    result = runner.invoke(
        app,
        ["scan", "--repo", str(repo), "--offline", "--policy-file", str(policy_file), "--output", str(tmp_path / "o")],
    )

    assert result.exit_code != 0
    assert "must contain a YAML mapping" in _flat(result.output)
    assert "Scan failed" not in result.output


def test_enforce_policy_passes_when_only_warnings_present() -> None:
    """Warning-severity violations must not trip enforcement."""
    from ghaw_auditor.cli import _enforce_policy

    # Returns normally; a raised typer.Exit would fail the test.
    _enforce_policy([{"severity": "warning", "rule": "r", "workflow": "w", "message": "m"}])


def test_validate_enforce_exits_zero_when_violations_are_only_warnings(tmp_path: Path) -> None:
    """`validate --enforce` reports warnings but does not fail the build.

    Only error-severity violations gate; min_permissions' "nothing declared"
    signal is a warning by design.
    """
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        "name: CI\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo hi\n"
    )
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("require_pinned_actions: false\nmin_permissions: true\n")

    result = runner.invoke(app, ["validate", "--repo", str(tmp_path), "--policy-file", str(policy_file), "--enforce"])

    assert result.exit_code == 0
    assert "WARNING" in result.output


def test_policy_file_with_a_misspelled_key_is_rejected(tmp_path: Path) -> None:
    """A typo in a policy key must fail, not silently disable the rule.

    Pydantic ignores unknown fields by default, so `forbid_branch_ref` (missing
    the trailing s) would leave forbid_branch_refs at its default while the
    author believed the rule was on -- the same silent downgrade the policy
    loader exists to prevent.
    """
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_text("forbid_branch_ref: true\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code != 0
    assert "Invalid policy" in result.output
    assert "forbid_branch_ref" in result.output


def test_policy_path_that_is_a_directory_is_a_parameter_error(tmp_path: Path) -> None:
    """A directory passed as --policy-file fails with the path, not a traceback.

    open() raises OSError (IsADirectoryError) here. Uncaught, scan reported a
    generic "Scan failed" and validate surfaced the raw exception.
    """
    repo = _repo_with_unpinned_action(tmp_path)
    as_dir = tmp_path / "policy_dir"
    as_dir.mkdir()

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(as_dir)])

    assert result.exit_code != 0
    assert "Cannot read policy file" in result.output


def test_policy_file_with_invalid_utf8_is_a_parameter_error(tmp_path: Path) -> None:
    """Non-UTF-8 bytes in a policy file fail cleanly rather than crashing."""
    repo = _repo_with_unpinned_action(tmp_path)
    policy_file = tmp_path / "policy.yml"
    policy_file.write_bytes(b"\xff\xfe not utf-8 \x00")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--policy-file", str(policy_file)])

    assert result.exit_code != 0
    assert "Cannot read policy file" in result.output


def test_validate_enforce_fails_when_a_workflow_cannot_be_parsed(tmp_path: Path) -> None:
    """An unparseable workflow is unverified, so --enforce must not pass."""
    repo = _write_repo(
        tmp_path, {".github/workflows/ok.yml": _READ_ONLY + "jobs: {}\n", ".github/workflows/bad.yml": "- list\n"}
    )

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--enforce"])

    assert result.exit_code == 1
    assert "could not be verified" in _flat(result.output)
    assert "No policy violations found" not in result.output


def test_validate_lists_unparsed_files_without_claiming_success(tmp_path: Path) -> None:
    """Without --enforce the run exits 0 but names the unparsed file and prints no success line."""
    repo = _write_repo(tmp_path, {".github/workflows/bad.yml": "- list\n"})

    result = runner.invoke(app, ["validate", "--repo", str(repo)])

    assert result.exit_code == 0
    assert ".github/workflows/bad.yml" in _flat(result.output)
    assert "No policy violations found" not in result.output


def test_scan_enforce_fails_when_a_workflow_cannot_be_parsed(tmp_path: Path) -> None:
    """scan --enforce fails on an unparsed workflow, as validate does."""
    repo = _write_repo(tmp_path / "repo", {".github/workflows/bad.yml": "- list\n"})

    result = runner.invoke(
        app, ["scan", "--repo", str(repo), "--offline", "--enforce", "--output", str(tmp_path / "o")]
    )

    assert result.exit_code == 1
    assert "could not be verified" in _flat(result.output)


@pytest.mark.parametrize(
    "matrix",
    [
        pytest.param("x: [!!binary /w==]", id="non-utf8-binary"),
        pytest.param("x: &l [*l]", id="recursive-alias"),
        pytest.param("x: [0x" + "F" * 5000 + "]", id="integer-too-long-to-write"),
    ],
)
def test_a_value_the_report_cannot_write_fails_only_its_own_file(tmp_path: Path, matrix: str) -> None:
    """Such a workflow is listed as unparsed; the scan still reports every other file."""
    job = "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n"
    repo = _write_repo(
        tmp_path / "repo",
        {
            ".github/workflows/good.yml": _READ_ONLY + job,
            ".github/workflows/bad.yml": _READ_ONLY + job + f"    strategy:\n      matrix:\n        {matrix}\n",
        },
    )
    out = tmp_path / "o"

    result = runner.invoke(
        app, ["scan", "--repo", str(repo), "--offline", "--format-type", "json", "--output", str(out)]
    )

    assert result.exit_code == 0, result.output
    assert "bad.yml" in _flat(result.output)
    assert list(json.loads((out / "workflows.json").read_text())) == [".github/workflows/good.yml"]


def test_scan_enforce_applies_default_policy_without_policy_file(tmp_path: Path) -> None:
    """scan --enforce with no --policy-file enforces the documented defaults, like validate."""
    repo = _write_repo(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": _READ_ONLY
            + "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: evil/action@main\n"
        },
    )

    result = runner.invoke(
        app, ["scan", "--repo", str(repo), "--offline", "--enforce", "--output", str(tmp_path / "o")]
    )

    assert result.exit_code == 1
    assert "Policy enforcement failed: 1 errors" in _flat(result.output)


def test_validate_enforce_catches_actions_wrapped_in_local_composite(tmp_path: Path) -> None:
    """Wrapping a denied, unpinned action in a local composite no longer bypasses policy."""
    repo = _write_repo(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": _READ_ONLY
            + "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: ./.github/actions/setup\n",
            ".github/actions/setup/action.yml": (
                "name: s\nruns:\n  using: composite\n  steps:\n    - uses: evil/a@main\n"
            ),
        },
    )
    policy = tmp_path / "policy.yml"
    policy.write_text("denied_actions: ['evil/*']\n")

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--enforce", "--policy-file", str(policy)])

    assert result.exit_code == 1
    flat = _flat(result.output)
    assert "Action evil/a is denied by policy (via ./.github/actions/setup)" in flat
    assert "Action evil/a is not pinned to SHA: main (via ./.github/actions/setup)" in flat


def test_validate_enforce_reports_violations_in_workflow_with_service_port_mapping(tmp_path: Path) -> None:
    """A Postgres-style port mapping used to make the workflow unparseable and exempt from policy."""
    repo = _write_repo(
        tmp_path,
        {
            ".github/workflows/ci.yml": _READ_ONLY
            + "jobs:\n  t:\n    runs-on: ubuntu-latest\n    services:\n      pg:\n        image: postgres\n"
            "        ports: ['5432:5432']\n    steps:\n      - uses: evil/action@main\n"
        },
    )

    result = runner.invoke(app, ["validate", "--repo", str(repo), "--enforce"])

    assert result.exit_code == 1
    assert "Action evil/action is not pinned to SHA: main" in _flat(result.output)


def test_log_json_emits_one_json_object_per_record(capfd: pytest.CaptureFixture[str]) -> None:
    """--log-json writes parseable JSON lines with level, logger and message to stderr."""
    setup_logging(log_json=True)
    logging.getLogger("ghaw_auditor.test").info("hello %s", "world")

    lines = [line for line in capfd.readouterr().err.splitlines() if line.strip()]

    record = json.loads(lines[-1])
    assert {"level": "INFO", "message": "hello world", "logger": "ghaw_auditor.test"}.items() <= record.items()


def test_json_formatter_includes_traceback() -> None:
    """An exception logged under --log-json keeps its traceback in the JSON object."""
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())

    entry = json.loads(_JsonFormatter().format(record))

    assert entry["message"] == "failed"
    assert "ValueError: boom" in entry["exc_info"]


def test_validate_and_inventory_reject_missing_repository() -> None:
    """A mistyped --repo exits 1 instead of reporting a clean result over nothing."""
    validate_result = runner.invoke(app, ["validate", "--repo", "/nonexistent/typo/path", "--enforce"])
    inventory_result = runner.invoke(app, ["inventory", "--repo", "/nonexistent/typo/path"])

    for result in (validate_result, inventory_result):
        assert result.exit_code == 1
        assert "Repository not found" in _flat(result.output)


@pytest.mark.parametrize(
    ("extra", "skipped"),
    [
        # A docker image and a reusable workflow call have no manifest; neither counts as resolved.
        (
            "      - uses: docker://alpine:3.20\n  call:\n    uses: org/repo/.github/workflows/build.yml@v1\n",
            "Skipped 2 docker or reusable workflow references (no action manifest to fetch)",
        ),
        ("", None),
    ],
)
def test_scan_online_reports_resolved_count_and_unresolved_actions(
    tmp_path: Path, extra: str, skipped: str | None
) -> None:
    """An online scan says how many actions resolved and lists the rest with reasons."""
    repo = _write_repo(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": _READ_ONLY + "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - uses: actions/checkout@v4\n      - uses: broken/thing@v1\n" + extra
        },
    )

    class StubClient:
        """Resolves everything except refs on the `broken` owner."""

        def __init__(self, token: str | None = None) -> None:
            """Accept and ignore the token, like GitHubClient."""

        def get_ref_sha(self, owner: str, repo: str, ref: str) -> str:
            """Fail for `broken/*`."""
            if owner == "broken":
                raise RuntimeError("HTTP 403 rate limited")
            return "a" * 40

        def get_file_content(self, owner: str, repo: str, path: str, ref: str) -> str:
            """Serve a minimal manifest."""
            return "name: Checkout\nruns:\n  using: node20\n  main: x.js\n"

        def close(self) -> None:
            """Nothing to release."""

    out = tmp_path / "o"
    with patch("ghaw_auditor.factory.GitHubClient", StubClient):
        result = runner.invoke(
            app, ["scan", "--repo", str(repo), "--output", str(out), "--cache-dir", str(tmp_path / "cache")]
        )

    assert result.exit_code == 0, result.output
    flat = _flat(result.output)
    assert "Resolved 1 of 2 unique actions" in flat
    assert ("Skipped" in flat) is (skipped is not None)
    assert skipped is None or skipped in flat
    assert "unresolved broken/thing@v1: ref lookup failed: HTTP 403 rate limited" in flat
    assert "broken/thing@v1" in (out / "unresolved.json").read_text()
    assert "## Unresolved Actions" in (out / "report.md").read_text()


def test_read_git_head_reads_refs_without_running_git(tmp_path: Path) -> None:
    """HEAD is read from files (ref file, packed-refs, detached); no git process runs."""
    from ghaw_auditor.cli import _read_git_head

    sha = "c" * 40
    git = tmp_path / ".git"
    assert _read_git_head(tmp_path) is None  # not a repository

    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    assert _read_git_head(tmp_path) is None  # unborn branch, no refs at all

    (git / "packed-refs").write_text(f"# pack-refs with: peeled\n{'d' * 40} refs/heads/other\n{sha} refs/heads/main\n")
    assert _read_git_head(tmp_path) == sha  # packed ref

    (git / "packed-refs").write_text(f"{'d' * 40} refs/heads/other\n")
    assert _read_git_head(tmp_path) is None  # ref in neither place

    (git / "refs" / "heads" / "main").write_text(sha + "\n")
    assert _read_git_head(tmp_path) == sha  # loose ref

    (git / "HEAD").write_text("e" * 40 + "\n")
    assert _read_git_head(tmp_path) == "e" * 40  # detached HEAD


@pytest.mark.parametrize(
    "head",
    [
        "ref: {outside}",  # absolute path out of .git
        "ref: ../../secret",  # relative path out of .git
        "ref: refs/../../../secret",  # under refs/ by prefix only
        "ref: refs/heads/not-a-sha",  # inside .git, but the file holds no SHA
        "not a sha",  # detached HEAD that is no object id
    ],
)
def test_read_git_head_reads_only_object_ids_under_refs(tmp_path: Path, head: str) -> None:
    """HEAD from the audited repository cannot make the baseline record another file's contents."""
    from ghaw_auditor.cli import _read_git_head

    secret = tmp_path / "secret"
    secret.write_text("f" * 40 + "\n")  # SHA-shaped, so only the path check keeps it out
    repo = tmp_path / "repo"
    git = repo / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "refs" / "heads" / "not-a-sha").write_text("password=hunter2\n")
    (git / "HEAD").write_text(head.format(outside=secret) + "\n")

    assert _read_git_head(repo) is None


@pytest.mark.parametrize("unreadable", ["HEAD", "refs/heads/main", "packed-refs"])
def test_read_git_head_returns_none_for_metadata_that_is_not_utf8(tmp_path: Path, unreadable: str) -> None:
    """A stray non-UTF-8 byte in any of the three files means no SHA, not an exception."""
    from ghaw_auditor.cli import _read_git_head

    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    if unreadable != "packed-refs":
        (git / "refs" / "heads").mkdir(parents=True)
        (git / "refs" / "heads" / "main").write_text("c" * 40 + "\n")
    (git / unreadable).write_bytes(b"\xff\xfe not utf-8\n")

    assert _read_git_head(tmp_path) is None


def test_write_baseline_records_commit_sha(tmp_path: Path) -> None:
    """--write-baseline stores the checked-out commit in meta.json."""
    repo = _write_repo(tmp_path / "repo", {".github/workflows/ci.yml": _READ_ONLY + "jobs: {}\n"})
    (repo / ".git").mkdir()
    (repo / ".git" / "HEAD").write_text("f" * 40 + "\n")
    out = tmp_path / "o"

    result = runner.invoke(app, ["scan", "--repo", str(repo), "--offline", "--write-baseline", "--output", str(out)])

    assert result.exit_code == 0, result.output
    meta = json.loads((out / "baseline" / "meta.json").read_text())
    assert meta["commit_sha"] == "f" * 40


def test_scan_rejects_diff_without_baseline(tmp_path: Path) -> None:
    """An explicitly requested diff that cannot run is a usage error, not a silent skip."""
    result = runner.invoke(
        app, ["scan", "--repo", str(tmp_path), "--offline", "--diff", "--output", str(tmp_path / "o")]
    )

    assert result.exit_code == 2
    assert "--diff requires --baseline" in _flat(result.output)


def test_scan_rejects_unknown_format_and_zero_concurrency(tmp_path: Path) -> None:
    """Typos in --format-type and a non-positive --concurrency fail as usage errors."""
    bad_format = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--offline", "--format-type", "xml"])
    zero_workers = runner.invoke(app, ["scan", "--repo", str(tmp_path), "--offline", "--concurrency", "0"])

    assert bad_format.exit_code == 2
    assert zero_workers.exit_code == 2
    assert "concurrency" in _flat(zero_workers.output)


def test_scan_repo_help_does_not_promise_urls() -> None:
    """--repo takes a path; the help text must not say URL."""
    result = runner.invoke(app, ["scan", "--help"])

    assert "Repository path" in _flat(result.output)
    assert "URL" not in result.output


def test_untrusted_strings_are_printed_literally(tmp_path: Path) -> None:
    """Rich markup in a ref neither crashes the command nor restyles its output."""
    repo = _write_repo(
        tmp_path,
        {
            ".github/workflows/ci.yml": _READ_ONLY + "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
            "      - uses: evil/action@main[/x]\n      - uses: evil/other@main[conceal]hidden\n"
        },
    )

    validate_result = runner.invoke(app, ["validate", "--repo", str(repo)])
    inventory_result = runner.invoke(app, ["inventory", "--repo", str(repo)])

    assert validate_result.exit_code == 0
    assert inventory_result.exit_code == 0
    assert "main[/x]" in _flat(validate_result.output)
    assert "main[conceal]hidden" in _flat(validate_result.output)
    assert "evil/action@main[/x]" in _flat(inventory_result.output)


def test_inventory_stdout_holds_only_the_inventory(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    """Log records go to stderr, so `inventory > file` captures only the result."""
    from ghaw_auditor.cli import inventory as inventory_command

    repo = _write_repo(
        tmp_path,
        {".github/workflows/ci.yml": "on: push\njobs:\n  t:\n    runs-on: x\n    steps:\n      - uses: a/b@v1\n"},
    )

    inventory_command(repo=str(repo), exclude=[], verbose=False)
    captured = capfd.readouterr()

    assert "Found 1 workflow files" not in _flat(captured.out)
    assert "Found 1 workflow files" in _flat(captured.err)
    assert "a/b@v1" in captured.out
