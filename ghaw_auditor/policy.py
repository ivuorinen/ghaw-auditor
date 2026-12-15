"""Policy validator for workflows and actions."""

from __future__ import annotations

import logging
import posixpath
import re
from fnmatch import fnmatchcase

from ghaw_auditor.models import (
    ActionManifest,
    ActionRef,
    ActionType,
    PermissionLevel,
    Permissions,
    Policy,
    Violation,
    WorkflowMeta,
)

logger = logging.getLogger(__name__)

# Reusable workflows execute in the caller's context with the caller's secrets,
# so they are subject to the same pinning and ref policies as ordinary actions.
REMOTE_ACTION_TYPES = (ActionType.GITHUB, ActionType.REUSABLE_WORKFLOW)

# A full object id: SHA-1 (40) or SHA-256 (64), either case. \Z (not $) so a
# trailing newline cannot satisfy the anchor.
SHA_RE = re.compile(r"(?:[a-fA-F0-9]{40}|[a-fA-F0-9]{64})\Z")

# A `docker://image@sha256:<64 hex>` reference is the only immutable form of a
# docker action; a tag (including an implicit `latest`) can be repointed.
DOCKER_DIGEST_RE = re.compile(r"@sha256:[a-fA-F0-9]{64}\Z")

# Branch names that are always moving targets.
MUTABLE_BRANCH_REFS = frozenset({"main", "master", "develop", "dev"})

# An action reference plus the local composite action it was reached through
# (None when the workflow names it directly).
ReachableRef = tuple[ActionRef, str | None]


def local_action_key(path: str) -> str:
    """Normalise a `uses: ./…` path to the key local manifests are stored under.

    Accepts the forms GitHub accepts — a directory with or without a trailing
    slash, or a path ending in action.yml/action.yaml — and returns the action
    directory relative to the repository root, `.` for the root itself.

    `.` and `..` components are collapsed: the runner resolves the path on the
    filesystem, so `./.github/actions/./outer` runs the `.github/actions/outer`
    composite, and a key that kept the dot found no manifest and left that
    composite's actions unchecked.
    """
    key = posixpath.normpath(path)
    head, _, tail = key.rpartition("/")
    if tail in ("action.yml", "action.yaml"):
        key = head
    return key or "."


class PolicyValidator:
    """Validates workflows against policy rules."""

    def __init__(self, policy: Policy) -> None:
        """Initialize validator."""
        self.policy = policy

    def validate(
        self,
        workflows: dict[str, WorkflowMeta],
        local_actions: dict[str, ActionManifest] | None = None,
    ) -> list[Violation]:
        """Validate workflows against policy.

        Every action reference a workflow names directly lives in
        ``WorkflowMeta.actions_used``. ``local_actions`` maps first-party action
        directories (see :func:`local_action_key`) to their parsed manifests, so
        the action-level rules can follow a `uses: ./…` into a composite action
        and check the actions it runs, transitively.
        """
        violations: list[Violation] = []
        local = local_actions or {}

        for workflow_path, workflow in workflows.items():
            violations.extend(self._validate_workflow(workflow_path, workflow, local))

        return violations

    def _validate_workflow(
        self, workflow_path: str, workflow: WorkflowMeta, local_actions: dict[str, ActionManifest]
    ) -> list[Violation]:
        """Validate a single workflow."""
        violations: list[Violation] = []
        refs = self._reachable_refs(workflow.actions_used, local_actions)

        # Check least-privilege on the job token
        if self.policy.min_permissions:
            violations.extend(self._check_min_permissions(workflow_path, workflow))

        # Check pinned actions
        if self.policy.require_pinned_actions:
            violations.extend(self._check_pinned_actions(workflow_path, refs))

        # Check branch refs
        if self.policy.forbid_branch_refs:
            violations.extend(self._check_branch_refs(workflow_path, refs))

        # Check allowed/denied actions
        violations.extend(self._check_action_allowlist(workflow_path, refs))

        # Check concurrency on PR
        if self.policy.require_concurrency_on_pr:
            violations.extend(self._check_pr_concurrency(workflow_path, workflow))

        return violations

    @staticmethod
    def _reachable_refs(refs: list[ActionRef], local_actions: dict[str, ActionManifest]) -> list[ReachableRef]:
        """Return the workflow's own references plus those inside local composites.

        Follows LOCAL references into parsed manifests breadth-first, with a
        visited set so a composite that (indirectly) uses itself terminates. A
        local path with no parsed manifest contributes nothing here; the scan
        records a manifest that failed to parse as an unverified file.
        """
        reachable: list[ReachableRef] = [(ref, None) for ref in refs]
        pending = [ref.path for ref in refs if ref.type == ActionType.LOCAL and ref.path]
        visited: set[str] = set()

        while pending:
            key = local_action_key(pending.pop(0))
            if key in visited or key not in local_actions:
                continue
            visited.add(key)
            for nested in local_actions[key].actions_used:
                reachable.append((nested, f"./{key}"))
                if nested.type == ActionType.LOCAL and nested.path:
                    pending.append(nested.path)

        return reachable

    @staticmethod
    def _via(via: str | None) -> str:
        """Message suffix naming the local composite a reference was reached through."""
        return f" (via {via})" if via else ""

    @staticmethod
    def _is_write_all(permissions: Permissions | None) -> bool:
        """True when every scope is set to write (the `write-all` shorthand)."""
        if permissions is None:
            return False
        values = permissions.model_dump().values()
        return bool(values) and all(v == PermissionLevel.WRITE for v in values)

    def _check_min_permissions(self, workflow_path: str, workflow: WorkflowMeta) -> list[Violation]:
        """Check the job token follows least privilege."""
        violations: list[Violation] = []

        if self._is_write_all(workflow.permissions):
            violations.append(
                {
                    "workflow": workflow_path,
                    "rule": "min_permissions",
                    "severity": "error",
                    "message": "Workflow grants write-all: every scope is writable by the job token",
                }
            )

        for job_name, job in workflow.jobs.items():
            if self._is_write_all(job.permissions):
                violations.append(
                    {
                        "workflow": workflow_path,
                        "rule": "min_permissions",
                        "severity": "error",
                        "message": f"Job '{job_name}' grants write-all: every scope is writable by the job token",
                    }
                )

        # Nothing declared anywhere means the token silently inherits the
        # repository default, which is read/write on contents for many repos.
        declared_anywhere = workflow.permissions is not None or any(j.permissions for j in workflow.jobs.values())
        if not declared_anywhere:
            violations.append(
                {
                    "workflow": workflow_path,
                    "rule": "min_permissions",
                    "severity": "warning",
                    "message": "No permissions declared; the job token inherits the repository default scope",
                }
            )

        return violations

    def _check_pinned_actions(self, workflow_path: str, refs: list[ReachableRef]) -> list[Violation]:
        """Check that every reachable remote action is pinned to an immutable id."""
        violations: list[Violation] = []

        for action, via in refs:
            # Accept a full SHA-1 or SHA-256 object id in either case.
            if action.type in REMOTE_ACTION_TYPES and action.ref and not SHA_RE.match(action.ref):
                message = f"Action {action.owner}/{action.repo} is not pinned to SHA: {action.ref}"
            elif action.type == ActionType.DOCKER and action.path and not DOCKER_DIGEST_RE.search(action.path):
                message = f"Docker action {action.path} is not pinned to a digest"
            else:
                continue
            violations.append(
                {
                    "workflow": workflow_path,
                    "rule": "require_pinned_actions",
                    "severity": "error",
                    "message": message + self._via(via),
                }
            )

        return violations

    def _check_branch_refs(self, workflow_path: str, refs: list[ReachableRef]) -> list[Violation]:
        """Check for branch refs in actions."""
        violations: list[Violation] = []

        for action, via in refs:
            # Common branch names
            if action.type in REMOTE_ACTION_TYPES and action.ref and action.ref in MUTABLE_BRANCH_REFS:
                violations.append(
                    {
                        "workflow": workflow_path,
                        "rule": "forbid_branch_refs",
                        "severity": "error",
                        "message": f"Action {action.owner}/{action.repo} uses branch ref: {action.ref}{self._via(via)}",
                    }
                )

        return violations

    def _check_action_allowlist(self, workflow_path: str, refs: list[ReachableRef]) -> list[Violation]:
        """Check allowed/denied actions."""
        violations: list[Violation] = []

        for action, via in refs:
            if action.type in REMOTE_ACTION_TYPES:
                action_id = f"{action.owner}/{action.repo}"

                # Check denied list
                for denied in self.policy.denied_actions:
                    if self._matches_pattern(action_id, denied):
                        violations.append(
                            {
                                "workflow": workflow_path,
                                "rule": "denied_actions",
                                "severity": "error",
                                "message": f"Action {action_id} is denied by policy{self._via(via)}",
                            }
                        )

                # Check allowed list (if specified)
                if self.policy.allowed_actions:
                    allowed = any(self._matches_pattern(action_id, pattern) for pattern in self.policy.allowed_actions)
                    if not allowed:
                        violations.append(
                            {
                                "workflow": workflow_path,
                                "rule": "allowed_actions",
                                "severity": "error",
                                "message": f"Action {action_id} is not in allowed list{self._via(via)}",
                            }
                        )

        return violations

    def _check_pr_concurrency(self, workflow_path: str, workflow: WorkflowMeta) -> list[Violation]:
        """Check if PR workflows have concurrency set."""
        violations: list[Violation] = []

        # Check if workflow is triggered by PR
        pr_triggers = {"pull_request", "pull_request_target"}
        has_pr_trigger = any(t in pr_triggers for t in workflow.triggers)

        if has_pr_trigger and not workflow.concurrency:
            violations.append(
                {
                    "workflow": workflow_path,
                    "rule": "require_concurrency_on_pr",
                    "severity": "warning",
                    "message": "PR workflow should have concurrency group to prevent resource waste",
                }
            )

        return violations

    def _matches_pattern(self, action_id: str, pattern: str) -> bool:
        """Check if action ID matches pattern (glob wildcards), ignoring case.

        GitHub resolves owner and repository names case-insensitively, so
        `Evil/Action` runs the same code as `evil/action`; a case-sensitive match
        let a deny pattern be bypassed by changing case. fnmatchcase on lowered
        strings keeps every character outside ``*``, ``?`` and ``[seq]`` literal
        (a regex built from the pattern would let a dot match anything and raise
        on an unbalanced bracket) and behaves the same on every OS.
        """
        return fnmatchcase(action_id.lower(), pattern.lower())
