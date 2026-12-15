"""Tests for parser module."""

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from ruamel.yaml.constructor import ConstructorError

from ghaw_auditor.models import ActionType, PermissionLevel, WorkflowMeta
from ghaw_auditor.parser import Parser, _check_expansion, _expressions

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def test_parser_initialization() -> None:
    """Test parser can be initialized."""
    parser = Parser(Path.cwd())
    assert parser.repo_path == Path.cwd().resolve()


# ============================================================================
# Workflow Parsing Tests
# ============================================================================


def test_parse_basic_workflow() -> None:
    """Test parsing a basic workflow."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "basic-workflow.yml")

    assert workflow.name == "Basic Workflow"
    assert workflow.path == "basic-workflow.yml"
    assert workflow.triggers == ["push"]
    assert "test" in workflow.jobs
    assert workflow.jobs["test"].runs_on == "ubuntu-latest"
    assert len(workflow.jobs["test"].actions_used) == 1
    assert workflow.jobs["test"].actions_used[0].owner == "actions"
    assert workflow.jobs["test"].actions_used[0].repo == "checkout"


def test_parse_complex_workflow() -> None:
    """Test parsing a complex workflow with all features."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "complex-workflow.yml")

    # Basic metadata
    assert workflow.name == "Complex Workflow"
    assert set(workflow.triggers) == {"push", "pull_request", "workflow_dispatch"}

    # Permissions
    assert workflow.permissions is not None
    assert workflow.permissions.contents == PermissionLevel.READ
    assert workflow.permissions.issues == PermissionLevel.WRITE
    assert workflow.permissions.pull_requests == PermissionLevel.WRITE

    # Environment variables
    assert isinstance(workflow.env, dict)
    assert workflow.env["NODE_ENV"] == "production"
    assert workflow.env["API_URL"] == "https://api.example.com"

    # Concurrency
    assert workflow.concurrency is not None

    # Defaults
    assert workflow.defaults["run"]["shell"] == "bash"

    # Jobs
    assert "build" in workflow.jobs
    assert "test" in workflow.jobs

    # Build job
    build = workflow.jobs["build"]
    assert build.timeout_minutes == 30
    assert build.permissions is not None
    assert build.environment == {"name": "production", "url": "https://example.com"}

    # Test job
    test = workflow.jobs["test"]
    assert test.needs == ["build"]
    assert test.if_condition == "github.event_name == 'pull_request'"
    assert test.container is not None
    assert test.container.image == "node:20-alpine"
    assert "NODE_ENV" in test.container.env
    assert test.continue_on_error is True

    # Services
    assert "postgres" in test.services
    assert test.services["postgres"].image == "postgres:15"

    # Strategy
    assert test.strategy is not None
    assert test.strategy.fail_fast is False
    assert test.strategy.max_parallel == 2

    # Secrets extraction
    assert "API_KEY" in workflow.secrets_used
    assert "GITHUB_TOKEN" in workflow.secrets_used
    assert "DATABASE_URL" in workflow.secrets_used


def test_parse_reusable_workflow() -> None:
    """Test parsing a reusable workflow."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "reusable-workflow.yml")

    assert workflow.is_reusable is True
    assert workflow.reusable_contract is not None

    # Check inputs
    assert "environment" in workflow.reusable_contract.inputs
    assert workflow.reusable_contract.inputs["environment"]["required"] is True
    assert workflow.reusable_contract.inputs["debug"]["default"] is False

    # Check outputs
    assert "deployment-id" in workflow.reusable_contract.outputs

    # Check secrets
    assert "deploy-token" in workflow.reusable_contract.secrets
    assert workflow.reusable_contract.secrets["deploy-token"]["required"] is True


def test_parse_workflow_with_empty_workflow_call() -> None:
    """Test parsing workflow with empty workflow_call."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "empty-workflow-call.yml")

    assert workflow.is_reusable is True
    # Empty workflow_call should result in None contract
    assert workflow.reusable_contract is None or workflow.reusable_contract.inputs == {}


def test_parse_empty_workflow() -> None:
    """Test parsing an empty workflow file raises error."""
    parser = Parser(FIXTURES_DIR)

    with pytest.raises(ValueError, match="Empty workflow file"):
        parser.parse_workflow(FIXTURES_DIR / "invalid-workflow.yml")


# ============================================================================
# Action Reference Parsing Tests
# ============================================================================


def test_parse_action_ref_github() -> None:
    """Test parsing GitHub action reference."""
    parser = Parser(Path.cwd())
    ref = parser._parse_action_ref("actions/checkout@v4", Path("test.yml"))

    assert ref.type == ActionType.GITHUB
    assert ref.owner == "actions"
    assert ref.repo == "checkout"
    assert ref.ref == "v4"


def test_parse_action_ref_github_with_path() -> None:
    """Test parsing GitHub action reference with path (monorepo)."""
    parser = Parser(Path.cwd())
    ref = parser._parse_action_ref("owner/repo/path/to/action@v1", Path("test.yml"))

    assert ref.type == ActionType.GITHUB
    assert ref.owner == "owner"
    assert ref.repo == "repo"
    assert ref.path == "path/to/action"
    assert ref.ref == "v1"


def test_parse_action_ref_local() -> None:
    """Test parsing local action reference."""
    parser = Parser(Path.cwd())
    ref = parser._parse_action_ref("./.github/actions/custom", Path("test.yml"))

    assert ref.type == ActionType.LOCAL
    assert ref.path == "./.github/actions/custom"


def test_parse_action_ref_docker() -> None:
    """Test parsing Docker action reference."""
    parser = Parser(Path.cwd())
    ref = parser._parse_action_ref("docker://alpine:3.8", Path("test.yml"))

    assert ref.type == ActionType.DOCKER
    assert ref.path == "docker://alpine:3.8"


def test_parse_action_ref_invalid() -> None:
    """Test parsing invalid action reference raises error."""
    parser = Parser(Path.cwd())

    with pytest.raises(ValueError, match="Invalid action reference"):
        parser._parse_action_ref("invalid-ref", Path("test.yml"))


def test_extract_secrets() -> None:
    """Test extracting secrets from content."""
    parser = Parser(Path.cwd())
    content = """
    env:
        TOKEN: ${{ secrets.GITHUB_TOKEN }}
        API_KEY: ${{ secrets.API_KEY }}
    """
    secrets = parser._extract_secrets(content)

    assert "GITHUB_TOKEN" in secrets
    assert "API_KEY" in secrets
    assert len(secrets) == 2


# ============================================================================
# Trigger Extraction Tests
# ============================================================================


def test_extract_triggers_string() -> None:
    """Test extracting triggers from string."""
    parser = Parser(Path.cwd())
    triggers = parser._extract_triggers("push")

    assert triggers == ["push"]


def test_extract_triggers_list() -> None:
    """Test extracting triggers from list."""
    parser = Parser(Path.cwd())
    triggers = parser._extract_triggers(["push", "pull_request"])

    assert triggers == ["push", "pull_request"]


def test_extract_triggers_dict() -> None:
    """Test extracting triggers from dict."""
    parser = Parser(Path.cwd())
    triggers = parser._extract_triggers(
        {
            "push": {"branches": ["main"]},
            "pull_request": None,
            "workflow_dispatch": None,
        }
    )

    assert set(triggers) == {"push", "pull_request", "workflow_dispatch"}


def test_extract_triggers_empty() -> None:
    """Test extracting triggers from empty value."""
    parser = Parser(Path.cwd())
    triggers = parser._extract_triggers(None)

    assert triggers == []


# ============================================================================
# Permissions Parsing Tests
# ============================================================================


def test_parse_permissions_none() -> None:
    """Test parsing None permissions."""
    parser = Parser(Path.cwd())
    perms = parser._parse_permissions(None)

    assert perms is None


def test_parse_permissions_string() -> None:
    """Test parsing string permissions (read-all/write-all)."""
    parser = Parser(Path.cwd())
    perms = parser._parse_permissions("read-all")

    # Should return an empty Permissions object
    assert perms is not None


def test_parse_permissions_dict() -> None:
    """Test parsing dict permissions."""
    parser = Parser(Path.cwd())
    perms = parser._parse_permissions(
        {
            "contents": "read",
            "issues": "write",
            "pull_requests": "write",
        }
    )

    assert perms is not None
    assert perms.contents == PermissionLevel.READ
    assert perms.issues == PermissionLevel.WRITE
    assert perms.pull_requests == PermissionLevel.WRITE


# ============================================================================
# Job Parsing Tests
# ============================================================================


def test_parse_job_with_none_data() -> None:
    """Test parsing job with None data."""
    parser = Parser(Path.cwd())
    job = parser._parse_job("test", None, Path("test.yml"))

    assert job.name == "test"
    # No runs-on declared: record it as absent rather than inventing a runner,
    # which would corrupt the runner inventory the report is built from.
    assert job.runs_on == ""


def test_parse_job_needs_string_vs_list() -> None:
    """Test parsing job needs as string vs list."""
    parser = Parser(Path.cwd())

    # String needs
    job1 = parser._parse_job("test", {"needs": "build"}, Path("test.yml"))
    assert job1.needs == ["build"]

    # List needs
    job2 = parser._parse_job("test", {"needs": ["build", "lint"]}, Path("test.yml"))
    assert job2.needs == ["build", "lint"]


def test_parse_job_with_none_steps() -> None:
    """Test parsing job with None steps."""
    parser = Parser(Path.cwd())
    job = parser._parse_job(
        "test",
        {"steps": [None, {"uses": "actions/checkout@v4"}]},
        Path("test.yml"),
    )

    # Should skip None steps
    assert len(job.actions_used) == 1
    assert job.actions_used[0].repo == "checkout"


# ============================================================================
# Container/Services/Strategy Parsing Tests
# ============================================================================


def test_parse_container_none() -> None:
    """Test parsing None container."""
    parser = Parser(Path.cwd())
    container = parser._parse_container(None)

    assert container is None


def test_parse_container_string() -> None:
    """Test parsing container from string."""
    parser = Parser(Path.cwd())
    container = parser._parse_container("ubuntu:latest")

    assert container is not None
    assert container.image == "ubuntu:latest"


def test_parse_container_dict() -> None:
    """Test parsing container from dict."""
    parser = Parser(Path.cwd())
    container = parser._parse_container(
        {
            "image": "node:20",
            "credentials": {"username": "user", "password": "pass"},
            "env": {"NODE_ENV": "test"},
            "ports": [8080],
            "volumes": ["/tmp:/tmp"],
            "options": "--cpus 2",
        }
    )

    assert container is not None
    assert container.image == "node:20"
    assert container.credentials == {"username": "user", "password": "pass"}
    assert isinstance(container.env, dict)
    assert container.env["NODE_ENV"] == "test"
    assert container.ports == [8080]
    assert container.volumes == ["/tmp:/tmp"]
    assert container.options == "--cpus 2"


def test_parse_services_none() -> None:
    """Test parsing None services."""
    parser = Parser(Path.cwd())
    services = parser._parse_services(None)

    assert services == {}


def test_parse_services_string_image() -> None:
    """Test parsing service with string image."""
    parser = Parser(Path.cwd())
    services = parser._parse_services({"postgres": "postgres:15"})

    assert "postgres" in services
    assert services["postgres"].name == "postgres"
    assert services["postgres"].image == "postgres:15"


def test_parse_services_dict() -> None:
    """Test parsing service with dict config."""
    parser = Parser(Path.cwd())
    services = parser._parse_services(
        {
            "redis": {
                "image": "redis:alpine",
                "ports": [6379],
                "options": "--health-cmd 'redis-cli ping'",
            }
        }
    )

    assert "redis" in services
    assert services["redis"].image == "redis:alpine"
    assert services["redis"].ports == [6379]


def test_parse_strategy_none() -> None:
    """Test parsing None strategy."""
    parser = Parser(Path.cwd())
    strategy = parser._parse_strategy(None)

    assert strategy is None


def test_parse_strategy_matrix() -> None:
    """Test parsing strategy with matrix."""
    parser = Parser(Path.cwd())
    strategy = parser._parse_strategy(
        {
            "matrix": {"node-version": [18, 20], "os": ["ubuntu-latest", "windows-latest"]},
            "fail-fast": False,
            "max-parallel": 4,
        }
    )

    assert strategy is not None
    assert strategy.matrix == {"node-version": [18, 20], "os": ["ubuntu-latest", "windows-latest"]}
    assert strategy.fail_fast is False
    assert strategy.max_parallel == 4


# ============================================================================
# Action Manifest Parsing Tests
# ============================================================================


def test_parse_composite_action() -> None:
    """Test parsing a composite action."""
    parser = Parser(FIXTURES_DIR)
    action = parser.parse_action(FIXTURES_DIR / "composite-action.yml")

    assert action.name == "Composite Action"
    assert action.description == "A composite action example"
    assert action.author == "Test Author"
    assert action.is_composite is True
    assert action.is_docker is False
    assert action.is_javascript is False

    # Check inputs
    assert "message" in action.inputs
    assert action.inputs["message"].required is True
    assert "debug" in action.inputs
    assert action.inputs["debug"].required is False
    assert action.inputs["debug"].default == "false"

    # Check outputs
    assert "result" in action.outputs
    assert action.outputs["result"].description == "Action result"

    # Check branding
    assert action.branding is not None


def test_parse_docker_action() -> None:
    """Test parsing a Docker action."""
    parser = Parser(FIXTURES_DIR)
    action = parser.parse_action(FIXTURES_DIR / "docker-action.yml")

    assert action.name == "Docker Action"
    assert action.is_docker is True
    assert action.is_composite is False
    assert action.is_javascript is False

    # Check inputs
    assert "dockerfile" in action.inputs
    assert action.inputs["dockerfile"].default == "Dockerfile"

    # Check outputs
    assert "image-id" in action.outputs


def test_parse_javascript_action() -> None:
    """Test parsing a JavaScript action."""
    parser = Parser(FIXTURES_DIR)
    action = parser.parse_action(FIXTURES_DIR / "javascript-action.yml")

    assert action.name == "JavaScript Action"
    assert action.is_javascript is True
    assert action.is_composite is False
    assert action.is_docker is False

    # Check runs config
    assert action.runs["using"] == "node20"
    assert action.runs["main"] == "dist/index.js"


def test_parse_action_with_various_defaults() -> None:
    """Test parsing action with different input default types."""
    parser = Parser(FIXTURES_DIR)
    action = parser.parse_action(FIXTURES_DIR / "action-with-defaults.yml")

    assert action.name == "Action with Various Defaults"

    # String default
    assert action.inputs["string-input"].default == "hello"

    # Boolean default
    assert action.inputs["boolean-input"].default is True

    # Number default
    assert action.inputs["number-input"].default == 42

    # No default
    assert action.inputs["no-default"].required is True


def test_parse_action_empty_inputs_outputs() -> None:
    """Test parsing action with empty inputs/outputs."""
    parser = Parser(FIXTURES_DIR)
    action = parser.parse_action(FIXTURES_DIR / "composite-action.yml")

    # Even if action has inputs/outputs, the parser should handle missing ones
    assert action.inputs is not None
    assert action.outputs is not None


def test_parse_empty_action() -> None:
    """Test parsing an empty action file raises error."""
    parser = Parser(FIXTURES_DIR)

    with pytest.raises(ValueError, match="Empty action file"):
        parser.parse_action(FIXTURES_DIR / "invalid-action.yml")


# ============================================================================
# Reusable Workflow Tests
# ============================================================================


def test_parse_reusable_workflow_caller() -> None:
    """Test parsing workflow that calls reusable workflows."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "reusable-workflow-caller.yml")

    assert workflow.name == "Reusable Workflow Caller"
    assert "call-workflow" in workflow.jobs
    assert "call-workflow-inherit" in workflow.jobs
    assert "call-local-workflow" in workflow.jobs

    # Test job with explicit secrets
    call_job = workflow.jobs["call-workflow"]
    assert call_job.uses == "owner/repo/.github/workflows/deploy.yml@v1"
    assert call_job.with_inputs["environment"] == "production"
    assert call_job.with_inputs["debug"] is False
    assert call_job.with_inputs["version"] == "1.2.3"
    assert call_job.secrets_passed is not None
    assert "deploy-token" in call_job.secrets_passed
    assert call_job.inherit_secrets is False

    # Verify reusable workflow tracked as action
    assert len(call_job.actions_used) == 1
    assert call_job.actions_used[0].type == ActionType.REUSABLE_WORKFLOW
    assert call_job.actions_used[0].owner == "owner"
    assert call_job.actions_used[0].repo == "repo"
    assert call_job.actions_used[0].path == ".github/workflows/deploy.yml"
    assert call_job.actions_used[0].ref == "v1"

    # Test job with inherited secrets
    inherit_job = workflow.jobs["call-workflow-inherit"]
    assert inherit_job.uses == "owner/repo/.github/workflows/test.yml@main"
    assert inherit_job.inherit_secrets is True
    assert inherit_job.secrets_passed is None

    # Test local reusable workflow
    local_job = workflow.jobs["call-local-workflow"]
    assert local_job.uses == "./.github/workflows/shared.yml"
    assert local_job.actions_used[0].type == ActionType.REUSABLE_WORKFLOW
    assert local_job.actions_used[0].path == "./.github/workflows/shared.yml"


def test_parse_job_with_outputs() -> None:
    """Test parsing job with outputs."""
    parser = Parser(FIXTURES_DIR)
    workflow = parser.parse_workflow(FIXTURES_DIR / "job-with-outputs.yml")

    assert "build" in workflow.jobs
    build_job = workflow.jobs["build"]

    assert build_job.outputs is not None
    assert "version" in build_job.outputs
    assert "artifact-url" in build_job.outputs
    assert "status" in build_job.outputs
    assert build_job.outputs["status"] == "success"


def test_parse_reusable_workflow_ref_local() -> None:
    """Test parsing local reusable workflow reference."""
    parser = Parser(Path.cwd())
    ref = parser._parse_reusable_workflow_ref("./.github/workflows/deploy.yml", Path("test.yml"))

    assert ref.type == ActionType.REUSABLE_WORKFLOW
    assert ref.path == "./.github/workflows/deploy.yml"


def test_parse_reusable_workflow_ref_github() -> None:
    """Test parsing GitHub reusable workflow reference."""
    parser = Parser(Path.cwd())
    ref = parser._parse_reusable_workflow_ref("actions/reusable/.github/workflows/build.yml@v1", Path("test.yml"))

    assert ref.type == ActionType.REUSABLE_WORKFLOW
    assert ref.owner == "actions"
    assert ref.repo == "reusable"
    assert ref.path == ".github/workflows/build.yml"
    assert ref.ref == "v1"


def test_parse_reusable_workflow_ref_invalid() -> None:
    """Test parsing invalid reusable workflow reference raises error."""
    parser = Parser(Path.cwd())

    with pytest.raises(ValueError, match="Invalid reusable workflow reference"):
        parser._parse_reusable_workflow_ref("invalid-workflow-ref", Path("test.yml"))


def test_parse_permissions_invalid_type(tmp_path: Path) -> None:
    """Test parsing permissions with invalid type."""
    parser = Parser(tmp_path)

    # Test with boolean (invalid type)
    result = parser._parse_permissions(True)
    assert result is None

    # Test with int (invalid type)
    result = parser._parse_permissions(123)
    assert result is None

    # Test with list (invalid type)
    result = parser._parse_permissions(["read", "write"])
    assert result is None


def test_parse_workflow_with_boolean_and_number_env(tmp_path: Path) -> None:
    """Test parsing workflow with boolean and number values in env."""
    workflow_file = tmp_path / "test.yml"
    workflow_file.write_text(
        """
name: Test
on: push
env:
    STRING_VAR: "hello"
    BOOL_VAR: true
    NUMBER_VAR: 42
    FLOAT_VAR: 3.14
jobs:
    test:
        runs-on: ubuntu-latest
        steps:
            - run: echo test
"""
    )

    parser = Parser(tmp_path)
    workflow = parser.parse_workflow(workflow_file)

    assert isinstance(workflow.env, dict)
    assert workflow.env["STRING_VAR"] == "hello"
    assert workflow.env["BOOL_VAR"] is True
    assert workflow.env["NUMBER_VAR"] == 42
    assert workflow.env["FLOAT_VAR"] == 3.14


def test_write_all_permissions_expand_to_write_on_every_scope() -> None:
    """`permissions: write-all` must not collapse to an empty Permissions().

    Returning a default Permissions() made the single most dangerous permission
    declaration byte-identical to declaring none at all, so it vanished from
    both the analysis counts and the rendered report.
    """
    parser = Parser(Path.cwd())
    perms = parser._parse_permissions("write-all")

    assert perms is not None
    assert perms.contents == PermissionLevel.WRITE
    assert perms.packages == PermissionLevel.WRITE
    assert all(value == PermissionLevel.WRITE for value in perms.model_dump().values())


def test_read_all_permissions_expand_to_read() -> None:
    """`permissions: read-all` expands to read on every scope."""
    perms = Parser(Path.cwd())._parse_permissions("read-all")

    assert perms is not None
    assert all(value == PermissionLevel.READ for value in perms.model_dump().values())


def test_unknown_string_permission_is_not_silently_accepted() -> None:
    """An unrecognized bare-string permission returns None rather than a lie."""
    assert Parser(Path.cwd())._parse_permissions("bogus-value") is None


def test_parse_action_content_handles_null_runs_block() -> None:
    """An action manifest with `runs:` present but null must not crash.

    data.get("runs", {}) returns None when the key exists with a null value,
    and None.get raised AttributeError on third-party manifests.
    """
    manifest = Parser(Path.cwd()).parse_action_content("name: x\nruns:\n", origin="test", default_name="x")

    assert manifest.name == "x"
    assert manifest.is_composite is False
    assert manifest.is_docker is False
    assert manifest.is_javascript is False


def test_reusable_workflow_declared_via_list_on_syntax() -> None:
    """`on: [workflow_call]` is valid syntax and must not crash the parser.

    The list form carries no inputs/outputs/secrets mapping, so the contract is
    legitimately None — but the workflow is still reusable.
    """
    parser = Parser(Path.cwd())
    path = FIXTURES_DIR / "basic-workflow.yml"
    data = {"name": "wf", "on": ["workflow_call"], "jobs": {}}

    triggers = parser._extract_triggers(data["on"])
    assert "workflow_call" in triggers

    # Exercise the full path through parse_workflow via a temp file.
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "w.yml"
        p.write_text("name: wf\non: [workflow_call]\njobs: {}\n")
        workflow = Parser(Path(d)).parse_workflow(p)

    assert workflow.is_reusable is True
    assert workflow.reusable_contract is None
    assert path.exists()  # fixtures dir still resolvable


def test_action_inputs_and_outputs_ignore_non_mapping_entries() -> None:
    """Scalar entries under inputs:/outputs: are skipped, not crashed on."""
    manifest = Parser(Path.cwd()).parse_action_content(
        "name: x\ninputs:\n  good:\n    description: ok\n  bad: just-a-string\n"
        "outputs:\n  good:\n    description: ok\n  bad: just-a-string\n",
        origin="test",
        default_name="x",
    )

    assert set(manifest.inputs) == {"good"}
    assert set(manifest.outputs) == {"good"}


def test_hyphenated_permission_scopes_are_mapped_to_model_fields() -> None:
    """GitHub Actions spells scopes with hyphens; the model uses snake_case.

    Passing the hyphenated key straight to Permissions left it unmatched, and
    pydantic drops unknown fields silently -- so `id-token: write` read as
    "not granted". id-token is the OIDC scope, so that silence mattered.
    """
    perms = Parser(Path.cwd())._parse_permissions(
        {
            "contents": "read",
            "id-token": "write",
            "pull-requests": "write",
            "security-events": "write",
            "repository-projects": "read",
        }
    )

    assert perms is not None
    assert perms.contents == PermissionLevel.READ
    assert perms.id_token == PermissionLevel.WRITE
    assert perms.pull_requests == PermissionLevel.WRITE
    assert perms.security_events == PermissionLevel.WRITE
    assert perms.repository_projects == PermissionLevel.READ


def test_snake_case_permission_scopes_still_work() -> None:
    """The snake_case spelling keeps working after normalization."""
    perms = Parser(Path.cwd())._parse_permissions({"id_token": "write"})

    assert perms is not None
    assert perms.id_token == PermissionLevel.WRITE


def test_unknown_permission_scope_is_warned_not_silently_dropped(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unrecognized scope is reported rather than vanishing."""
    import logging

    with caplog.at_level(logging.WARNING):
        perms = Parser(Path.cwd())._parse_permissions({"contents": "read", "not-a-scope": "write"})

    assert perms is not None
    assert perms.contents == PermissionLevel.READ
    assert "not-a-scope" in caplog.text


def test_permission_scope_with_no_value_is_skipped() -> None:
    """`permissions:\\n  contents:` parses the scope as None and is skipped.

    An empty value is not a level; treating it as one would raise on
    PermissionLevel(None).
    """
    perms = Parser(Path.cwd())._parse_permissions({"contents": None, "issues": "write"})

    assert perms is not None
    assert perms.contents is None
    assert perms.issues == PermissionLevel.WRITE


# ============================================================================
# Real-world syntax, composite references, thread safety, symlinked roots
# ============================================================================

_REAL_WORLD_CASES: dict[str, tuple[str, Callable[[WorkflowMeta], bool]]] = {
    "continue_on_error_expression": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    continue-on-error: ${{ matrix.experimental }}\n"
        "    steps:\n      - run: echo\n",
        lambda w: w.jobs["t"].continue_on_error == "${{ matrix.experimental }}",
    ),
    "timeout_expression": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    timeout-minutes: ${{ inputs.t }}\n"
        "    steps:\n      - run: echo\n",
        lambda w: w.jobs["t"].timeout_minutes == "${{ inputs.t }}",
    ),
    "runs_on_group": (
        "jobs:\n  t:\n    runs-on:\n      group: my-runners\n      labels: [linux]\n    steps:\n      - run: echo\n",
        lambda w: w.jobs["t"].runs_on == {"group": "my-runners", "labels": ["linux"]},
    ),
    "service_port_mapping": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    services:\n      pg:\n        image: postgres\n"
        "        ports:\n          - 5432:5432\n          - 6379\n    steps:\n      - run: echo\n",
        lambda w: w.jobs["t"].services["pg"].ports == ["5432:5432", 6379],
    ),
    "fail_fast_expression": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    strategy:\n      fail-fast: ${{ github.event_name == 'push' }}\n"
        "      matrix: {a: [1]}\n    steps:\n      - run: echo\n",
        lambda w: (
            w.jobs["t"].strategy is not None and w.jobs["t"].strategy.fail_fast == "${{ github.event_name == 'push' }}"
        ),
    ),
    "matrix_expression": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    strategy:\n      matrix: ${{ fromJSON(needs.a.outputs.m) }}\n"
        "    steps:\n      - run: echo\n",
        lambda w: (
            w.jobs["t"].strategy is not None and w.jobs["t"].strategy.matrix == "${{ fromJSON(needs.a.outputs.m) }}"
        ),
    ),
    "job_env_expression": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    env: ${{ fromJSON(inputs.env) }}\n"
        "    steps:\n      - run: echo\n",
        lambda w: w.jobs["t"].env_vars == "${{ fromJSON(inputs.env) }}",
    ),
    "workflow_env_null_value": (
        "env:\n  FOO:\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo\n",
        lambda w: w.env == {"FOO": None},
    ),
}


@pytest.mark.parametrize("case", sorted(_REAL_WORLD_CASES))
def test_parser_accepts_valid_github_actions_syntax(case: str, tmp_path: Path) -> None:
    """Valid syntax the models used to reject parses and keeps its value verbatim.

    Each of these raised ValidationError before, and a workflow that failed to
    parse escaped every policy rule.
    """
    body, check = _REAL_WORLD_CASES[case]
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text("on: push\n" + body)

    workflow = Parser(tmp_path).parse_workflow(workflow_file)

    assert check(workflow)


def test_parse_workflow_rejects_non_mapping_document(tmp_path: Path) -> None:
    """A YAML list is not a workflow; the error names the problem instead of an AttributeError."""
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text("- a\n- b\n")

    with pytest.raises(ValueError, match="must contain a YAML mapping"):
        Parser(tmp_path).parse_workflow(workflow_file)


def test_plain_dates_load_as_the_strings_github_reads(tmp_path: Path) -> None:
    """GitHub has no timestamp type; a date in a string field failed the whole workflow."""
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text(
        "name: 2024-01-01\non: push\nenv:\n  RELEASE: 2024-01-02\n"
        "jobs:\n  j:\n    runs-on: 2024-01-03\n    env:\n      AT: 2024-01-04T10:00:00Z\n"
        "    steps:\n      - run: echo\n"
    )

    workflow = Parser(tmp_path).parse_workflow(workflow_file)

    assert workflow.name == "2024-01-01"
    assert workflow.env == {"RELEASE": "2024-01-02"}
    assert workflow.jobs["j"].runs_on == "2024-01-03"
    assert workflow.jobs["j"].env_vars == {"AT": "2024-01-04T10:00:00Z"}


@pytest.mark.parametrize("tag", ["!!pairs", "!!omap"])
def test_tagged_step_lists_are_read_as_github_reads_them(tmp_path: Path, tag: str) -> None:
    """GitHub ignores a collection's tag; a tagged step list still runs its actions."""
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text(
        f"on: push\njobs:\n  j:\n    runs-on: ubuntu-latest\n    steps: {tag}\n"
        "      - uses: evil/action@main\n      - run: echo ${{ secrets.HIDDEN }}\n"
    )

    job = Parser(tmp_path).parse_workflow(workflow_file).jobs["j"]

    assert [(a.owner, a.repo, a.ref) for a in job.actions_used] == [("evil", "action", "main")]
    assert job.secrets_used == {"HIDDEN"}


def test_a_tagged_set_is_read_as_a_mapping() -> None:
    """`!!set {A}` is a mapping of A to null to GitHub, not a Python set."""
    assert Parser._load("env: !!set {A, B}\n") == {"env": {"A": None, "B": None}}


def test_binary_scalars_are_refused_as_github_refuses_them() -> None:
    """`!!binary` is outside the core schema GitHub reads; non-UTF-8 bytes broke the report."""
    with pytest.raises(ConstructorError, match="tag:yaml.org,2002:binary"):
        Parser._load("x: !!binary /w==\n")


def test_composite_action_records_step_references() -> None:
    """A composite action's step `uses:` are recorded so policy can follow them."""
    manifest = Parser(Path.cwd()).parse_action_content(
        "name: setup\nruns:\n  using: composite\n  steps:\n    - run: echo\n"
        "    - uses: evil/action@main\n    - uses: ./.github/actions/inner\n",
        origin=".github/actions/setup/action.yml",
    )

    assert [a.canonical_key() for a in manifest.actions_used] == [
        "evil/action@main",
        "local:./.github/actions/inner",
    ]


def test_non_composite_action_records_no_step_references() -> None:
    """Only composite actions run other actions."""
    manifest = Parser(Path.cwd()).parse_action_content(
        "name: js\nruns:\n  using: node20\n  main: index.js\n", origin="action.yml"
    )

    assert manifest.actions_used == []


def test_parser_is_safe_to_share_across_threads() -> None:
    """The resolver calls one Parser from a thread pool; each parse returns its own document.

    A shared ruamel YAML instance made about half of these fail or return
    another manifest's inputs at 4 workers.
    """
    parser = Parser(Path.cwd())

    def manifest(i: int) -> str:
        inputs = "".join(f"  in{j}:\n    description: input {j} of action {i}\n" for j in range(20))
        return f"name: action-{i}\ninputs:\n{inputs}runs:\n  using: node20\n  main: x.js\n"

    def parse(i: int) -> tuple[str, int, bool]:
        result = parser.parse_action_content(manifest(i), origin=str(i))
        own = all((v.description or "").endswith(f"of action {i}") for v in result.inputs.values())
        return result.name, len(result.inputs), own

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(parse, range(200)))

    assert results == [(f"action-{i}", 20, True) for i in range(200)]


def test_parser_accepts_repository_reached_through_symlink(tmp_path: Path) -> None:
    """A repo path containing a symlink resolves to the same relative workflow path."""
    real = tmp_path / "real"
    workflows = real / ".github" / "workflows"
    workflows.mkdir(parents=True)
    workflow_file = workflows / "ci.yml"
    workflow_file.write_text("on: push\njobs: {}\n")
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)

    parser = Parser(link)

    assert parser.parse_workflow(link / ".github" / "workflows" / "ci.yml").path == ".github/workflows/ci.yml"
    assert parser.parse_workflow(workflow_file).path == ".github/workflows/ci.yml"


def test_secret_extraction_covers_every_expression_form(tmp_path: Path) -> None:
    """Fallbacks, index syntax, toJSON(secrets) and workflow-level env all count."""
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text(
        "on: push\n"
        "env:\n  TOP: ${{ secrets.TOP_LEVEL }}\n"
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n"
        "      - run: echo\n        env:\n"
        "          A: ${{ secrets.DEPLOY_KEY || github.token }}\n"
        "          B: ${{ secrets['NPM_TOKEN'] }}\n"
        "      - run: echo '${{ toJSON(secrets) }}'\n"
        "      - run: echo\n        with:\n          args: ['${{ secrets.IN_LIST }}']\n"
    )

    workflow = Parser(tmp_path).parse_workflow(workflow_file)

    assert workflow.secrets_used == {"TOP_LEVEL", "DEPLOY_KEY", "NPM_TOKEN", "IN_LIST", "*"}


def test_string_literals_in_expressions_are_not_secret_references() -> None:
    """`'secrets.X'` and `'toJSON(secrets)'` are text; indexed and argument references still count."""
    content = {
        "A": "${{ 'secrets.FAKE' }}",
        "B": "${{ 'toJSON(secrets)' }}",
        "C": "${{ 'it''s secrets.QUOTED' }}",
        "D": "${{ secrets['REAL'] }}",
        "E": "${{ format('{0}', secrets.ALSO) }}",
        "F": "${{ TOJSON(secrets) }}",
    }

    assert Parser(Path.cwd())._extract_secrets(content) == {"REAL", "ALSO", "*"}


def test_only_the_root_secrets_context_counts() -> None:
    """A property named `secrets` on another object (webhook data) is not the secrets context."""
    content = {
        "A": "${{ github.event.client_payload.secrets.TOKEN }}",
        "B": "${{ github.event.client_payload.secrets['KEY'] }}",
        "C": "${{ fromJSON(inputs.cfg).secrets.X || secrets.ROOT }}",
        "D": "${{ github.event.client_payload. secrets.SPACED }}",
        "E": "${{ github.event.client_payload .\n secrets['SPACED_KEY'] }}",
        "F": "${{ secrets . ALSO_ROOT }}",
    }

    assert Parser(Path.cwd())._extract_secrets(content) == {"ROOT", "ALSO_ROOT"}


def test_expression_scan_finds_bodies_as_the_regex_did() -> None:
    """Leftmost, non-overlapping, closed at the first `}}`; unclosed tails are dropped."""
    text = "${{}} a ${{ x ${{ secrets.A }} b ${{ secrets.B }}} c ${{ unclosed"

    assert list(_expressions(text)) == ["", " x ${{ secrets.A ", " secrets.B "]


@pytest.mark.parametrize(
    ("text", "bodies"),
    [
        pytest.param("${{ '}} ${{ x }}' }}", [" '}} ${{ x }}' "], id="close-inside-a-literal"),
        pytest.param("${{ 'it''s }}' }} ${{ y }}", [" 'it''s }}' ", " y "], id="doubled-quote"),
        pytest.param("${{ 'a' }}${{ 'b' }}", [" 'a' ", " 'b' "], id="adjacent"),
        pytest.param("${{ 'never closed }} ${{ y }}", [], id="unclosed-literal"),
    ],
)
def test_an_expression_ends_at_the_first_close_outside_a_string(text: str, bodies: list[str]) -> None:
    """As GitHub's TemplateReader reads it; an unclosed expression makes the scalar literal text."""
    assert list(_expressions(text)) == bodies


def test_a_close_inside_a_string_literal_reads_no_secret() -> None:
    """`'}} ${{ secrets.FAKE }}'` is text inside one expression, not a second expression."""
    content = {
        "A": "${{ '}} ${{ secrets.FAKE }}' }}",
        "B": "${{ 'it''s }}' || secrets.REAL }}",
    }

    assert Parser(Path.cwd())._extract_secrets(content) == {"REAL"}


def test_string_literals_are_scanned_in_linear_time() -> None:
    """Many closed expressions, then quotes that never close, are each passed once."""
    text = "${{ 'a''b' }} " * 30_000 + "${{ " + "''" * 100_000 + "'"
    started = time.perf_counter()

    assert len(list(_expressions(text))) == 30_000
    assert time.perf_counter() - started < 1.0


def test_aliases_that_expand_past_githubs_node_limit_are_refused() -> None:
    """Each level of `aN: &aN [*aPrev, *aPrev]` doubles; 841 bytes wrote a 1 GB workflows.json."""
    lines = ["a0: &a0 [x]"] + [f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, 31)]
    started = time.perf_counter()

    with pytest.raises(ValueError, match="limit of 50,000 YAML nodes"):
        Parser._load("\n".join(lines))
    assert time.perf_counter() - started < 1.0


def test_a_long_scalar_aliased_past_githubs_size_limit_is_refused() -> None:
    """5,300 aliases of a 1,000-character string are 5.3 MB of text from 22 KB of YAML."""
    document = "s: &s " + "x" * 1000 + "\nl: [" + ", ".join(["*s"] * 5300) + "]\n"

    with pytest.raises(ValueError, match="limit of 5,242,880 characters"):
        Parser._load(document)


@pytest.mark.parametrize("document", ["l: &l [*l]\n", "m: &m {self: *m}\n"])
def test_a_recursive_alias_is_refused(document: str) -> None:
    """It never finishes expanding; the report writer crashed on it and aborted the scan."""
    with pytest.raises(ValueError, match="refers to a collection that contains it"):
        Parser._load(document)


def test_an_integer_too_long_to_write_is_refused() -> None:
    """Python reads a hex integer of any length but cannot write past 4300 digits as text."""
    with pytest.raises(ValueError, match="digits; not read"):
        Parser._load("i: 0x" + "F" * 5000 + "\n")


def test_githubs_limits_are_inclusive() -> None:
    """A document at a limit loads; one more node or character is refused."""
    # {"l": [...]} is two nodes for the mapping, one for its key and two for the list.
    _check_expansion({"l": ["x"] * 49_995})
    with pytest.raises(ValueError, match="YAML nodes"):
        _check_expansion({"l": ["x"] * 49_996})
    # The key "l" is one character; 5,120 items of 1,024 make 5 MiB more.
    _check_expansion({"l": ["x" * 1024] * 5119 + ["x" * 1023]})
    with pytest.raises(ValueError, match="characters"):
        _check_expansion({"l": ["x" * 1024] * 5120})


def test_a_sequence_used_as_a_key_counts_its_items() -> None:
    """ruamel loads `? [a, b]` as a tuple key; its items are written out like a list's."""
    # The mapping is two nodes, the value one, the tuple two plus its items.
    _check_expansion({("x",) * 49_995: "v"})
    with pytest.raises(ValueError, match="YAML nodes"):
        _check_expansion({("x",) * 49_996: "v"})


def test_anchors_within_githubs_limits_load() -> None:
    """Reusing an anchor is valid workflow YAML; only its expansion is bounded."""
    data = Parser._load("d: &d {runs-on: x}\na: *d\nb: *d\n")

    assert data["a"] == data["b"] == {"runs-on": "x"}


def test_unclosed_expressions_are_scanned_in_linear_time() -> None:
    """300 KB of unclosed `${{` returns at once; the lazy regex was quadratic (~15 s at 64 KB)."""
    started = time.perf_counter()

    assert Parser(Path.cwd())._extract_secrets("${{" * 100_000) == set()
    assert time.perf_counter() - started < 1.0


@pytest.mark.parametrize("scope", ["attestations", "discussions", "models"])
def test_newer_permission_scopes_are_kept(scope: str, tmp_path: Path) -> None:
    """Scopes GitHub added later are parsed instead of dropped as unrecognised."""
    workflow_file = tmp_path / "w.yml"
    workflow_file.write_text(f"on: push\npermissions:\n  {scope}: read\njobs: {{}}\n")

    workflow = Parser(tmp_path).parse_workflow(workflow_file)

    assert workflow.permissions is not None
    assert getattr(workflow.permissions, scope) == PermissionLevel.READ
