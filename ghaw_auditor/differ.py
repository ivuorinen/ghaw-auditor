"""Diff functionality for comparing baselines."""

from __future__ import annotations

import io
import json
import logging
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

from ghaw_auditor import __version__
from ghaw_auditor.markdown import code, text
from ghaw_auditor.models import (
    ActionDiff,
    ActionManifest,
    ActionRef,
    Baseline,
    BaselineMeta,
    DiffEntry,
    JobMeta,
    WorkflowDiff,
    WorkflowMeta,
)

logger = logging.getLogger(__name__)


class Differ:
    """Compares current state against baseline."""

    def __init__(self, baseline_path: Path) -> None:
        """Initialize differ."""
        self.baseline_path = baseline_path

    def load_baseline(self) -> Baseline:
        """Load baseline from disk."""
        actions_file = self.baseline_path / "actions.json"
        workflows_file = self.baseline_path / "workflows.json"
        meta_file = self.baseline_path / "meta.json"

        if not actions_file.exists() or not workflows_file.exists():
            raise FileNotFoundError(f"Baseline not found at {self.baseline_path}")

        with open(actions_file, encoding="utf-8") as f:
            actions_data = json.load(f)

        with open(workflows_file, encoding="utf-8") as f:
            workflows_data = json.load(f)

        meta = BaselineMeta(auditor_version=__version__, commit_sha=None, timestamp=datetime.now(UTC))
        if meta_file.exists():
            with open(meta_file, encoding="utf-8") as f:
                meta_data = json.load(f)
                meta = BaselineMeta(**meta_data)

        # Convert dicts to model instances
        actions = {k: ActionManifest(**v) for k, v in actions_data.items()}
        workflows = {k: WorkflowMeta(**v) for k, v in workflows_data.items()}

        return Baseline(meta=meta, actions=actions, workflows=workflows)

    def save_baseline(
        self, workflows: dict[str, WorkflowMeta], actions: dict[str, ActionManifest], commit_sha: str | None = None
    ) -> None:
        """Save current state as baseline.

        Each file is replaced atomically and meta.json is written last, so an
        interrupted save never leaves a truncated file in place of the previous
        baseline, and a meta.json timestamp marks a complete set.
        """
        self.baseline_path.mkdir(parents=True, exist_ok=True)

        self._write_json_atomic(
            self.baseline_path / "actions.json", {k: v.model_dump(mode="json") for k, v in actions.items()}
        )
        self._write_json_atomic(
            self.baseline_path / "workflows.json", {k: v.model_dump(mode="json") for k, v in workflows.items()}
        )

        meta = BaselineMeta(auditor_version=__version__, commit_sha=commit_sha, timestamp=datetime.now(UTC))
        self._write_json_atomic(self.baseline_path / "meta.json", meta.model_dump(mode="json"))

        logger.info(f"Baseline saved to {self.baseline_path}")

    @staticmethod
    def _write_json_atomic(path: Path, data: Any) -> None:
        """Write JSON to a sibling temp file and rename it over path.

        os.replace is atomic on one filesystem, so readers see the old file or
        the new one, never a partial write. The temp name is unique per write:
        a fixed `<name>.tmp` was shared by concurrent saves, so one writer could
        write through its open handle into the file another had just installed,
        leaving invalid JSON. Created with "x" rather than mkstemp, which would
        make every baseline file 0600. A failed write removes its temp file.
        """
        tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp, "x", encoding="utf-8") as f:
                json.dump(data, f, indent=2, default=str)
            os.replace(tmp, path)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def diff_workflows(self, baseline: dict[str, WorkflowMeta], current: dict[str, WorkflowMeta]) -> list[WorkflowDiff]:
        """Compare workflows."""
        diffs: list[WorkflowDiff] = []

        all_paths = set(baseline.keys()) | set(current.keys())

        for path in all_paths:
            baseline_wf = baseline.get(path)
            current_wf = current.get(path)

            if baseline_wf is None:
                # `path` comes from the union of both key sets, so absent from
                # the baseline means present in current: added.
                diffs.append(WorkflowDiff(path=path, status="added", changes=[]))
            elif current_wf is None:
                # Removed
                diffs.append(WorkflowDiff(path=path, status="removed", changes=[]))
            else:
                # Present in both; both names are narrowed to non-None here.
                changes = self._compare_workflows(baseline_wf, current_wf)
                status = "modified" if changes else "unchanged"
                diffs.append(WorkflowDiff(path=path, status=status, changes=changes))

        return diffs

    def _compare_workflows(self, old: WorkflowMeta, new: WorkflowMeta) -> list[DiffEntry]:
        """Compare two workflows."""
        changes: list[DiffEntry] = []

        # Compare triggers
        if set(old.triggers) != set(new.triggers):
            changes.append(
                DiffEntry(field="triggers", old_value=old.triggers, new_value=new.triggers, change_type="modified")
            )

        # Compare permissions
        if old.permissions != new.permissions:
            changes.append(
                DiffEntry(
                    field="permissions",
                    old_value=old.permissions.model_dump() if old.permissions else None,
                    new_value=new.permissions.model_dump() if new.permissions else None,
                    change_type="modified",
                )
            )

        # Compare concurrency
        if old.concurrency != new.concurrency:
            changes.append(
                DiffEntry(
                    field="concurrency", old_value=old.concurrency, new_value=new.concurrency, change_type="modified"
                )
            )

        # Compare jobs
        if set(old.jobs.keys()) != set(new.jobs.keys()):
            changes.append(
                DiffEntry(
                    field="jobs",
                    old_value=list(old.jobs.keys()),
                    new_value=list(new.jobs.keys()),
                    change_type="modified",
                )
            )

        # Compare secrets
        if old.secrets_used != new.secrets_used:
            changes.append(
                DiffEntry(
                    field="secrets_used",
                    old_value=sorted(old.secrets_used),
                    new_value=sorted(new.secrets_used),
                    change_type="modified",
                )
            )

        # Compare the actions the workflow runs. A new or re-pointed third-party
        # action is the supply-chain change a baseline diff exists to surface.
        old_refs = sorted({self._ref_id(a) for a in old.actions_used})
        new_refs = sorted({self._ref_id(a) for a in new.actions_used})
        if old_refs != new_refs:
            changes.append(
                DiffEntry(field="actions_used", old_value=old_refs, new_value=new_refs, change_type="modified")
            )

        # Compare each job's privilege and execution surface, including jobs
        # that were added or removed, so a job granting itself scopes is visible.
        for name in sorted(set(old.jobs) | set(new.jobs)):
            old_view = self._job_view(old.jobs.get(name))
            new_view = self._job_view(new.jobs.get(name))
            for key, old_value in old_view.items():
                if old_value != new_view[key]:
                    changes.append(
                        DiffEntry(
                            field=f"jobs.{name}.{key}",
                            old_value=old_value,
                            new_value=new_view[key],
                            change_type="modified",
                        )
                    )

        return changes

    @staticmethod
    def _ref_id(ref: ActionRef) -> str:
        """Identify a reference as written in the workflow.

        Uses the declared ref rather than ``canonical_key()``, which switches to
        the resolved SHA online, so an online and an offline run of the same
        workflow compare equal.
        """
        if ref.owner:
            path = f"/{ref.path}" if ref.path and ref.path != "action.yml" else ""
            return f"{ref.owner}/{ref.repo}{path}@{ref.ref}"
        return ref.path or ""

    @staticmethod
    def _job_view(job: JobMeta | None) -> dict[str, Any]:
        """The job fields a diff reports on; all None for a job that does not exist."""
        if job is None:
            return dict.fromkeys(("permissions", "runs_on", "uses", "container", "services"))
        return {
            "permissions": job.permissions.model_dump(mode="json", exclude_none=True) if job.permissions else None,
            "runs_on": job.runs_on,
            "uses": job.uses,
            "container": job.container.image if job.container else None,
            "services": {name: svc.image for name, svc in sorted(job.services.items())} or None,
        }

    def diff_actions(self, baseline: dict[str, ActionManifest], current: dict[str, ActionManifest]) -> list[ActionDiff]:
        """Compare actions."""
        diffs: list[ActionDiff] = []

        all_keys = set(baseline.keys()) | set(current.keys())

        for key in all_keys:
            baseline_action = baseline.get(key)
            current_action = current.get(key)

            if baseline_action is None:
                # `key` comes from the union of both key sets, so absent from
                # the baseline means present in current: added.
                diffs.append(ActionDiff(key=key, status="added", changes=[]))
            elif current_action is None:
                # Removed
                diffs.append(ActionDiff(key=key, status="removed", changes=[]))
            else:
                # Present in both; both names are narrowed to non-None here.
                changes = self._compare_actions(baseline_action, current_action)
                status = "modified" if changes else "unchanged"
                diffs.append(ActionDiff(key=key, status=status, changes=changes))

        return diffs

    def _compare_actions(self, old: ActionManifest, new: ActionManifest) -> list[DiffEntry]:
        """Compare two action manifests sharing a key.

        A key can stay stable while the manifest behind it changes — a mutable
        tag repointed upstream, or a local action edited in place. That is the
        supply-chain drift a baseline diff exists to catch.
        """
        changes: list[DiffEntry] = []

        for field in (
            "name",
            "description",
            "author",
            "runs",
            "branding",
            "is_composite",
            "is_docker",
            "is_javascript",
        ):
            old_value = getattr(old, field)
            new_value = getattr(new, field)
            if old_value != new_value:
                changes.append(DiffEntry(field=field, old_value=old_value, new_value=new_value, change_type="modified"))

        for field in ("inputs", "outputs"):
            # Keep the full serialized mappings, not just their keys: a changed
            # description or `required` flag on an existing input leaves the key
            # set identical, so storing keys alone renders old == new.
            old_items = {k: v.model_dump(mode="json") for k, v in getattr(old, field).items()}
            new_items = {k: v.model_dump(mode="json") for k, v in getattr(new, field).items()}
            if old_items != new_items:
                changes.append(
                    DiffEntry(
                        field=field,
                        old_value=old_items,
                        new_value=new_items,
                        change_type="modified",
                    )
                )

        return changes

    def _write_workflow_changes(self, f: TextIO, workflow_diffs: list[WorkflowDiff]) -> None:
        """Write workflow changes section to markdown file."""
        f.write("## Workflow Changes\n\n")

        added_wfs = [d for d in workflow_diffs if d.status == "added"]
        removed_wfs = [d for d in workflow_diffs if d.status == "removed"]
        modified_wfs = [d for d in workflow_diffs if d.status == "modified"]

        f.write(f"- **Added:** {len(added_wfs)}\n")
        f.write(f"- **Removed:** {len(removed_wfs)}\n")
        f.write(f"- **Modified:** {len(modified_wfs)}\n\n")

        if added_wfs:
            f.write("### Added Workflows\n\n")
            for diff in added_wfs:
                f.write(f"- {code(diff.path)}\n")
            f.write("\n")

        if removed_wfs:
            f.write("### Removed Workflows\n\n")
            for diff in removed_wfs:
                f.write(f"- {code(diff.path)}\n")
            f.write("\n")

        if modified_wfs:
            f.write("### Modified Workflows\n\n")
            for diff in modified_wfs:
                f.write(f"#### {code(diff.path)}\n\n")
                for change in diff.changes:
                    f.write(f"- **{text(change.field)}** changed\n")
                    if change.old_value is not None:
                        f.write(f"  - Old: {code(change.old_value)}\n")
                    if change.new_value is not None:
                        f.write(f"  - New: {code(change.new_value)}\n")
                f.write("\n")

    def _write_action_changes(self, f: TextIO, action_diffs: list[ActionDiff]) -> None:
        """Write action changes section to markdown file."""
        f.write("## Action Changes\n\n")

        added_actions = [d for d in action_diffs if d.status == "added"]
        removed_actions = [d for d in action_diffs if d.status == "removed"]
        modified_actions = [d for d in action_diffs if d.status == "modified"]

        f.write(f"- **Added:** {len(added_actions)}\n")
        f.write(f"- **Removed:** {len(removed_actions)}\n")
        f.write(f"- **Modified:** {len(modified_actions)}\n\n")

        if added_actions:
            f.write("### Added Actions\n\n")
            for diff in added_actions:
                f.write(f"- {code(diff.key)}\n")
            f.write("\n")

        if removed_actions:
            f.write("### Removed Actions\n\n")
            for diff in removed_actions:
                f.write(f"- {code(diff.key)}\n")
            f.write("\n")

        if modified_actions:
            f.write("### Modified Actions\n\n")
            for diff in modified_actions:
                f.write(f"#### {code(diff.key)}\n\n")
                for change in diff.changes:
                    f.write(f"- **{text(change.field)}** changed\n")
                    if change.old_value is not None:
                        f.write(f"  - Old: {code(change.old_value)}\n")
                    if change.new_value is not None:
                        f.write(f"  - New: {code(change.new_value)}\n")
                f.write("\n")

    def render_diff_markdown(
        self, workflow_diffs: list[WorkflowDiff], action_diffs: list[ActionDiff], output_path: Path
    ) -> None:
        """Render diff as Markdown.

        Every block ends with one blank line (markdownlint MD012 allows no more).
        The report is built in memory so the last block's blank line can be
        dropped: the file ends with a single newline. Paths, keys and changed
        values go through ``markdown.text`` or ``markdown.code``: a description
        holding a backtick or a newline broke the code span it was put in.
        """
        f = io.StringIO()
        f.write("# Audit Diff Report\n\n")
        f.write(f"**Generated:** {datetime.now(UTC).isoformat()}\n\n")

        self._write_workflow_changes(f, workflow_diffs)
        self._write_action_changes(f, action_diffs)

        output_path.write_text(f.getvalue().rstrip("\n") + "\n", encoding="utf-8")
        logger.info(f"Diff report written to {output_path}")
