"""GitHub API client for resolving actions and refs."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from tenacity import RetryCallState, retry, retry_if_exception, stop_after_attempt, wait_exponential
from tenacity.stop import stop_base

logger = logging.getLogger(__name__)

# Suppress httpx INFO logging (we handle logging ourselves)
logging.getLogger("httpx").setLevel(logging.WARNING)

# Longest a single retry waits for a rate-limit window. The unauthenticated
# limit resets hourly; blocking that long would stall the scan, so the retry
# gives up and the action is reported unresolved with the real reason.
MAX_RATE_LIMIT_WAIT = 60.0

_exponential_wait = wait_exponential(multiplier=1, min=2, max=30)


class RateLimitError(httpx.HTTPStatusError):
    """An HTTPStatusError that GitHub rate limiting caused; its text says so.

    httpx's own message names only the status and URL, so a 403 from a spent
    quota read like a token-permission failure in ``unresolved.json`` and the
    report, while the classification reached the log alone. As a subclass it
    still carries the response the retry predicate and the wait read.
    """


def is_rate_limited(response: httpx.Response) -> bool:
    """True when a 403/429 is GitHub rate limiting rather than an auth failure.

    GitHub answers an exhausted primary limit with 403 or 429 and
    ``x-ratelimit-remaining: 0``, and a secondary limit with ``retry-after``.
    The status is checked first so other responses never need headers.
    """
    if response.status_code not in (403, 429):
        return False
    headers = response.headers
    return headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers


def should_retry_http_error(exception: BaseException) -> bool:
    """Determine if an HTTP error should be retried.

    Retry on:
    - Network errors (RequestError)
    - Server errors (5xx)
    - Rate limiting (429, or 403 carrying rate-limit headers)

    Don't retry on:
    - 404 (not found - won't change on retry)
    - 401/403 (auth errors - won't change on retry)
    - 400 (bad request - won't change on retry)
    """
    if isinstance(exception, httpx.RequestError):
        # Network errors - retry
        return True

    if isinstance(exception, httpx.HTTPStatusError):
        status_code = exception.response.status_code
        if status_code == 429 or 500 <= status_code < 600:
            return True
        return status_code == 403 and is_rate_limited(exception.response)

    return False


def wait_for_retry(retry_state: RetryCallState) -> float:
    """Seconds to wait before the next attempt.

    Honours ``retry-after`` (seconds) or, with the quota spent,
    ``x-ratelimit-reset`` (epoch seconds); a fixed exponential backoff used to
    burn every attempt before the window reopened. The delay is returned whole,
    never shortened: :class:`StopWhenWaitExceedsBudget` decides whether it is
    worth waiting. Anything else falls back to exponential backoff.
    """
    outcome = retry_state.outcome
    error = outcome.exception() if outcome is not None else None
    if isinstance(error, httpx.HTTPStatusError) and is_rate_limited(error.response):
        headers = error.response.headers
        try:
            if "retry-after" in headers:
                return float(headers["retry-after"])
            return max(float(headers["x-ratelimit-reset"]) - time.time(), 0.0)
        except (KeyError, ValueError):
            pass
    return float(_exponential_wait(retry_state))


class StopWhenWaitExceedsBudget(stop_base):
    """Give up when the next wait is longer than MAX_RATE_LIMIT_WAIT.

    tenacity computes the wait before it consults ``stop``, so
    ``upcoming_sleep`` is the delay GitHub asked for. Capping that delay retried
    before the window reopened: GitHub refused again, two more requests went
    against a spent quota, and a resolver worker was held for two minutes before
    failing anyway. tenacity's ``stop_before_delay`` bounds the total time since
    the first attempt instead, which would also cut network-error retries short.
    A ``stop_base`` subclass because tenacity types ``|`` for those only.
    """

    def __call__(self, retry_state: RetryCallState) -> bool:
        """True when the delay GitHub asked for is over the budget."""
        return retry_state.upcoming_sleep > MAX_RATE_LIMIT_WAIT


class GitHubClient:
    """GitHub API client with rate limiting and retries.

    Talks to github.com only: ``base_url`` is fixed because file content comes
    from raw.githubusercontent.com, and a configurable API host would send a
    GitHub Enterprise token to github.com for those requests.
    """

    base_url = "https://api.github.com"

    def __init__(self, token: str | None = None) -> None:
        """Initialize GitHub client."""
        self.has_token = bool(token)
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            self.headers["Authorization"] = f"Bearer {token}"

        self.client = httpx.Client(headers=self.headers, timeout=30.0, follow_redirects=True)

    def _rate_limit_message(self, target: str) -> str:
        """Log line for a rate-limited request, pointing at the token when there is none."""
        hint = "" if self.has_token else " (unauthenticated: set GITHUB_TOKEN)"
        return f"GitHub API rate limit exceeded{hint}: {target}"

    @retry(
        retry=retry_if_exception(should_retry_http_error),
        wait=wait_for_retry,
        stop=stop_after_attempt(3) | StopWhenWaitExceedsBudget(),
        # Without reraise, tenacity wraps the final error in RetryError and the
        # status code, URL and reason never reach the caller or the logs.
        reraise=True,
    )
    def get_ref_sha(self, owner: str, repo: str, ref: str) -> str:
        """Resolve a ref (tag/branch) to a SHA."""
        url = f"{self.base_url}/repos/{owner}/{repo}/commits/{ref}"
        logger.debug(f"Fetching ref SHA: {owner}/{repo}@{ref}")

        try:
            response = self.client.get(url)
            response.raise_for_status()
            sha: str = response.json()["sha"]
            logger.debug(f"Resolved {owner}/{repo}@{ref} -> {sha}")
            return sha
        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            if status_code == 404:
                logger.error(f"Action not found: {owner}/{repo}@{ref}")
            elif is_rate_limited(e.response):
                message = self._rate_limit_message(f"{owner}/{repo}@{ref}")
                logger.error(message)
                raise RateLimitError(message, request=e.request, response=e.response) from e
            elif status_code == 403:
                logger.error(f"Access denied (check token permissions): {owner}/{repo}@{ref}")
            elif status_code == 401:
                logger.error(f"Authentication required: {owner}/{repo}@{ref}")
            else:
                # Reached only from raise_for_status, so the code is 4xx/5xx by
                # construction; no range guard is needed.
                logger.warning(f"HTTP {status_code} fetching {url}")
            raise

    @retry(
        retry=retry_if_exception(should_retry_http_error),
        wait=wait_for_retry,
        stop=stop_after_attempt(3) | StopWhenWaitExceedsBudget(),
        # Without reraise, tenacity wraps the final error in RetryError and the
        # status code, URL and reason never reach the caller or the logs.
        reraise=True,
    )
    def get_file_content(self, owner: str, repo: str, path: str, ref: str) -> str:
        """Fetch raw file content at a specific ref."""
        # Use raw.githubusercontent.com for files
        raw_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{ref}/{path}"
        logger.debug(f"Fetching file: {owner}/{repo}/{path}@{ref}")

        try:
            response = self.client.get(raw_url)
            response.raise_for_status()
            content = response.text
            logger.debug(f"Downloaded {path} ({len(content)} bytes)")
            return content
        except httpx.HTTPStatusError as e:
            status_code = e.response.status_code
            # Don't log 404 as warning - it's expected when trying action.yml before action.yaml
            if status_code == 404:
                logger.debug(f"File not found: {path}")
            elif is_rate_limited(e.response):
                message = self._rate_limit_message(f"{owner}/{repo}/{path}")
                logger.error(message)
                raise RateLimitError(message, request=e.request, response=e.response) from e
            elif status_code == 403:
                logger.error(f"Access denied (check token permissions): {owner}/{repo}/{path}")
            elif status_code == 401:
                logger.error(f"Authentication required: {owner}/{repo}/{path}")
            else:
                # Reached only from raise_for_status, so the code is 4xx/5xx by
                # construction; no range guard is needed.
                logger.warning(f"HTTP {status_code} fetching {raw_url}")
            raise

    def close(self) -> None:
        """Close the HTTP client."""
        self.client.close()

    def __enter__(self) -> GitHubClient:
        """Context manager entry."""
        return self

    def __exit__(self, *args: Any) -> None:
        """Context manager exit."""
        self.close()
