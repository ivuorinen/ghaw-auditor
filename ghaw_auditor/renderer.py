"""Renderers for JSON and Markdown reports."""

from __future__ import annotations

import io
import json
import logging
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from ghaw_auditor.markdown import code, text
from ghaw_auditor.models import ActionManifest, ActionRef, ActionType, JobMeta, Violation, WorkflowMeta

logger = logging.getLogger(__name__)

# The HTML report.md writes on purpose: <a id> anchors for its links to target,
# and the collapsible <details>/<summary>/<b> blocks. Markdown has no syntax for
# either. markdownlint MD033 still flags any other element in the report.
MARKDOWNLINT_HTML = (
    '<!-- markdownlint-configure-file {"MD033": {"allowed_elements": ["a", "details", "summary", "b"]}} -->'
)


class Renderer:
    """Renders audit reports in various formats."""

    def __init__(self, output_dir: Path) -> None:
        """Initialize renderer."""
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _anchors(prefix: str, keys: Iterable[str]) -> dict[str, str]:
        """Map each key to the id of the ``<a id>`` the report writes for it.

        A link may only point at an id the report writes, or its fragment
        resolves to nothing (markdownlint MD051). The ref stays in the id: two
        refs of one action are two inventory entries, and an id without it sent
        both links to the first. Reducing a key to ``[a-z0-9-]`` is lossy
        (``a-b/c@v1`` and ``a/b-c@v1`` meet), so a repeat takes ``-2``, ``-3``.
        ``prefix`` keeps workflow and action ids apart. A heading whose own
        GitHub slug equals one of these ids is not detected.
        """
        anchors: dict[str, str] = {}
        taken: set[str] = set()
        for key in sorted(keys):
            base = f"{prefix}-" + re.sub(r"[^a-z0-9]+", "-", key.lower()).strip("-")
            anchor, n = base, 1
            while anchor in taken:
                n += 1
                anchor = f"{base}-{n}"
            taken.add(anchor)
            anchors[key] = anchor
        return anchors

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
                    f.write(f"- {code(secret)}\n")
                f.write("\n")

    @staticmethod
    def _write_counts(f: TextIO, title: str, counts: dict[str, int]) -> None:
        """Write a subsection listing each name with its count, sorted by name.

        An empty mapping is written as "None". It happens when every job calls a
        reusable workflow (no runners) or no workflow was found, and the heading's
        blank line followed by the closing one left two in a row (markdownlint
        MD012).
        """
        f.write(f"### {title}\n\n")
        for name, count in sorted(counts.items()):
            f.write(f"- {code(name)}: {count}\n")
        if not counts:
            f.write("None\n")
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

    def _write_job_details(self, f: TextIO, job_name: str, job: JobMeta, action_anchors: dict[str, str]) -> None:
        """Write job details to markdown file.

        A job that calls a reusable workflow has no runner at the call site, so
        it is shown with the workflow it calls instead of an empty runner. An
        action links to its inventory entry only when it has one: an unresolved
        action or a reusable workflow call has no anchor to point at.
        """
        f.write(f"- **{text(job_name)}**\n")
        if job.uses:
            f.write(f"  - Reusable workflow: {code(job.uses)}\n")
        else:
            f.write(f"  - Runner: {code(job.runs_on)}\n")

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
                anchor = action_anchors.get(action_key)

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

                name = f"[{code(display_name)}](#{anchor})" if anchor else code(display_name)
                f.write(f"    - {name} ({type_label})\n")

    def _write_workflows(
        self,
        f: TextIO,
        workflows: dict[str, WorkflowMeta],
        workflow_anchors: dict[str, str],
        action_anchors: dict[str, str],
    ) -> None:
        """Write workflows section to markdown file.

        A workflow without triggers shows ``none``: the empty list left a
        trailing space after the label (markdownlint MD009). The heading names
        the path as well as the workflow: two workflows may share a name, and
        sibling headings must differ (MD024).
        """
        f.write("## Workflows\n\n")
        for path, workflow in sorted(workflows.items()):
            triggers = ", ".join(code(t) for t in workflow.triggers) or "none"
            f.write(f'### <a id="{workflow_anchors[path]}"></a>{text(workflow.name)} ({code(path)})\n\n')
            f.write(f"**Triggers:** {triggers}\n\n")
            f.write(f"**Jobs:** {len(workflow.jobs)}\n\n")

            if workflow.jobs:
                f.write("#### Jobs\n\n")
                for job_name, job in workflow.jobs.items():
                    self._write_job_details(f, job_name, job, action_anchors)
                f.write("\n")

    def _write_action_header(
        self, f: TextIO, key: str, action: ActionManifest, action_ref_map: dict[str, ActionRef], anchor: str
    ) -> None:
        """Write action header with key and repository info.

        A description that is only whitespace is skipped: it escaped to an empty
        paragraph, which left two blank lines in a row (markdownlint MD012). The
        heading names the key as well as the action: two refs of one action, or
        two actions of one name, would give sibling headings the same text (MD024).
        """
        f.write(f'### <a id="{anchor}"></a>{text(action.name)} ({code(key)})\n\n')

        if key in action_ref_map:
            ref = action_ref_map[key]
            repo_url = self._get_action_repo_url(ref)
            if repo_url:
                f.write(f"**Repository:** [{code(f'{ref.owner}/{ref.repo}')}]({repo_url})\n\n")
            elif ref.type == ActionType.LOCAL:
                f.write("**Type:** Local Action\n\n")

        description = text(action.description or "")
        if description:
            f.write(f"{description}\n\n")

    def _write_workflows_using_action(
        self, f: TextIO, key: str, workflows: dict[str, WorkflowMeta], workflow_anchors: dict[str, str]
    ) -> None:
        """Write section showing workflows that use this action.

        Each link targets the anchor on the workflow's heading. A slug guessed
        from the workflow name missed GitHub's (which drops punctuation and
        numbers repeats) and could not tell two workflows of one name apart.
        A blank workflow name left the link with no text to click, so the path
        stands in for it, as GitHub shows such a workflow.
        """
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
                label = text(workflow_name) or code(workflow_path)
                f.write(f"- [{label}](#{workflow_anchors[workflow_path]}) ({code(workflow_path)})\n")
            f.write("\n</details>\n\n")

    def _write_action_inputs(self, f: TextIO, action: ActionManifest) -> None:
        """Write action inputs section.

        An input whose description is missing or only whitespace shows "No
        description"; the escaped blank left a trailing space (markdownlint MD009).
        """
        if action.inputs:
            f.write("<details>\n")
            f.write("<summary><b>Inputs</b></summary>\n\n")
            for inp in action.inputs.values():
                req = "required" if inp.required else "optional"
                description = text(inp.description or "") or "No description"
                f.write(f"- {code(inp.name)} ({req}): {description}\n")
            f.write("\n</details>\n\n")

    def _write_actions_inventory(
        self,
        f: TextIO,
        workflows: dict[str, WorkflowMeta],
        actions: dict[str, ActionManifest],
        workflow_anchors: dict[str, str],
        action_anchors: dict[str, str],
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
            self._write_action_header(f, key, action, action_ref_map, action_anchors[key])
            self._write_workflows_using_action(f, key, workflows, workflow_anchors)
            self._write_action_inputs(f, action)

    def _write_violations(self, f: TextIO, violations: list[Violation]) -> None:
        """Write violations section to markdown file.

        Each violation is a list item, not a heading: a rule broken twice in one
        workflow, the usual case for unpinned actions, gave two sibling headings
        with the same text (markdownlint MD024).
        """
        if not violations:
            return

        f.write("## Policy Violations\n\n")
        for violation in violations:
            severity = violation["severity"].upper()
            rule, workflow, message = code(violation["rule"]), code(violation["workflow"]), text(violation["message"])
            f.write(f"- **{severity}** {rule} in {workflow}: {message}\n")
        f.write("\n")

    def _write_unresolved(self, f: TextIO, unresolved: dict[str, str]) -> None:
        """List actions the scan could not resolve, with the reason for each."""
        if not unresolved:
            return

        f.write("## Unresolved Actions\n\n")
        f.write(f"{len(unresolved)} action(s) could not be resolved and are missing from the inventory above.\n\n")
        for key, reason in sorted(unresolved.items()):
            f.write(f"- {code(key)}: {text(reason)}\n")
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
        be dropped: the file ends with a single newline. It opens with
        ``MARKDOWNLINT_HTML``, which names the HTML elements the report writes.
        Every string taken from a repository or an action manifest goes through
        ``markdown.text`` or ``markdown.code``, so it cannot add structure.
        """
        report_file = self.output_dir / "report.md"
        workflow_anchors = self._anchors("workflow", workflows)
        action_anchors = self._anchors("action", actions)

        f = io.StringIO()
        f.write(f"{MARKDOWNLINT_HTML}\n")
        f.write("# GitHub Actions & Workflows Audit Report\n\n")
        f.write(f"**Generated:** {datetime.now(UTC).isoformat()}\n\n")

        self._write_summary(f, workflows, actions, violations)
        self._write_analysis(f, analysis)
        self._write_workflows(f, workflows, workflow_anchors, action_anchors)
        self._write_actions_inventory(f, workflows, actions, workflow_anchors, action_anchors)
        self._write_unresolved(f, unresolved or {})
        self._write_violations(f, violations)

        report_file.write_text(f.getvalue().rstrip("\n") + "\n", encoding="utf-8")
        logger.info(f"Markdown report written to {report_file}")
