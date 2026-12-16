"""Factory for creating audit services with dependency injection."""

from __future__ import annotations

from pathlib import Path

from ghaw_auditor.analyzer import Analyzer
from ghaw_auditor.cache import Cache
from ghaw_auditor.github_client import GitHubClient
from ghaw_auditor.models import Policy
from ghaw_auditor.parser import Parser
from ghaw_auditor.policy import PolicyValidator
from ghaw_auditor.resolver import Resolver
from ghaw_auditor.scanner import Scanner
from ghaw_auditor.services import AuditService, Closeable


class AuditServiceFactory:
    """Factory for creating audit services with configured dependencies."""

    @staticmethod
    def create(
        repo_path: Path,
        token: str | None = None,
        offline: bool = False,
        cache_dir: Path | None = None,
        concurrency: int = 4,
        policy: Policy | None = None,
        exclude_patterns: list[str] | None = None,
    ) -> AuditService:
        """Create configured audit service.

        Args:
            repo_path: Path to repository (resolved here, so every component
                compares paths against the same root)
            token: GitHub API token
            offline: Disable API calls; no cache or HTTP client is opened
            cache_dir: Cache directory path
            concurrency: API concurrency level
            policy: Policy configuration; ``None`` applies the documented
                defaults, so ``scan --enforce`` without ``--policy-file``
                enforces the same rules as ``validate --enforce``
            exclude_patterns: File exclusion patterns

        Returns:
            Configured AuditService instance
        """
        repo_path = repo_path.resolve()
        scanner = Scanner(repo_path, exclude_patterns=exclude_patterns or [])
        parser = Parser(repo_path)
        analyzer = Analyzer()
        validator = PolicyValidator(policy or Policy())

        # This is the composition root, so it owns every OS resource it opens and
        # hands ownership to the service, which closes them on exit. The cache
        # and HTTP client serve only the resolver, so offline runs open neither.
        closeables: list[Closeable] = []
        resolver = None
        if not offline:
            cache = Cache(cache_dir)
            client = GitHubClient(token)
            closeables.extend([cache, client])
            resolver = Resolver(client, cache, repo_path, concurrency)

        return AuditService(scanner, parser, analyzer, resolver, validator, closeables=closeables)
