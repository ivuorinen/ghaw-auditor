"""Renderers for JSON and Markdown reports."""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from ghaw_auditor.models import ActionManifest, ActionRef, ActionType, JobMeta, Violation, WorkflowMeta

logger = logging.getLogger(__name__)


class Renderer:
    """Renders audit reports in various formats."""

    def __init__(self, output_dir: Path) -> None:
        """Initialize renderer."""
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _create_action_anchor(key: str) -> str:
        """Create markdown-compatible anchor ID from action key.

        Examples:
            "actions/checkout@abc123" -> "actions-checkout"
            "local:./sync-labels" -> "local-sync-labels"
            "docker://alpine:3.8" -> "docker-alpine-3-8"
        """
        # For GitHub actions, remove the @ref/SHA part
        if "@" in key and not key.startswith("docker://"):
            key = key.split("@")[0]

        # Replace special characters with dashes
        anchor = key.replace("/", "-").replace(":", "-").replace(".", "-")
        # Clean up multiple consecutive dashes
        while "--" in anchor:
            anchor = anchor.replace("--", "-")
        return anchor.lower().strip("-")

    @staticmethod
    def _get_action_repo_url(action_ref: ActionRef) -> str | None:
        """Get GitHub repository URL for an action.

        Returns:
            URL string for GitHub actions, None for local/docker actions
        """
        if action_ref.type == ActionType.GITHUB and action_ref.owner and action_ref.repo:
            return f"https://github.com/{action_ref.owner}/{action_ref.repo}"
        return None

    def render_json(
        self,
        workflows: dict[str, WorkflowMeta],
        actions: dict[str, ActionManifest],
        violations: list[Violation],
        unresolved: dict[str, str] | None = None,
    ) -> None:
        """Render JSON reports.

        ``unresolved.json`` maps every action the scan could not resolve to the
        reason, so actions.json is never mistaken for the complete inventory.
        """
        unresolved_file = self.output_dir / "unresolved.json"
        with open(unresolved_file, "w", encoding="utf-8") as f:
            json.dump(dict(sorted((unresolved or {}).items())), f, indent=2)

        # Write workflows
        workflows_data = {k: v.model_dump(mode="json") for k, v in workflows.items()}
        workflows_file = self.output_dir / "workflows.json"
        with open(workflows_file, "w", encoding="utf-8") as f:
            json.dump(workflows_data, f, indent=2, default=str)

        # Write actions
        actions_data = {k: v.model_dump(mode="json") for k, v in actions.items()}
        actions_file = self.output_dir / "actions.json"
        with open(actions_file, "w", encoding="utf-8") as f:
            json.dump(actions_data, f, indent=2, default=str)

        # Write violations
        violations_file = self.output_dir / "violations.json"
        with open(violations_file, "w", encoding="utf-8") as f:
            json.dump(violations, f, indent=2)

        logger.info(f"JSON reports written to {self.output_dir}")

    def _write_summary(
        self,
        f: TextIO,
        workflows: dict[str, WorkflowMeta],
        actions: dict[str, ActionManifest],
        violations: list[Violation],
    ) -> None:
        """Write summary section to markdown file."""
        f.write("## Summary\n\n")
        f.write(f"- **Workflows:** {len(workflows)}\n")
        f.write(f"- **Actions:** {len(actions)}\n")
        f.write(f"- **Policy Violations:** {len(violations)}\n\n")

    def _write_analysis(self, f: TextIO, analysis: dict[str, Any]) -> None:
        """Write analysis section to markdown file."""
        if not analysis:
            return

        f.write("## Analysis\n\n")
        f.write(f"- **Total Jobs:** {analysis.get('total_jobs', 0)}\n")
        f.write(f"- **Reusable Workflows:** {analysis.get('reusable_workflows', 0)}\n\n")

        if "triggers" in analysis:
            self._write_counts(f, "Triggers", analysis["triggers"])

        if "runners" in analysis:
            self._write_counts(f, "Runners", analysis["runners"])

        if "actions" in analysis:
            self._write_actions_analysis(f, analysis["actions"])

        if "permissions" in analysis:
            permissions = analysis["permissions"]
            self._write_stats(
                f,
                "Permissions",
                [
                    ("Workflows declaring permissions", permissions.get("workflows_with_permissions", 0)),
                    ("Jobs declaring permissions", permissions.get("jobs_with_permissions", 0)),
                ],
            )

        if "containers" in analysis:
            containers = analysis["containers"]
            self._write_stats(
                f,
                "Containers",
                [
                    ("Jobs with a container", containers.get("jobs_with_containers", 0)),
                    ("Jobs with services", containers.get("jobs_with_services", 0)),
                ],
            )

        if "secrets" in analysis:
            f.write("### Secrets\n\n")
            f.write(f"Total unique secrets: {analysis['secrets'].get('total_unique_secrets', 0)}\n\n")
            secrets = analysis["secrets"].get("secrets", [])
            if secrets:
                for secret in sorted(secrets):
                    f.write(f"- `{secret}`\n")
                f.write("\n")

    @staticmethod
    def _write_counts(f: TextIO, title: str, counts: dict[str, int]) -> None:
        """Write a subsection listing each name with its count, sorted by name."""
        f.write(f"### {title}\n\n")
        for name, count in sorted(counts.items()):
            f.write(f"- `{name}`: {count}\n")
        f.write("\n")

    @staticmethod
    def _write_stats(f: TextIO, title: str, rows: list[tuple[str, Any]]) -> None:
        """Write a subsection of labelled statistics."""
        f.write(f"### {title}\n\n")
        for label, value in rows:
            f.write(f"- **{label}:** {value}\n")
        f.write("\n")

    def _write_actions_analysis(self, f: TextIO, actions_analysis: dict[str, Any]) -> None:
        """Write the resolved-action statistics subsection."""
        f.write("### Resolved Actions\n\n")
        f.write(f"- **Total resolved:** {actions_analysis.get('total_resolved', 0)}\n")
        f.write(f"- **Composite:** {actions_analysis.get('composite', 0)}\n")
        f.write(f"- **Docker:** {actions_analysis.get('docker', 0)}\n")
        f.write(f"- **JavaScript:** {actions_analysis.get('javascript', 0)}\n")
        missing = actions_analysis.get("missing_description", [])
        if missing:
            f.write(f"- **Missing description:** {len(missing)}\n")
        f.write("\n")

    def _write_job_details(self, f: TextIO, job_name: str, job: JobMeta) -> None:
        """Write job details to markdown file.

        A job that calls a reusable workflow has no runner at the call site, so
        it is shown with the workflow it calls instead of an empty runner.
        """
        f.write(f"- **{job_name}**\n")
        if job.uses:
            f.write(f"  - Reusable workflow: `{job.uses}`\n")
        else:
            f.write(f"  - Runner: `{job.runs_on}`\n")

        if job.permissions:
            active_perms = {k: v for k, v in job.permissions.model_dump(mode="json").items() if v is not None}
            if active_perms:
                f.write("  - Permissions:\n")
                for perm_name, perm_level in sorted(active_perms.items()):
                    display_name = perm_name.replace("_", "-")
                    f.write(f"    - `{display_name}`: {perm_level}\n")

        if job.actions_used:
            f.write("  - Actions used:\n")
            for action_ref in job.actions_used:
                action_key = action_ref.canonical_key()
                anchor = self._create_action_anchor(action_key)

                if action_ref.type == ActionType.GITHUB:
                    type_label = "GitHub"
                    display_name = f"{action_ref.owner}/{action_ref.repo}"
                elif action_ref.type == ActionType.LOCAL:
                    type_label = "Local"
                    display_name = action_ref.path or "local"
                elif action_ref.type == ActionType.DOCKER:
                    type_label = "Docker"
                    display_name = action_ref.path or action_key
                else:
                    type_label = "Reusable Workflow"
                    display_name = action_ref.path or action_key

                f.write(f"    - [{display_name}](#{anchor}) ({type_label})\n")

    def _write_workflows(self, f: TextIO, workflows: dict[str, WorkflowMeta]) -> None:
        """Write workflows section to markdown file."""
        f.write("## Workflows\n\n")
        for path, workflow in sorted(workflows.items()):
            f.write(f"### {workflow.name}\n\n")
            f.write(f"**Path:** `{path}`\n\n")
            f.write(f"**Triggers:** {', '.join(f'`{t}`' for t in workflow.triggers)}\n\n")
            f.write(f"**Jobs:** {len(workflow.jobs)}\n\n")

            if workflow.jobs:
                f.write("#### Jobs\n\n")
                for job_name, job in workflow.jobs.items():
                    self._write_job_details(f, job_name, job)
                f.write("\n")

    def _write_action_header(
        self, f: TextIO, key: str, action: ActionManifest, action_ref_map: dict[str, ActionRef]
    ) -> None:
        """Write action header with key and repository info."""
        anchor = self._create_action_anchor(key)
        f.write(f'### <a id="{anchor}"></a>{action.name}\n\n')
        f.write(f"**Key:** `{key}`\n\n")

        if key in action_ref_map:
            repo_url = self._get_action_repo_url(action_ref_map[key])
            if repo_url:
                f.write(f"**Repository:** [{action_ref_map[key].owner}/{action_ref_map[key].repo}]({repo_url})\n\n")
            elif action_ref_map[key].type == ActionType.LOCAL:
                f.write("**Type:** Local Action\n\n")

        if action.description:
            f.write(f"{action.description}\n\n")

    def _write_workflows_using_action(self, f: TextIO, key: str, workflows: dict[str, WorkflowMeta]) -> None:
        """Write section showing workflows that use this action."""
        workflows_using_action = []
        for workflow_path, workflow in workflows.items():
            for action_ref in workflow.actions_used:
                if action_ref.canonical_key() == key:
                    workflows_using_action.append((workflow_path, workflow.name))
                    break

        if workflows_using_action:
            f.write("<details>\n")
            f.write("<summary><b>Used in Workflows</b></summary>\n\n")
            for workflow_path, workflow_name in sorted(workflows_using_action):
                workflow_anchor = workflow_name.lower().replace(" ", "-").replace(".", "-")
                f.write(f"- [{workflow_name}](#{workflow_anchor}) (`{workflow_path}`)\n")
            f.write("\n</details>\n\n")

    def _write_action_inputs(self, f: TextIO, action: ActionManifest) -> None:
        """Write action inputs section."""
        if action.inputs:
            f.write("<details>\n")
            f.write("<summary><b>Inputs</b></summary>\n\n")
            for inp in action.inputs.values():
                req = "required" if inp.required else "optional"
                f.write(f"- `{inp.name}` ({req}): {inp.description or 'No description'}\n")
            f.write("\n</details>\n\n")

    def _write_actions_inventory(
        self, f: TextIO, workflows: dict[str, WorkflowMeta], actions: dict[str, ActionManifest]
    ) -> None:
        """Write actions inventory section to markdown file."""
        f.write("## Actions Inventory\n\n")

        # Build mapping of action keys to ActionRef for repo URLs
        action_ref_map: dict[str, ActionRef] = {}
        for workflow in workflows.values():
            for action_ref in workflow.actions_used:
                key = action_ref.canonical_key()
                if key not in action_ref_map:
                    action_ref_map[key] = action_ref

        for key, action in sorted(actions.items()):
            self._write_action_header(f, key, action, action_ref_map)
            self._write_workflows_using_action(f, key, workflows)
            self._write_action_inputs(f, action)

    def _write_violations(self, f: TextIO, violations: list[Violation]) -> None:
        """Write violations section to markdown file."""
        if not violations:
            return

        f.write("## Policy Violations\n\n")
        for violation in violations:
            severity = violation["severity"].upper()
            f.write(f"### [{severity}] {violation['rule']}\n\n")
            f.write(f"**Workflow:** `{violation['workflow']}`\n\n")
            f.write(f"{violation['message']}\n\n")

    def _write_unresolved(self, f: TextIO, unresolved: dict[str, str]) -> None:
        """List actions the scan could not resolve, with the reason for each."""
        if not unresolved:
            return

        f.write("## Unresolved Actions\n\n")
        f.write(f"{len(unresolved)} action(s) could not be resolved and are missing from the inventory above.\n\n")
        for key, reason in sorted(unresolved.items()):
            f.write(f"- `{key}`: {reason}\n")
        f.write("\n")

    def render_markdown(
        self,
        workflows: dict[str, WorkflowMeta],
        actions: dict[str, ActionManifest],
        violations: list[Violation],
        analysis: dict[str, Any],
        unresolved: dict[str, str] | None = None,
    ) -> None:
        """Render Markdown report.

        Every section writer ends its block with one blank line and starts none
        with one, so blocks are separated by exactly one blank line (markdownlint
        MD012). The report is built in memory so the last block's blank line can
        be dropped: the file ends with a single newline.
        """
        report_file = self.output_dir / "report.md"

        f = io.StringIO()
        f.write("# GitHub Actions & Workflows Audit Report\n\n")
        f.write(f"**Generated:** {datetime.now(UTC).isoformat()}\n\n")

        self._write_summary(f, workflows, actions, violations)
        self._write_analysis(f, analysis)
        self._write_workflows(f, workflows)
        self._write_actions_inventory(f, workflows, actions)
        self._write_unresolved(f, unresolved or {})
        self._write_violations(f, violations)

        report_file.write_text(f.getvalue().rstrip("\n") + "\n", encoding="utf-8")
        logger.info(f"Markdown report written to {report_file}")
