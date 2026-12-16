"""Tests for renderer."""

import json
import re
from pathlib import Path

from ghaw_auditor.models import ActionManifest, JobMeta, Violation, WorkflowMeta
from ghaw_auditor.renderer import MARKDOWNLINT_HTML, Renderer


def test_renderer_initialization(tmp_path: Path) -> None:
    """Test renderer initialization."""
    renderer = Renderer(tmp_path)
    assert renderer.output_dir == tmp_path
    assert renderer.output_dir.exists()


def test_render_json(tmp_path: Path) -> None:
    """Test JSON rendering."""
    renderer = Renderer(tmp_path)

    workflows = {
        "test.yml": WorkflowMeta(
            name="Test",
            path="test.yml",
            triggers=["push"],
            jobs={"test": JobMeta(name="test", runs_on="ubuntu-latest")},
        )
    }

    actions = {
        "actions/checkout@v4": ActionManifest(
            name="Checkout",
            description="Checkout code",
        )
    }

    violations: list[Violation] = [
        {
            "workflow": "test.yml",
            "rule": "test_rule",
            "severity": "error",
            "message": "Test violation",
        }
    ]

    renderer.render_json(workflows, actions, violations)

    # Check files exist
    assert (tmp_path / "workflows.json").exists()
    assert (tmp_path / "actions.json").exists()
    assert (tmp_path / "violations.json").exists()

    # Verify JSON content
    with open(tmp_path / "workflows.json") as f:
        data = json.load(f)
        assert "test.yml" in data
        assert data["test.yml"]["name"] == "Test"

    with open(tmp_path / "actions.json") as f:
        data = json.load(f)
        assert "actions/checkout@v4" in data

    with open(tmp_path / "violations.json") as f:
        data = json.load(f)
        assert len(data) == 1
        assert data[0]["rule"] == "test_rule"


def test_render_markdown(tmp_path: Path) -> None:
    """Test Markdown rendering."""
    renderer = Renderer(tmp_path)

    workflows = {
        "test.yml": WorkflowMeta(
            name="Test Workflow",
            path="test.yml",
            triggers=["push", "pull_request"],
            jobs={"test": JobMeta(name="test", runs_on="ubuntu-latest")},
        )
    }

    actions = {
        "actions/checkout@v4": ActionManifest(
            name="Checkout",
            description="Checkout repository",
        )
    }

    violations: list[Violation] = [
        {
            "workflow": "test.yml",
            "rule": "require_pinned_actions",
            "severity": "error",
            "message": "Action not pinned to SHA",
        }
    ]

    analysis = {
        "total_jobs": 1,
        "reusable_workflows": 0,
        "triggers": {"push": 1, "pull_request": 1},
        "runners": {"ubuntu-latest": 1},
        "secrets": {"total_unique_secrets": 0, "secrets": []},
    }

    renderer.render_markdown(workflows, actions, violations, analysis)

    report_file = tmp_path / "report.md"
    assert report_file.exists()

    content = report_file.read_text()
    assert "# GitHub Actions & Workflows Audit Report" in content
    assert "Test Workflow" in content
    assert "Checkout" in content
    assert "require_pinned_actions" in content
    assert "push" in content
    assert "pull_request" in content


def test_render_empty_data(tmp_path: Path) -> None:
    """Test rendering with empty data."""
    renderer = Renderer(tmp_path)

    renderer.render_json({}, {}, [])

    assert (tmp_path / "workflows.json").exists()
    assert (tmp_path / "actions.json").exists()
    assert (tmp_path / "violations.json").exists()

    with open(tmp_path / "workflows.json") as f:
        assert json.load(f) == {}

    with open(tmp_path / "violations.json") as f:
        assert json.load(f) == []


def test_render_markdown_with_actions_used(tmp_path: Path) -> None:
    """Test Markdown rendering with job actions_used."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    # Create a job with actions_used
    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        source_file="test.yml",
    )

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        actions_used=[action_ref],
    )

    workflows = {
        "test.yml": WorkflowMeta(
            name="Test Workflow",
            path="test.yml",
            triggers=["push"],
            jobs={"test": job},
        )
    }

    renderer.render_markdown(workflows, {}, [], {})

    report_file = tmp_path / "report.md"
    assert report_file.exists()

    content = report_file.read_text()
    # The action is not in the inventory, so there is no anchor to link to.
    assert "Actions used:" in content
    assert "    - `actions/checkout` (GitHub)\n" in content
    assert "](#action-" not in content


def test_render_markdown_with_secrets(tmp_path: Path) -> None:
    """Test Markdown rendering with secrets."""
    renderer = Renderer(tmp_path)

    workflows = {
        "test.yml": WorkflowMeta(
            name="Test Workflow",
            path="test.yml",
            triggers=["push"],
            jobs={},
        )
    }

    analysis = {
        "total_jobs": 0,
        "reusable_workflows": 0,
        "secrets": {
            "total_unique_secrets": 2,
            "secrets": ["API_KEY", "DATABASE_URL"],
        },
    }

    renderer.render_markdown(workflows, {}, [], analysis)

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should render secrets
    assert "API_KEY" in content
    assert "DATABASE_URL" in content


def test_render_markdown_with_action_inputs(tmp_path: Path) -> None:
    """Test Markdown rendering with action inputs."""
    from ghaw_auditor.models import ActionInput

    renderer = Renderer(tmp_path)

    action = ActionManifest(
        name="Test Action",
        description="A test action",
        inputs={
            "token": ActionInput(
                name="token",
                description="GitHub token",
                required=True,
            ),
            "debug": ActionInput(
                name="debug",
                description="Enable debug mode",
                required=False,
            ),
        },
    )

    renderer.render_markdown({}, {"test/action@v1": action}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should render inputs with required/optional status
    assert "token" in content
    assert "required" in content
    assert "debug" in content
    assert "optional" in content
    assert "GitHub token" in content
    assert "Enable debug mode" in content


def test_render_markdown_with_action_anchors(tmp_path: Path) -> None:
    """Test that action anchors are created for linking."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        resolved_sha="abc123",
        source_file="test.yml",
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={},
        actions_used=[action_ref],
    )

    action = ActionManifest(
        name="Checkout",
        description="Checkout code",
    )

    renderer.render_markdown({"test.yml": workflow}, {"actions/checkout@abc123": action}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should have anchor tag
    assert '<a id="action-actions-checkout-abc123"></a>' in content


def test_render_markdown_with_repo_urls(tmp_path: Path) -> None:
    """Test that GitHub action repository URLs are included."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="setup-node",
        ref="v4",
        resolved_sha="def456",
        source_file="test.yml",
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={},
        actions_used=[action_ref],
    )

    action = ActionManifest(
        name="Setup Node",
        description="Setup Node.js",
    )

    renderer.render_markdown({"test.yml": workflow}, {"actions/setup-node@def456": action}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should have repository link
    assert "https://github.com/actions/setup-node" in content
    assert "[`actions/setup-node`](https://github.com/actions/setup-node)" in content


def test_render_markdown_with_details_tags(tmp_path: Path) -> None:
    """Test that inputs are wrapped in details tags."""
    from ghaw_auditor.models import ActionInput, ActionRef, ActionType

    renderer = Renderer(tmp_path)

    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        source_file="test.yml",
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={},
        actions_used=[action_ref],
    )

    action = ActionManifest(
        name="Checkout",
        description="Checkout code",
        inputs={
            "token": ActionInput(
                name="token",
                description="GitHub token",
                required=False,
            ),
        },
    )

    renderer.render_markdown({"test.yml": workflow}, {"actions/checkout@v4": action}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should have details tags
    assert "<details>" in content
    assert "<summary><b>Inputs</b></summary>" in content
    assert "</details>" in content


def test_render_markdown_with_job_action_links(tmp_path: Path) -> None:
    """Test that job actions are linked to inventory."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        source_file="test.yml",
    )

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        actions_used=[action_ref],
    )

    workflow = WorkflowMeta(
        name="CI",
        path="ci.yml",
        triggers=["push"],
        jobs={"test": job},
        actions_used=[action_ref],
    )

    action = ActionManifest(
        name="Checkout",
        description="Checkout code",
    )

    renderer.render_markdown({"ci.yml": workflow}, {"actions/checkout@v4": action}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should have action link in jobs section
    assert "Actions used:" in content
    assert "[`actions/checkout`](#action-actions-checkout-v4) (GitHub)" in content


def test_anchors_keep_the_ref_and_number_repeats() -> None:
    """Every key gets its own id: the ref is kept, and a lossy collision is numbered."""
    keys = [
        "actions/checkout@abc123",
        "actions/checkout@v4",
        "local:./sync-labels",
        "docker:docker://alpine:3.8",
        "a-b/c@v1",
        "a/b-c@v1",
    ]

    assert Renderer._anchors("action", keys) == {
        "actions/checkout@abc123": "action-actions-checkout-abc123",
        "actions/checkout@v4": "action-actions-checkout-v4",
        "local:./sync-labels": "action-local-sync-labels",
        "docker:docker://alpine:3.8": "action-docker-docker-alpine-3-8",
        "a-b/c@v1": "action-a-b-c-v1",
        "a/b-c@v1": "action-a-b-c-v1-2",
    }


def test_report_links_resolve_to_the_entry_they_name(tmp_path: Path) -> None:
    """Each link targets an id the report writes, and the right one (markdownlint MD051).

    Two refs of one action shared one id, and "Used in Workflows" linked to a
    slug guessed from the workflow name, which two workflows of one name share.
    """
    from ghaw_auditor.models import ActionRef, ActionType

    v3 = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v3", source_file="a.yml")
    v4 = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="b.yml")
    job_a = JobMeta(name="build", runs_on="ubuntu-latest", actions_used=[v3])
    job_b = JobMeta(name="build", runs_on="ubuntu-latest", actions_used=[v4])
    workflows = {
        "a.yml": WorkflowMeta(name="CI", path="a.yml", jobs={"build": job_a}, actions_used=[v3, v4]),
        "b.yml": WorkflowMeta(name="CI", path="b.yml", jobs={"build": job_b}, actions_used=[v4]),
    }
    actions = {
        v3.canonical_key(): ActionManifest(name="Checkout"),
        v4.canonical_key(): ActionManifest(name="Checkout"),
    }

    Renderer(tmp_path).render_markdown(workflows, actions, [], {})

    report = (tmp_path / "report.md").read_text()
    ids = set(re.findall(r'<a id="([^"]+)"></a>', report))
    fragments = set(re.findall(r"\]\(#([^)]+)\)", report))
    assert ids == {"workflow-a-yml", "workflow-b-yml", "action-actions-checkout-v3", "action-actions-checkout-v4"}
    assert fragments == ids
    assert "- [CI](#workflow-a-yml) (`a.yml`)" in report
    assert "- [CI](#workflow-b-yml) (`b.yml`)" in report


def test_get_action_repo_url() -> None:
    """Test repository URL generation."""
    from ghaw_auditor.models import ActionRef, ActionType

    # GitHub action
    github_action = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        source_file="test.yml",
    )
    assert Renderer._get_action_repo_url(github_action) == "https://github.com/actions/checkout"

    # Local action (no URL)
    local_action = ActionRef(
        type=ActionType.LOCAL,
        path="./my-action",
        source_file="test.yml",
    )
    assert Renderer._get_action_repo_url(local_action) is None

    # Docker action (no URL)
    docker_action = ActionRef(
        type=ActionType.DOCKER,
        path="docker://alpine:3.8",
        source_file="test.yml",
    )
    assert Renderer._get_action_repo_url(docker_action) is None


def test_render_markdown_with_docker_action(tmp_path: Path) -> None:
    """Test Markdown rendering with Docker action in jobs."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    docker_action = ActionRef(
        type=ActionType.DOCKER,
        path="docker://alpine:3.8",
        source_file="test.yml",
    )

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        actions_used=[docker_action],
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={"test": job},
    )

    renderer.render_markdown({"test.yml": workflow}, {}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should show Docker action with correct type label
    assert "Actions used:" in content
    assert "(Docker)" in content
    assert "docker://alpine:3.8" in content


def test_render_markdown_with_reusable_workflow(tmp_path: Path) -> None:
    """Test Markdown rendering with reusable workflow in jobs."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    reusable_wf = ActionRef(
        type=ActionType.REUSABLE_WORKFLOW,
        owner="org",
        repo="workflows",
        path=".github/workflows/reusable.yml",
        ref="main",
        source_file="test.yml",
    )

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        actions_used=[reusable_wf],
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={"test": job},
    )

    renderer.render_markdown({"test.yml": workflow}, {}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should show reusable workflow with correct type label
    assert "Actions used:" in content
    assert "(Reusable Workflow)" in content
    assert ".github/workflows/reusable.yml" in content


def test_render_markdown_with_docker_action_in_inventory(tmp_path: Path) -> None:
    """Test Markdown rendering with Docker action in inventory."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    docker_action_ref = ActionRef(
        type=ActionType.DOCKER,
        path="docker://node:18-alpine",
        source_file="test.yml",
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={},
        actions_used=[docker_action_ref],
    )

    action_manifest = ActionManifest(
        name="Node Alpine",
        description="Node.js on Alpine Linux",
    )

    renderer.render_markdown({"test.yml": workflow}, {"docker:docker://node:18-alpine": action_manifest}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Docker actions shouldn't have repository links or Local Action type
    assert "**Repository:**" not in content or "node:18-alpine" not in content
    assert "Node Alpine" in content


def test_render_markdown_with_local_action_without_path(tmp_path: Path) -> None:
    """Test Markdown rendering with LOCAL action that has no path."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    local_action = ActionRef(
        type=ActionType.LOCAL,
        path=None,
        source_file="test.yml",
    )

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        actions_used=[local_action],
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={"test": job},
    )

    renderer.render_markdown({"test.yml": workflow}, {}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should show "local" as display name when path is None; nothing to link to
    assert "Actions used:" in content
    assert "    - `local` (Local)\n" in content


def test_render_markdown_with_local_action_in_inventory(tmp_path: Path) -> None:
    """Test Markdown rendering with LOCAL action in inventory showing Type label."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    local_action_ref = ActionRef(
        type=ActionType.LOCAL,
        path="./my-custom-action",
        source_file="test.yml",
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={},
        actions_used=[local_action_ref],
    )

    action_manifest = ActionManifest(
        name="My Custom Action",
        description="A custom local action",
    )

    renderer.render_markdown({"test.yml": workflow}, {"local:./my-custom-action": action_manifest}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Local actions should have "Type: Local Action" label
    assert "**Type:** Local Action" in content
    assert "My Custom Action" in content


def test_render_markdown_with_job_permissions(tmp_path: Path) -> None:
    """Test Markdown rendering with job permissions."""
    from ghaw_auditor.models import PermissionLevel, Permissions

    renderer = Renderer(tmp_path)

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        permissions=Permissions(
            contents=PermissionLevel.READ,
            issues=PermissionLevel.WRITE,
            security_events=PermissionLevel.WRITE,
        ),
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={"test": job},
    )

    renderer.render_markdown({"test.yml": workflow}, {}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should show permissions
    assert "Permissions:" in content
    assert "`contents`: read" in content
    assert "`issues`: write" in content
    assert "`security-events`: write" in content


def test_render_markdown_without_job_permissions(tmp_path: Path) -> None:
    """Test Markdown rendering with job that has no permissions set."""
    renderer = Renderer(tmp_path)

    job = JobMeta(
        name="test",
        runs_on="ubuntu-latest",
        permissions=None,
    )

    workflow = WorkflowMeta(
        name="Test",
        path="test.yml",
        triggers=["push"],
        jobs={"test": job},
    )

    renderer.render_markdown({"test.yml": workflow}, {}, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should not show permissions section
    assert "Permissions:" not in content


def test_render_markdown_with_workflows_using_action(tmp_path: Path) -> None:
    """Test that actions show which workflows use them."""
    from ghaw_auditor.models import ActionRef, ActionType

    renderer = Renderer(tmp_path)

    # Create an action reference
    action_ref = ActionRef(
        type=ActionType.GITHUB,
        owner="actions",
        repo="checkout",
        ref="v4",
        source_file=".github/workflows/ci.yml",
    )

    # Create two workflows that use the same action
    workflow1 = WorkflowMeta(
        name="CI Workflow",
        path=".github/workflows/ci.yml",
        triggers=["push"],
        actions_used=[action_ref],
    )

    workflow2 = WorkflowMeta(
        name="Deploy Workflow",
        path=".github/workflows/deploy.yml",
        triggers=["push"],
        actions_used=[action_ref],
    )

    # Create the action manifest
    action = ActionManifest(
        name="Checkout",
        description="Checkout repository",
    )

    workflows = {
        ".github/workflows/ci.yml": workflow1,
        ".github/workflows/deploy.yml": workflow2,
    }
    actions = {"actions/checkout@v4": action}

    renderer.render_markdown(workflows, actions, [], {})

    report_file = tmp_path / "report.md"
    content = report_file.read_text()

    # Should show "Used in Workflows" section
    assert "Used in Workflows" in content
    assert "CI Workflow" in content
    assert "Deploy Workflow" in content
    assert ".github/workflows/ci.yml" in content
    assert ".github/workflows/deploy.yml" in content
    # Should link to the anchor on each workflow's heading
    assert '<a id="workflow-github-workflows-ci-yml"></a>' in content
    assert "[CI Workflow](#workflow-github-workflows-ci-yml)" in content
    assert "[Deploy Workflow](#workflow-github-workflows-deploy-yml)" in content


def test_markdown_report_flags_actions_missing_a_description(tmp_path: Path) -> None:
    """Resolved actions without a description are surfaced in the analysis."""
    renderer = Renderer(tmp_path)
    analysis = {
        "actions": {
            "total_resolved": 2,
            "composite": 1,
            "docker": 0,
            "javascript": 1,
            "missing_description": ["actions/x@v1"],
        }
    }

    renderer.render_markdown({}, {}, [], analysis)

    text = (tmp_path / "report.md").read_text()
    assert "Resolved Actions" in text
    assert "Missing description:** 1" in text


def test_job_with_empty_permissions_object_renders_no_permissions_block(tmp_path: Path) -> None:
    """A permissions mapping whose entries are all unset prints nothing.

    `permissions: {}` yields a Permissions object with every field None; there
    is no scope to report.
    """
    from ghaw_auditor.models import Permissions

    job = JobMeta(name="build", runs_on="ubuntu-latest", permissions=Permissions())
    workflow = WorkflowMeta(name="wf", path="w.yml", jobs={"build": job})

    Renderer(tmp_path).render_markdown({"w.yml": workflow}, {}, [], {})

    text = (tmp_path / "report.md").read_text()
    assert "Runner:" in text
    assert "- Permissions:" not in text


def test_action_without_description_renders_cleanly(tmp_path: Path) -> None:
    """An action manifest with no description omits the description paragraph."""
    action = ActionManifest(name="NoDesc")

    Renderer(tmp_path).render_markdown({}, {"actions/x@v1": action}, [], {})

    text = (tmp_path / "report.md").read_text()
    assert "NoDesc" in text


def test_workflow_listing_skips_non_matching_action_refs(tmp_path: Path) -> None:
    """The 'Used in Workflows' scan walks past refs that do not match the key."""
    from ghaw_auditor.models import ActionRef, ActionType

    other = ActionRef(type=ActionType.GITHUB, owner="other", repo="thing", ref="v1", source_file="w.yml")
    target = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="w.yml")
    workflow = WorkflowMeta(name="WF", path="w.yml", jobs={}, actions_used=[other, target])

    Renderer(tmp_path).render_markdown(
        {"w.yml": workflow}, {target.canonical_key(): ActionManifest(name="Checkout")}, [], {}
    )

    text = (tmp_path / "report.md").read_text()
    assert "Used in Workflows" in text


def test_reusable_workflow_job_shows_called_workflow_not_runner(tmp_path: Path) -> None:
    """A job calling a reusable workflow is rendered with the workflow it calls."""
    job = JobMeta(name="call", runs_on="", uses="org/repo/.github/workflows/x.yml@v1")
    workflow = WorkflowMeta(name="W", path="w.yml", jobs={"call": job})

    Renderer(tmp_path).render_markdown({"w.yml": workflow}, {}, [], {})

    report = (tmp_path / "report.md").read_text()
    assert "Reusable workflow: `org/repo/.github/workflows/x.yml@v1`" in report
    assert "Runner: ``" not in report


def test_markdown_report_separates_blocks_with_one_blank_line(tmp_path: Path) -> None:
    """Blocks are separated by exactly one blank line and the file ends with one newline.

    Headings started with a newline while the block before them already ended
    with a blank line, so most sections were preceded by two (markdownlint
    MD012), and the report ended with a blank line. The report here has every
    section, an action with inputs and one without.
    """
    from ghaw_auditor.models import ActionInput, ActionRef, ActionType

    checkout = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="ci.yml")
    job = JobMeta(name="test", runs_on="ubuntu-latest", actions_used=[checkout])
    workflows = {
        "ci.yml": WorkflowMeta(
            name="CI", path="ci.yml", triggers=["push"], jobs={"test": job}, actions_used=[checkout]
        ),
        "empty.yml": WorkflowMeta(name="Empty", path="empty.yml"),
    }
    actions = {
        checkout.canonical_key(): ActionManifest(
            name="Checkout",
            description="Check out a repository",
            inputs={"ref": ActionInput(name="ref", description="Ref to check out")},
        ),
        "actions/cache@v4": ActionManifest(name="Cache"),
    }
    violations: list[Violation] = [
        {"workflow": "ci.yml", "rule": "require_pinned_actions", "severity": "error", "message": "Not pinned"}
    ]
    analysis = {
        "total_jobs": 1,
        "reusable_workflows": 0,
        "triggers": {"push": 1},
        "runners": {"ubuntu-latest": 1},
        "actions": {"total_resolved": 2, "composite": 0, "docker": 0, "javascript": 2},
        "permissions": {"workflows_with_permissions": 0, "jobs_with_permissions": 0},
        "containers": {"jobs_with_containers": 0, "jobs_with_services": 0},
        "secrets": {"total_unique_secrets": 1, "secrets": ["TOKEN"]},
    }

    Renderer(tmp_path).render_markdown(workflows, actions, violations, analysis, {"x/y@v1": "not found"})

    report = (tmp_path / "report.md").read_text()
    lines = report.split("\n")
    headings = [i for i, line in enumerate(lines) if line.startswith("#")]
    assert "\n\n\n" not in report
    assert report.endswith("Not pinned\n")
    assert all(lines[i - 1] == "" for i in headings[1:])
    assert {"## Unresolved Actions", "## Policy Violations", "### Secrets", "### Containers"} <= set(lines)


def test_empty_count_subsections_keep_one_blank_line(tmp_path: Path) -> None:
    """No runners (every job calls a reusable workflow) and no triggers read "None", not a double blank line."""
    Renderer(tmp_path).render_markdown({}, {}, [], {"triggers": {}, "runners": {}})

    report = (tmp_path / "report.md").read_text()
    assert "\n\n\n" not in report
    assert "### Triggers\n\nNone\n\n" in report
    assert "### Runners\n\nNone\n" in report


def test_markdown_report_declares_exactly_the_html_it_writes(tmp_path: Path) -> None:
    """The first line allows the HTML elements the report writes, and no others (markdownlint MD033).

    Anchors and collapsible blocks have no Markdown form. An element the
    renderer starts writing without being added to the list fails here.
    """
    from ghaw_auditor.models import ActionInput, ActionRef, ActionType

    checkout = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="ci.yml")
    workflow = WorkflowMeta(name="CI", path="ci.yml", actions_used=[checkout])
    action = ActionManifest(name="Checkout", inputs={"ref": ActionInput(name="ref")})

    Renderer(tmp_path).render_markdown({"ci.yml": workflow}, {checkout.canonical_key(): action}, [], {})

    report = (tmp_path / "report.md").read_text()
    config = json.loads(MARKDOWNLINT_HTML.removeprefix("<!-- markdownlint-configure-file").removesuffix("-->"))
    assert report.splitlines()[0] == MARKDOWNLINT_HTML
    assert set(re.findall(r"</?([a-z]+)", report)) == set(config["MD033"]["allowed_elements"])


def test_copied_text_cannot_change_the_report_structure(tmp_path: Path) -> None:
    """Text from a manifest, a workflow or an error renders as written, on one line.

    A description with a leading ``#``, a list line, a blank line, a tab or a
    trailing space, or a name holding ``<tag>`` or ``*``, became report
    structure: markdownlint MD009, MD010, MD012, MD022, MD025, MD032, MD033 and
    MD034 (the bare URL).
    """
    from ghaw_auditor.models import ActionInput

    action = ActionManifest(
        name="Check <out>",
        description="# Title\n- item\n\nSee https://example.com\t",
        inputs={"token": ActionInput(name="token", description="Line one.  \n\nLine two\n")},
    )
    workflow = WorkflowMeta(name="CI *v2*", path="ci.yml", triggers=["push"])
    unresolved = {"a/b@v1": "404 at https://api.github.com/x"}

    Renderer(tmp_path).render_markdown({"ci.yml": workflow}, {"x/y@v1": action}, [], {}, unresolved)

    report = (tmp_path / "report.md").read_text()
    assert '### <a id="workflow-ci-yml"></a>CI \\*v2\\* (`ci.yml`)\n' in report
    assert '### <a id="action-x-y-v1"></a>Check \\<out\\> (`x/y@v1`)\n' in report
    assert "\n\\# Title \\- item See https\\:\\/\\/example\\.com\n" in report
    assert "- `token` (optional): Line one\\. Line two\n" in report
    assert "- `a/b@v1`: 404 at https\\:\\/\\/api\\.github\\.com\\/x" in report
    assert "\t" not in report
    assert not any(line.endswith(" ") for line in report.splitlines())


def test_blank_values_leave_no_trailing_space_or_extra_blank_line(tmp_path: Path) -> None:
    """Empty triggers, blank descriptions and a blank workflow name still render as text.

    No triggers and a whitespace-only input description left a trailing space
    (markdownlint MD009); a whitespace-only action description an empty
    paragraph, so two blank lines in a row (MD012); a blank workflow name a
    link with no text to click.
    """
    from ghaw_auditor.models import ActionInput, ActionRef, ActionType

    checkout = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="w.yml")
    workflow = WorkflowMeta(name="  ", path="w.yml", actions_used=[checkout])
    action = ActionManifest(
        name="Checkout", description="  \n", inputs={"ref": ActionInput(name="ref", description=" ")}
    )

    Renderer(tmp_path).render_markdown({"w.yml": workflow}, {checkout.canonical_key(): action}, [], {})

    report = (tmp_path / "report.md").read_text()
    assert "**Triggers:** none\n" in report
    assert "- `ref` (optional): No description\n" in report
    assert "- [`w.yml`](#workflow-w-yml) (`w.yml`)\n" in report
    assert "\n\n\n" not in report
    assert not any(line.endswith(" ") for line in report.splitlines())


def test_sibling_headings_are_unique(tmp_path: Path) -> None:
    """No two headings under one parent share their text (markdownlint MD024).

    Two workflows of one name, two refs of one action, and one rule broken
    twice in one workflow each gave sibling headings the same text.
    """
    from ghaw_auditor.models import ActionRef, ActionType

    v3 = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v3", source_file="a.yml")
    v4 = ActionRef(type=ActionType.GITHUB, owner="actions", repo="checkout", ref="v4", source_file="a.yml")
    workflows = {
        "a.yml": WorkflowMeta(name="CI", path="a.yml", actions_used=[v3, v4]),
        "b.yml": WorkflowMeta(name="CI", path="b.yml"),
    }
    actions = {v3.canonical_key(): ActionManifest(name="Checkout"), v4.canonical_key(): ActionManifest(name="Checkout")}
    violations: list[Violation] = [
        {"workflow": "a.yml", "rule": "require_pinned_actions", "severity": "error", "message": f"{ref} is not pinned"}
        for ref in ("v3", "v4")
    ]

    Renderer(tmp_path).render_markdown(workflows, actions, violations, {})

    report = (tmp_path / "report.md").read_text()
    headings = [line for line in report.splitlines() if line.startswith("### ")]
    assert len(headings) == len(set(headings)) == 4
    assert "- **ERROR** `require_pinned_actions` in `a.yml`: v3 is not pinned\n" in report
    assert "- **ERROR** `require_pinned_actions` in `a.yml`: v4 is not pinned\n" in report
