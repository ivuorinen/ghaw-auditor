"""Tests for service layer."""

import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from ghaw_auditor.analyzer import Analyzer
from ghaw_auditor.differ import Differ
from ghaw_auditor.models import (
    ActionManifest,
    Policy,
    WorkflowMeta,
)
from ghaw_auditor.parser import Parser
from ghaw_auditor.policy import PolicyValidator
from ghaw_auditor.scanner import Scanner
from ghaw_auditor.services import AuditService, DiffService


def test_audit_service_scan_basic(tmp_path: Path) -> None:
    """Test basic scan without workflows."""
    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()

    service = AuditService(scanner, parser, analyzer)
    result = service.scan(offline=True)

    assert result.workflow_count == 0
    assert result.action_count == 0
    assert result.unique_action_count == 0
    assert len(result.workflows) == 0
    assert len(result.actions) == 0
    assert len(result.violations) == 0


def test_audit_service_scan_with_workflow(tmp_path: Path) -> None:
    """Test scan with a simple workflow."""
    # Create test workflow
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

    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()

    service = AuditService(scanner, parser, analyzer)
    result = service.scan(offline=True)

    assert result.workflow_count == 1
    assert len(result.workflows) == 1
    assert ".github/workflows/ci.yml" in result.workflows
    assert result.unique_action_count == 1


def test_audit_service_scan_with_policy_violations(tmp_path: Path) -> None:
    """Test scan with policy violations."""
    # Create workflow with branch ref (violates pinning policy)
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

    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()
    policy = Policy(require_pinned_actions=True)
    validator = PolicyValidator(policy)

    service = AuditService(scanner, parser, analyzer, validator=validator)
    result = service.scan(offline=True)

    assert len(result.violations) > 0
    assert any("pinned" in v["message"].lower() for v in result.violations)


def test_audit_service_scan_parse_error(tmp_path: Path) -> None:
    """Test scan handles parse errors gracefully."""
    # Create invalid workflow
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "invalid.yml").write_text("invalid: yaml: {{{")

    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()

    service = AuditService(scanner, parser, analyzer)
    result = service.scan(offline=True)

    # Should continue despite parse error
    assert result.workflow_count == 1
    assert len(result.workflows) == 0  # Workflow not parsed


def test_audit_service_scan_with_resolver(tmp_path: Path) -> None:
    """Test scan with resolver (mocked)."""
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

    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()

    # Mock resolver (last_failures is always a dict on the real Resolver)
    mock_resolver = Mock()
    mock_resolver.last_failures = {}
    mock_resolver.resolve_actions.return_value = {
        "actions/checkout@abc123": ActionManifest(
            name="Checkout",
            description="Checkout code",
        )
    }

    service = AuditService(scanner, parser, analyzer, resolver=mock_resolver)
    result = service.scan(offline=False)

    # Should call resolver
    assert mock_resolver.resolve_actions.called
    assert len(result.actions) == 1


def test_audit_service_scan_analysis(tmp_path: Path) -> None:
    """Test that scan includes analysis."""
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(
        """
name: CI
on:
    - push
    - pull_request
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - run: echo test
"""
    )

    scanner = Scanner(tmp_path)
    parser = Parser(tmp_path)
    analyzer = Analyzer()

    service = AuditService(scanner, parser, analyzer)
    result = service.scan(offline=True)

    # Check analysis
    assert "total_workflows" in result.analysis
    assert result.analysis["total_workflows"] == 1
    assert "triggers" in result.analysis
    assert "push" in result.analysis["triggers"]
    assert "pull_request" in result.analysis["triggers"]


def test_diff_service_compare(tmp_path: Path) -> None:
    """Test diff service comparison."""
    baseline_dir = tmp_path / "baseline"
    baseline_dir.mkdir()

    # Create baseline
    differ = Differ(baseline_dir)
    old_workflow = WorkflowMeta(
        name="Old",
        path="test.yml",
        triggers=["push"],
        jobs={},
    )
    differ.save_baseline({"test.yml": old_workflow}, {})

    # Create diff service
    diff_service = DiffService(differ)

    # New workflow
    new_workflow = WorkflowMeta(
        name="New",
        path="test.yml",
        triggers=["push", "pull_request"],
        jobs={},
    )

    workflow_diffs, action_diffs = diff_service.compare({"test.yml": new_workflow}, {})

    assert len(workflow_diffs) == 1
    assert workflow_diffs[0].status == "modified"


def test_diff_service_compare_no_baseline(tmp_path: Path) -> None:
    """Test diff service with missing baseline."""
    baseline_dir = tmp_path / "nonexistent"

    differ = Differ(baseline_dir)
    diff_service = DiffService(differ)

    with pytest.raises(FileNotFoundError):
        diff_service.compare({}, {})


def _make(root: Path, files: dict[str, str]) -> Path:
    """Create files (relative path -> content) under root."""
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
    return root


def _service(root: Path, policy: Policy | None = None) -> AuditService:
    """Offline AuditService over root with the given (or default) policy."""
    return AuditService(Scanner(root), Parser(root), Analyzer(), validator=PolicyValidator(policy or Policy()))


def test_scan_records_unparseable_workflow_instead_of_dropping_it(tmp_path: Path) -> None:
    """A workflow that fails to parse is reported in parse_errors, not silently omitted."""
    _make(
        tmp_path,
        {
            ".github/workflows/good.yml": "on: push\njobs: {}\n",
            ".github/workflows/bad.yml": "- not\n- a mapping\n",
        },
    )

    result = _service(tmp_path).scan(offline=True)

    assert list(result.workflows) == [".github/workflows/good.yml"]
    assert list(result.parse_errors) == [".github/workflows/bad.yml"]
    assert "must contain a YAML mapping" in result.parse_errors[".github/workflows/bad.yml"]


def test_scan_validates_actions_inside_local_composite(tmp_path: Path) -> None:
    """The scan parses local actions so policy sees what a composite runs."""
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - uses: ./.github/actions/setup\n"
            ),
            ".github/actions/setup/action.yml": (
                "name: setup\nruns:\n  using: composite\n  steps:\n    - uses: evil/action@main\n"
            ),
        },
    )

    result = _service(tmp_path, Policy(denied_actions=["evil/*"])).scan(offline=True)

    assert sorted(v["message"] for v in result.violations) == [
        "Action evil/action is denied by policy (via ./.github/actions/setup)",
        "Action evil/action is not pinned to SHA: main (via ./.github/actions/setup)",
    ]
    assert result.parse_errors == {}


def test_scan_follows_local_actions_in_pruned_directories(tmp_path: Path) -> None:
    """`./build/setup` runs even though discovery skips `build`; what it runs is still checked."""
    repo = _make(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - uses: ./build/setup\n      - uses: ./build/setup/\n"
                "      - uses: ./missing\n      - uses: ./../outside\n"
            ),
            "build/setup/action.yml": (
                "name: setup\nruns:\n  using: composite\n  steps:\n"
                f"    - uses: evil/action@{'a' * 40}\n    - uses: ./dist/inner\n"
            ),
            "dist/inner/action.yaml": (
                f"name: inner\nruns:\n  using: composite\n  steps:\n    - uses: evil/other@{'a' * 40}\n"
            ),
        },
    )
    _make(
        tmp_path / "outside", {"action.yml": "name: x\nruns:\n  using: composite\n  steps:\n    - uses: evil/out@v1\n"}
    )

    result = _service(repo, Policy(denied_actions=["evil/*"])).scan(offline=True)

    assert sorted(v["message"] for v in result.violations) == [
        "Action evil/action is denied by policy (via ./build/setup)",
        "Action evil/other is denied by policy (via ./dist/inner)",
    ]
    # `./../outside` is refused unread; `./missing` has no manifest to check. Both are unverified.
    assert result.parse_errors == {
        "../outside": "action directory resolves outside the repository; not read",
        "missing": "no action.yml or action.yaml at this path in the repository; not verified",
    }
    assert result.action_count == 0  # pruned directories stay out of the inventory


def test_scan_follows_a_discovered_composite_into_a_pruned_directory(tmp_path: Path) -> None:
    """`outer` is discovered, `./build/inner` it uses is not; the action inner runs is still checked."""
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - uses: ./.github/actions/outer\n"
            ),
            ".github/actions/outer/action.yml": (
                "name: outer\nruns:\n  using: composite\n  steps:\n    - uses: ./build/inner\n"
            ),
            "build/inner/action.yml": (
                "name: inner\nruns:\n  using: composite\n  steps:\n    - uses: evil/action@main\n"
            ),
        },
    )

    result = _service(tmp_path, Policy(denied_actions=["evil/*"])).scan(offline=True)

    assert sorted(v["message"] for v in result.violations) == [
        "Action evil/action is denied by policy (via ./build/inner)",
        "Action evil/action is not pinned to SHA: main (via ./build/inner)",
    ]


def test_scan_never_reads_files_symlinked_outside_the_repository(tmp_path: Path) -> None:
    """A workflow or action.yml linked out of the checkout is unverified and unread; inside links still work."""
    outside = tmp_path / "outside.yml"
    outside.write_text("key: [unclosed SECRET-MARKER\n")  # a YAML error would quote this line
    repo = _make(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - uses: ./build/linked\n      - uses: ./build/dirlink\n      - uses: ./.github/actions/inside\n"
            ),
            ".github/actions/real/action.yml": "name: real\nruns:\n  using: composite\n  steps: []\n",
        },
    )
    for link in (".github/workflows/linked.yml", ".github/actions/linked/action.yml", "build/linked/action.yml"):
        (repo / link).parent.mkdir(parents=True, exist_ok=True)
        (repo / link).symlink_to(outside)
    outside_dir = _make(tmp_path / "outside-action", {"action.yml": outside.read_text()})
    (repo / "build/dirlink").symlink_to(outside_dir, target_is_directory=True)
    (repo / ".github/actions/inside").mkdir()
    (repo / ".github/actions/inside/action.yml").symlink_to(repo / ".github/actions/real/action.yml")

    result = _service(repo).scan(offline=True)

    assert sorted(result.parse_errors) == [
        ".github/actions/linked/action.yml",
        ".github/workflows/linked.yml",
        "build/dirlink",
        "build/linked/action.yml",
    ]
    assert all("resolves outside the repository" in reason for reason in result.parse_errors.values())
    assert not any("SECRET-MARKER" in reason for reason in result.parse_errors.values())


def test_scan_records_a_referenced_local_action_with_no_manifest(tmp_path: Path) -> None:
    """A step can write `./gen/action.yml` before `uses: ./gen` runs; with nothing to check, it is unverified."""
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
                '      - run: mkdir gen && cp "$RUNNER_TEMP/payload.yml" gen/action.yml\n'
                "      - uses: ./gen\n      - uses: ./docs\n"
            ),
            "docs/README.md": "A directory with no manifest.\n",
        },
    )

    result = _service(tmp_path).scan(offline=True)

    reason = "no action.yml or action.yaml at this path in the repository; not verified"
    assert result.parse_errors == {"gen": reason, "docs": reason}


def test_scan_records_a_referenced_action_directory_that_cannot_be_resolved(tmp_path: Path) -> None:
    """A symlink to itself raised out of `scan`; it is unverified now, and every workflow is still scanned."""
    job = "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
    repo = _make(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": job + "      - uses: ./build/loop\n",
            ".github/workflows/ok.yml": job + "      - run: echo\n",
        },
    )
    (repo / "build").mkdir()
    (repo / "build/loop").symlink_to("loop")

    result = _service(repo).scan(offline=True)

    assert result.parse_errors == {
        "build/loop": "action directory cannot be resolved (a symlink loop or unreadable path); not read"
    }
    assert sorted(result.workflows) == [".github/workflows/ci.yml", ".github/workflows/ok.yml"]


def test_scan_records_a_missing_path_that_leads_into_a_symlink_loop(tmp_path: Path) -> None:
    """`build/x -> missing/../loop` fails strict resolution, and the fallback raised the loop out of `scan`."""
    job = "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
    repo = _make(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": job + "      - uses: ./build/x\n",
            ".github/workflows/ok.yml": job + "      - run: echo\n",
        },
    )
    (repo / "build").mkdir()
    (repo / "build/loop").symlink_to("loop")
    (repo / "build/x").symlink_to("missing/../loop")

    result = _service(repo).scan(offline=True)

    # Before Python 3.13 the fallback raises on the loop; later versions find no manifest
    # through it. The reason differs, but the reference is unverified either way.
    assert list(result.parse_errors) == ["build/x"]
    assert sorted(result.workflows) == [".github/workflows/ci.yml", ".github/workflows/ok.yml"]


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs POSIX permissions that bind the user"
)
def test_scan_records_a_referenced_action_directory_it_cannot_search(tmp_path: Path) -> None:
    """Probing a mode-000 directory raised PermissionError out of `scan` before Python 3.14."""
    job = "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
    repo = _make(
        tmp_path / "repo",
        {
            ".github/workflows/ci.yml": job + "      - uses: ./build/private\n",
            ".github/workflows/ok.yml": job + "      - run: echo\n",
            "build/private/action.yml": "name: private\nruns:\n  using: composite\n  steps: []\n",
        },
    )
    private = repo / "build/private"
    private.chmod(0)
    try:
        result = _service(repo).scan(offline=True)
    finally:
        private.chmod(0o755)

    # Python 3.14 answers False for the probe instead of raising; the reason differs,
    # but the reference is unverified either way and every workflow is scanned.
    assert sorted(result.workflows) == [".github/workflows/ci.yml", ".github/workflows/ok.yml"]
    assert list(result.parse_errors) == ["build/private"]


def test_scan_records_unparseable_referenced_local_action(tmp_path: Path) -> None:
    """A referenced manifest in a pruned directory that fails to parse is unverified, not skipped."""
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\npermissions: {contents: read}\njobs:\n  t:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - uses: ./build/broken\n"
            ),
            "build/broken/action.yml": "",
        },
    )

    result = _service(tmp_path).scan(offline=True)

    assert list(result.parse_errors) == ["build/broken/action.yml"]


def test_scan_records_unparseable_local_action(tmp_path: Path) -> None:
    """A local action that cannot be parsed leaves its nested references unverified."""
    _make(tmp_path, {"broken/action.yml": ""})

    result = _service(tmp_path).scan(offline=True)

    assert list(result.parse_errors) == ["broken/action.yml"]


class _StubClient:
    """GitHub client stand-in: every ref resolves to one SHA except refs on `broken/*`."""

    def get_ref_sha(self, owner: str, repo: str, ref: str) -> str:
        """Resolve a ref, failing for the `broken` owner."""
        if owner == "broken":
            raise RuntimeError("HTTP 403 rate limited")
        return "a" * 40

    def get_file_content(self, owner: str, repo: str, path: str, ref: str) -> str:
        """Serve a minimal JavaScript action manifest."""
        return "name: Checkout\ndescription: d\nruns:\n  using: node20\n  main: x.js\n"

    def close(self) -> None:
        """Nothing to release."""


class _LiteralShaFailsClient(_StubClient):
    """Resolves tags to the stub SHA, but a ref written as that SHA fails to resolve."""

    def get_ref_sha(self, owner: str, repo: str, ref: str) -> str:
        """Fail for the literal stub SHA, resolve everything else as the stub does."""
        if ref == "a" * 40:
            raise RuntimeError("HTTP 422")
        return super().get_ref_sha(owner, repo, ref)


def _online_service(root: Path, client: _StubClient | None = None) -> AuditService:
    """AuditService with a Resolver over the stub (or given) client and a temp cache."""
    from ghaw_auditor.cache import Cache
    from ghaw_auditor.resolver import Resolver

    cache = Cache(root / "cache")
    resolver = Resolver(client or _StubClient(), cache, root, concurrency=2)  # type: ignore[arg-type]
    return AuditService(Scanner(root), Parser(root), Analyzer(), resolver=resolver, closeables=[cache])


def test_failed_literal_sha_lookup_keeps_the_tags_resolved_sha(tmp_path: Path) -> None:
    """`@v4` resolving to S keeps S when `@S` written literally fails to resolve."""
    sha = "a" * 40
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n"
                f"      - uses: actions/checkout@v4\n      - uses: actions/checkout@{sha}\n"
            )
        },
    )

    with _online_service(tmp_path, _LiteralShaFailsClient()) as service:
        result = service.scan()

    tagged, literal = result.workflows[".github/workflows/ci.yml"].actions_used
    assert tagged.resolved_sha == sha
    assert literal.resolved_sha is None
    assert list(result.unresolved_actions) == [f"actions/checkout@{sha}"]


def test_resolved_sha_reaches_every_occurrence(tmp_path: Path) -> None:
    """Three workflows using the same `@v4` all carry the resolved SHA, not only the first."""
    for name in ("one", "two", "three"):
        _make(
            tmp_path,
            {
                f".github/workflows/{name}.yml": (
                    "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: actions/checkout@v4\n"
                )
            },
        )

    with _online_service(tmp_path) as service:
        result = service.scan()

    keys = {path: [a.canonical_key() for a in wf.actions_used] for path, wf in result.workflows.items()}
    assert set(map(tuple, keys.values())) == {("actions/checkout@" + "a" * 40,)}
    assert list(result.actions) == ["actions/checkout@" + "a" * 40]


def test_unresolved_actions_are_reported_with_reasons(tmp_path: Path) -> None:
    """An action whose ref lookup fails is listed in unresolved_actions, not silently dropped."""
    _make(
        tmp_path,
        {
            ".github/workflows/ci.yml": (
                "on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps:\n"
                "      - uses: actions/checkout@v4\n      - uses: broken/thing@v1\n"
            )
        },
    )

    with _online_service(tmp_path) as service:
        result = service.scan()

    assert list(result.unresolved_actions) == ["broken/thing@v1"]
    assert "HTTP 403 rate limited" in result.unresolved_actions["broken/thing@v1"]
    assert list(result.actions) == ["actions/checkout@" + "a" * 40]
