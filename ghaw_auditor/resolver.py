"""Action resolver for GitHub actions."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

from ghaw_auditor.cache import Cache
from ghaw_auditor.github_client import GitHubClient, RateLimitError
from ghaw_auditor.models import ActionManifest, ActionRef, ActionType
from ghaw_auditor.parser import Parser

logger = logging.getLogger(__name__)


class ManifestFetchError(Exception):
    """A manifest fetch failed for a reason other than the file being absent.

    Distinguishes "this action has no action.yml" from "GitHub returned 503" or
    "the token is rate-limited", which need completely different remedies.
    """


class Resolver:
    """Resolves action references and fetches manifests."""

    def __init__(
        self,
        github_client: GitHubClient,
        cache: Cache,
        repo_path: Path,
        concurrency: int = 4,
    ) -> None:
        """Initialize resolver.

        ``last_failures`` maps the pre-resolution key of every action the most
        recent ``resolve_actions`` call could not resolve to the reason, so the
        caller can report a partial inventory as partial instead of dropping the
        failures into the log. Workers only assign distinct keys, which is
        atomic under the GIL.
        """
        self.github_client = github_client
        self.cache = cache
        self.parser = Parser(repo_path)
        self.repo_path = repo_path
        self.concurrency = concurrency
        self.last_failures: dict[str, str] = {}

    def resolve_actions(self, actions: list[ActionRef]) -> dict[str, ActionManifest]:
        """Resolve multiple action references in parallel.

        Each key is read before its action is submitted. A worker sets
        ``resolved_sha``, which changes ``canonical_key()``, and a dict
        comprehension evaluates ``submit`` before the value; a worker that had
        already finished made a failure land under its SHA key, not the tag key
        the caller reports.
        """
        resolved: dict[str, ActionManifest] = {}
        self.last_failures = {}

        with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
            keyed = [(action.canonical_key(), action) for action in actions]
            futures = {executor.submit(self._resolve_action, action): key for key, action in keyed}

            for future in as_completed(futures):
                original_key = futures[future]
                try:
                    key, manifest = future.result()
                    if key and manifest:
                        resolved[key] = manifest
                except Exception as e:
                    logger.error(f"Failed to resolve {original_key}: {e}")
                    self.last_failures[original_key] = str(e)

        return resolved

    def _resolve_action(self, action: ActionRef) -> tuple[str, ActionManifest | None]:
        """Resolve a single action reference."""
        if action.type == ActionType.LOCAL:
            return self._resolve_local_action(action)
        elif action.type == ActionType.GITHUB:
            return self._resolve_github_action(action)
        elif action.type == ActionType.DOCKER:
            # Docker actions don't have manifests to parse
            return action.canonical_key(), None
        return "", None

    def _resolve_local_action(self, action: ActionRef) -> tuple[str, ActionManifest | None]:
        """Resolve a local action."""
        if not action.path:
            return "", None

        # Remove leading ./ prefix only
        clean_path = action.path[2:] if action.path.startswith("./") else action.path
        action_path = self.repo_path / clean_path

        # If action_path is a directory, look for action.yml/yaml inside
        # If it's a file path, look in parent directory
        if action_path.is_dir():
            for name in ("action.yml", "action.yaml"):
                manifest_path = action_path / name
                if manifest_path.exists():
                    try:
                        manifest = self.parser.parse_action(manifest_path)
                        return action.canonical_key(), manifest
                    except Exception as e:
                        logger.error(f"Failed to parse local action {manifest_path}: {e}")
                        continue
        else:
            # Try as parent directory
            parent = action_path.parent if action_path.name.startswith("action.") else action_path
            for name in ("action.yml", "action.yaml"):
                manifest_path = parent / name
                if manifest_path.exists():
                    try:
                        manifest = self.parser.parse_action(manifest_path)
                        return action.canonical_key(), manifest
                    except Exception as e:
                        logger.error(f"Failed to parse local action {manifest_path}: {e}")
                        continue

        logger.warning(f"Local action manifest not found: {action_path}")
        self.last_failures[action.canonical_key()] = f"no parseable action.yml/action.yaml under {clean_path}"
        return "", None

    def _fetch_manifest_content(self, action: ActionRef, sha: str, manifest_path: str) -> str | None:
        """Fetch an action manifest, trying action.yml then action.yaml.

        Returns None only when both filenames returned 404 -- the manifest
        genuinely does not exist. Any other failure raises ManifestFetchError,
        so the caller cannot report a server error or a rate limit as
        "manifest not found" and send users to the wrong repository.
        """
        base_path = f"{manifest_path}/" if manifest_path else ""

        for name in ("action.yml", "action.yaml"):
            file_path = f"{base_path}{name}"
            try:
                return self.github_client.get_file_content(action.owner or "", action.repo or "", file_path, sha)
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue  # only a real 404 justifies trying the other extension
                if isinstance(e, RateLimitError):
                    message = str(e)  # says rate limit; the status alone reads as access denied
                else:
                    message = f"HTTP {e.response.status_code} fetching {file_path} for {action.owner}/{action.repo}"
                logger.error(message)
                raise ManifestFetchError(message) from e
            except Exception as e:
                message = f"Failed fetching {file_path} for {action.owner}/{action.repo}: {e}"
                logger.error(message)
                raise ManifestFetchError(message) from e

        return None

    def _resolve_github_action(self, action: ActionRef) -> tuple[str, ActionManifest | None]:
        """Resolve a GitHub action."""
        if not action.owner or not action.repo or not action.ref:
            return "", None

        # The key callers know this action by; canonical_key() changes once
        # resolved_sha is set below.
        original_key = action.canonical_key()

        # Resolve ref to SHA
        cache_key = self.cache.make_key("ref", action.owner, action.repo, action.ref)
        sha = self.cache.get(cache_key)

        if not sha:
            try:
                sha = self.github_client.get_ref_sha(action.owner, action.repo, action.ref)
                self.cache.set(cache_key, sha)
            except Exception as e:
                logger.error(f"Failed to resolve ref {action.owner}/{action.repo}@{action.ref}: {e}")
                self.last_failures[original_key] = f"ref lookup failed: {e}"
                return "", None

        action.resolved_sha = sha

        # Fetch action manifest
        manifest_path = action.path if action.path and action.path != "action.yml" else ""
        manifest_key = self.cache.make_key("manifest", action.owner, action.repo, sha, manifest_path)
        manifest_content = self.cache.get(manifest_key)

        if not manifest_content:
            try:
                manifest_content = self._fetch_manifest_content(action, sha, manifest_path)
            except ManifestFetchError as e:
                # Already logged with the status code. Not a missing manifest,
                # so do not claim one.
                self.last_failures[original_key] = str(e)
                return "", None
            if manifest_content:
                self.cache.set(manifest_key, manifest_content)

        if not manifest_content:
            location = f"{action.owner}/{action.repo}"
            if manifest_path:
                location = f"{location}/{manifest_path}"
            logger.error(f"Action manifest not found: {location} (tried action.yml and action.yaml)")
            self.last_failures[original_key] = f"manifest not found in {location} (tried action.yml and action.yaml)"
            return action.canonical_key(), None

        # Parse manifest straight from the fetched text — no temp file, so there
        # is nothing to leak when parsing fails on a malformed upstream manifest.
        try:
            manifest = self.parser.parse_action_content(
                manifest_content,
                origin=f"{action.owner}/{action.repo}/{manifest_path or 'action.yml'}@{sha}",
                default_name=action.repo,
            )
            return action.canonical_key(), manifest
        except Exception as e:
            logger.error(f"Failed to parse manifest for {action.canonical_key()}: {e}")
            self.last_failures[original_key] = f"manifest parse failed: {e}"
            return "", None
