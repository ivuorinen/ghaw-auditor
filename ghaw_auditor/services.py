"""Service layer for orchestrating audit operations."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ghaw_auditor.analyzer import Analyzer
from ghaw_auditor.differ import Differ
from ghaw_auditor.models import (
    ActionDiff,
    ActionManifest,
    ActionRef,
    ActionType,
    Violation,
    WorkflowDiff,
    WorkflowMeta,
)
from ghaw_auditor.parser import Parser
from ghaw_auditor.policy import PolicyValidator, local_action_key
from ghaw_auditor.resolver import Resolver
from ghaw_auditor.scanner import Scanner

logger = logging.getLogger(__name__)


class Closeable(Protocol):
    """Anything owning an OS resource that must be released."""

    def close(self) -> None:
        """Release the underlying resource."""


@dataclass
class ScanResult:
    """Result of a scan operation.

    ``parse_errors`` maps a workflow or local-action path to the reason it could
    not be parsed. A non-empty mapping means every other field describes only part
    of the repository, so callers must not report a clean policy result from it:
    an unparsed file is unverified, not compliant.

    ``unresolved_actions`` maps the key of every action an online scan could not
    resolve to the reason, so reports can say "resolved X of Y" instead of
    presenting a short inventory as complete.
    """

    workflows: dict[str, WorkflowMeta]
    actions: dict[str, ActionManifest]
    violations: list[Violation]
    analysis: dict[str, Any]
    workflow_count: int
    action_count: int
    unique_action_count: int
    parse_errors: dict[str, str] = field(default_factory=dict)
    unique_actions: dict[str, ActionRef] = field(default_factory=dict)
    unresolved_actions: dict[str, str] = field(default_factory=dict)


class AuditService:
    """Orchestrates the audit workflow."""

    def __init__(
        self,
        scanner: Scanner,
        parser: Parser,
        analyzer: Analyzer,
        resolver: Resolver | None = None,
        validator: PolicyValidator | None = None,
        closeables: Sequence[Closeable] = (),
    ) -> None:
        """Initialize audit service.

        ``closeables`` are OS-resource owners created by the composition root
        (the disk cache's sqlite connection, the HTTP connection pool). The
        service owns closing them so the caller can use a single ``with``.
        """
        self.scanner = scanner
        self.parser = parser
        self.analyzer = analyzer
        self.resolver = resolver
        self.validator = validator
        self._closeables = list(closeables)

    def close(self) -> None:
        """Release every resource the factory opened for this service."""
        for closeable in self._closeables:
            try:
                closeable.close()
            except Exception:  # a failed close must not mask the audit result
                logger.debug("Failed to close %r", closeable, exc_info=True)
        self._closeables.clear()

    def __enter__(self) -> AuditService:
        """Context manager entry."""
        return self

    def __exit__(self, *args: object) -> None:
        """Context manager exit."""
        self.close()

    def _relative(self, path: Path) -> str:
        """Path relative to the scanned repository, as used for result keys."""
        return str(path.relative_to(self.scanner.repo_path))

    def _parse_local_action(self, action_file: Path, parse_errors: dict[str, str]) -> ActionManifest | None:
        """Parse one first-party action manifest, or record why it could not be.

        A manifest that fails to parse goes into ``parse_errors`` because the
        references inside it are then unverified; returning None alone would let
        enforcement pass without them.
        """
        try:
            return self.parser.parse_action(action_file)
        except Exception as e:  # recorded as unverified, never dropped
            rel_path = self._relative(action_file)
            parse_errors[rel_path] = f"{type(e).__name__}: {e}"
            logger.error(f"Failed to parse action {rel_path}: {e}")
            return None

    def _parse_local_actions(self, action_files: list[Path], parse_errors: dict[str, str]) -> dict[str, ActionManifest]:
        """Parse every first-party action manifest, keyed by its directory.

        The key is the action directory relative to the repository in POSIX form
        (``.github/actions/setup``), which is what a workflow's ``uses: ./…``
        reference names. The policy validator follows these to check the actions
        a local composite action runs.
        """
        manifests: dict[str, ActionManifest] = {}
        for action_file in action_files:
            manifest = self._parse_local_action(action_file, parse_errors)
            if manifest is not None:
                manifests[action_file.parent.relative_to(self.scanner.repo_path).as_posix()] = manifest
        return manifests

    def _add_referenced_local_actions(
        self,
        workflows: dict[str, WorkflowMeta],
        manifests: dict[str, ActionManifest],
        parse_errors: dict[str, str],
    ) -> None:
        """Parse the local actions the workflows use that discovery did not reach.

        Discovery prunes ``Scanner.SKIP_DIRS`` (``build``, ``dist``, ``venv``, …)
        to keep vendored manifests out of the inventory, but a workflow can still
        run ``uses: ./build/setup``. With no manifest for it the validator could
        not follow that composite, so a denied action inside it passed
        ``--enforce``. References are followed transitively and stored under the
        key the reference names; a path that resolves outside the repository is
        never read and is recorded as unverified, and so is a referenced
        directory with no manifest in the checkout.

        Every reached composite is expanded, discovered or not: discovery found
        `.github/actions/outer`, but its `./build/inner` was never queued while
        a manifest that was already known counted as done, so `outer` hid a
        denied action again. ``expanded`` is what ends cycles, not ``manifests``.
        """
        pending = [
            ref.path
            for wf in workflows.values()
            for ref in wf.actions_used
            if ref.type == ActionType.LOCAL and ref.path
        ]
        expanded: set[str] = set()
        while pending:
            key = local_action_key(pending.pop())
            if key in expanded:
                continue
            expanded.add(key)
            manifest = manifests.get(key) or self._load_local_action(key, parse_errors)
            if manifest is None:
                continue
            manifests[key] = manifest
            pending.extend(ref.path for ref in manifest.actions_used if ref.type == ActionType.LOCAL and ref.path)

    def _load_local_action(self, key: str, parse_errors: dict[str, str]) -> ActionManifest | None:
        """Parse the manifest in the action directory key names, if it is in the repository.

        A directory that resolves outside the repository (`./../x`, or a
        directory symlink out of the checkout) is refused and recorded under
        the reference: skipping it silently let the validator skip whatever
        that action runs, so an otherwise clean `--enforce` scan passed, while
        an `action.yml` symlinked out of the checkout already failed it.

        A directory that cannot be resolved, such as a symlink to itself, is
        recorded the same way. Resolution is strict so that a loop raises on
        every Python: ``RuntimeError`` before 3.13, ``OSError`` from 3.13, where
        a non-strict ``resolve`` returns the loop unresolved and it passed as a
        missing directory. Before 3.13 the error escaped `scan` and the run
        exited 2 without writing any report. A path that does not exist is
        resolved non-strictly, because only where it points matters.

        A directory with no `action.yml` or `action.yaml` in the checkout is
        recorded as unverified too. The runner reads the manifest when the step
        runs, so an earlier step can write one (or check out another repository
        there), and skipping the reference left whatever it runs unchecked.
        """
        repo = self.scanner.repo_path
        path = repo / key
        try:
            # The fallback is inside the outer handler: before Python 3.13 it
            # raises RuntimeError for a missing component that leads back into
            # a loop (`missing/../loop`), and a sibling `except` does not catch it.
            try:
                directory = path.resolve(strict=True)
            except FileNotFoundError:
                directory = path.resolve()
            if not directory.is_relative_to(repo):
                parse_errors[key] = "action directory resolves outside the repository; not read"
                return None
            # Before Python 3.14, probing a directory that cannot be searched
            # raises PermissionError instead of answering False.
            action_file = next((f for f in (directory / "action.yml", directory / "action.yaml") if f.is_file()), None)
        except (OSError, RuntimeError):
            parse_errors[key] = "action directory cannot be resolved (a symlink loop or unreadable path); not read"
            return None
        if action_file is None:
            parse_errors[key] = "no action.yml or action.yaml at this path in the repository; not verified"
            return None
        return self._parse_local_action(action_file, parse_errors)

    def scan(self, offline: bool = False) -> ScanResult:
        """Execute scan workflow and return results."""
        workflow_files = self.scanner.find_workflows()
        action_files = self.scanner.find_actions()
        parse_errors: dict[str, str] = {}

        workflows: dict[str, WorkflowMeta] = {}
        for wf_file in workflow_files:
            rel_path = self._relative(wf_file)
            try:
                workflows[rel_path] = self.parser.parse_workflow(wf_file)
            except Exception as e:
                # Any failure, including malformed shapes that surface as
                # AttributeError/TypeError deep in the parser, leaves this file
                # unverified. Record it so enforcement cannot pass without it.
                parse_errors[rel_path] = f"{type(e).__name__}: {e}"
                logger.error(f"Failed to parse workflow {rel_path}: {e}")

        local_actions = self._parse_local_actions(action_files, parse_errors)
        self._add_referenced_local_actions(workflows, local_actions, parse_errors)

        all_actions = [action for workflow in workflows.values() for action in workflow.actions_used]
        unique_actions = self.analyzer.deduplicate_actions(all_actions)

        actions: dict[str, ActionManifest] = {}
        unresolved: dict[str, str] = {}
        if not offline and self.resolver:
            # Paired before resolution, while every canonical_key() is still the tag key.
            occurrences = [(ref, unique_actions[ref.canonical_key()]) for ref in all_actions]
            actions = self.resolver.resolve_actions(list(unique_actions.values()))
            unresolved = dict(self.resolver.last_failures)
            self._propagate_resolved_shas(occurrences)

        analysis = self.analyzer.analyze_workflows(workflows, actions)

        violations: list[Violation] = []
        if self.validator:
            violations = self.validator.validate(workflows, local_actions)

        return ScanResult(
            workflows=workflows,
            actions=actions,
            violations=violations,
            analysis=analysis,
            workflow_count=len(workflow_files),
            action_count=len(action_files),
            unique_action_count=len(unique_actions),
            parse_errors=parse_errors,
            unique_actions=unique_actions,
            unresolved_actions=unresolved,
        )

    @staticmethod
    def _propagate_resolved_shas(occurrences: list[tuple[ActionRef, ActionRef]]) -> None:
        """Copy each representative's resolved SHA onto every other occurrence.

        The resolver receives one de-duplicated ActionRef per key and sets
        ``resolved_sha`` on it alone; the other occurrences of the same
        `owner/repo@ref` kept the tag, so their ``canonical_key()`` no longer
        matched the resolved inventory and reports listed only the first user.
        Job lists share these objects.

        ``occurrences`` pairs each reference with its representative before
        resolution. Looking the representative up afterwards used a resolved
        reference's new SHA key, which can name a different reference written
        with that literal SHA; when that lookup had failed, its ``None`` replaced
        the SHA the tag had resolved to.
        """
        for ref, representative in occurrences:
            if representative is not ref:
                ref.resolved_sha = representative.resolved_sha


class DiffService:
    """Handles baseline comparison."""

    def __init__(self, differ: Differ) -> None:
        """Initialize diff service."""
        self.differ = differ

    def compare(
        self,
        workflows: dict[str, WorkflowMeta],
        actions: dict[str, ActionManifest],
    ) -> tuple[list[WorkflowDiff], list[ActionDiff]]:
        """Compare current state with baseline."""
        baseline = self.differ.load_baseline()
        workflow_diffs = self.differ.diff_workflows(baseline.workflows, workflows)
        action_diffs = self.differ.diff_actions(baseline.actions, actions)
        return workflow_diffs, action_diffs
