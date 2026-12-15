"""YAML parser for workflow and action files."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable, Iterator
from itertools import chain
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.constructor import SafeConstructor
from ruamel.yaml.nodes import MappingNode, Node

from ghaw_auditor.models import (
    ActionInput,
    ActionManifest,
    ActionOutput,
    ActionRef,
    ActionType,
    Container,
    JobMeta,
    PermissionLevel,
    Permissions,
    ReusableContract,
    Service,
    Strategy,
    WorkflowMeta,
)

logger = logging.getLogger(__name__)

# Secret references are found inside expression bodies, not by matching a whole
# `${{ secrets.NAME }}`: that missed `secrets.A || github.token`, `secrets['A']`
# and `toJSON(secrets)`, which exposes every secret.
#
# One left-to-right pass over an expression body. A single-quoted string literal
# (GitHub escapes a quote by doubling it) is consumed whole, so the text inside
# `'secrets.FAKE'` or `'toJSON(secrets)'` is never read as a reference; matching
# each pattern over the raw body recorded both. The index form `secrets['NAME']`
# is the first alternative, so its quoted name is taken before a literal can be.
# A property access (a dot, optional whitespace, a name) is consumed as one
# token, so a `secrets` after a dot is a property of another object, never the
# root context: `github.event.client_payload.secrets.TOKEN` counted as a secret
# named TOKEN, and a one-character lookbehind still let `payload. secrets.TOKEN`
# through, since the expression lexer allows whitespace around the dot.
_SECRET_TOKEN_RE = re.compile(
    r"\bsecrets\s*\[\s*['\"](?P<indexed>[^'\"]+)['\"]\s*\]"
    r"|'(?:[^']|'')*'"
    r"|\.\s*\w+"
    r"|\bsecrets\s*\.\s*(?P<dotted>\w+)"
    r"|(?P<all>\b(?i:tojson)\s*\(\s*secrets\s*\))"
)

# Recorded in `secrets_used` when an expression serialises the whole secrets
# context (`toJSON(secrets)`): every secret is exposed, not a named one.
ALL_SECRETS = "*"


# What can end an expression: a quote, which starts or ends a string literal
# (a doubled quote toggles twice), or a closing `}}`.
_EXPRESSION_DELIMITER_RE = re.compile(r"'|\}\}")


def _expressions(text: str) -> Iterator[str]:
    """Yield the body of every `${{ … }}` expression in text, left to right.

    An expression ends where GitHub's TemplateReader ends it: at the first `}}`
    outside a single-quoted string literal, so `${{ '}} ${{ secrets.X }}' }}`
    is one expression returning text, not a reference to X. An expression with
    no end makes the whole scalar literal text to GitHub, so the scan stops.

    Each character is passed once: a delimiter scan runs from an opening to its
    end, and the next opening is searched from there. The lazy regex
    `findall(r"\\$\\{\\{(.*?)\\}\\}")` this replaced rescanned the rest of the
    string from every unclosed `${{`, about 15 s on a 64 KB scalar.
    """
    start = text.find("${{")
    while start != -1:
        in_string = False
        for delimiter in _EXPRESSION_DELIMITER_RE.finditer(text, start + 3):
            if delimiter[0] == "'":
                in_string = not in_string
            elif not in_string:
                end = delimiter.start()
                break
        else:
            return
        yield text[start + 3 : end]
        start = text.find("${{", end + 2)


class _GitHubConstructor(SafeConstructor):
    """Build YAML values the way GitHub's workflow parser reads them.

    GitHub's reader (``YamlObjectReader`` in actions/runner) knows the YAML 1.2
    core types only: null, boolean, number and string scalars. ruamel's safe
    constructor also builds YAML 1.1 types, so a plain `2024-01-01` loaded as a
    ``date`` and failed every string field: a workflow with
    `env: {RELEASE: 2024-01-01}` was reported as unparseable and never checked,
    though GitHub reads the value as the string it is.

    GitHub ignores a tag on a collection, so `steps: !!pairs [uses: x/y@main]`
    runs as an ordinary list of steps. ruamel built `!!pairs` as tuples,
    `!!omap` as one mapping and `!!set` as a set, and the workflow was reported
    as unparseable.

    `!!binary` is refused, as GitHub refuses a scalar tag outside the core
    schema. It loaded as ``bytes``, and bytes that are not UTF-8 aborted the
    whole scan when the report was written, losing every other file's results.
    """

    def construct_by_node_kind(self, node: Node) -> Any:
        """Build a tagged collection from its node kind, ignoring the tag."""
        if isinstance(node, MappingNode):
            return self.construct_yaml_map(node)
        return self.construct_yaml_seq(node)


_GitHubConstructor.add_constructor("tag:yaml.org,2002:timestamp", SafeConstructor.construct_yaml_str)
_GitHubConstructor.add_constructor("tag:yaml.org,2002:binary", SafeConstructor.construct_undefined)
for _tag in ("omap", "pairs", "set"):
    _GitHubConstructor.add_constructor(f"tag:yaml.org,2002:{_tag}", _GitHubConstructor.construct_by_node_kind)

# GitHub's limits on a parsed document, from actions/runner's workflow parser:
# YamlObjectReader stops after 50,000 nodes and counts again the nodes an alias
# replays, and ParseOptions.MaxResultSize caps the result at 10 MB, two bytes a
# character. ruamel loads an alias as the same object, so
# `aN: &aN [*aPrev, *aPrev]` loads at once and doubles at every level wherever
# the value is written out: 841 bytes wrote a 1 GB workflows.json.
_MAX_YAML_NODES = 50_000
_MAX_YAML_CHARACTERS = 10 * 1024 * 1024 // 2


def _expanded_size(value: Any, sizes: dict[int, tuple[int, int]], open_ids: set[int]) -> tuple[int, int]:
    """Return the nodes and characters of value with every alias written out.

    Nodes are counted as GitHub's reader counts them: one for a scalar, two
    (start and end) for a collection. Each object is measured once, by
    identity, so the walk is linear in the loaded document however far its
    aliases expand. A collection met again while it is still being measured
    contains itself, and its expansion never ends.
    """
    key = id(value)
    if key in sizes:
        return sizes[key]
    if key in open_ids:
        raise ValueError("a YAML alias refers to a collection that contains it; not read")
    children: Iterable[Any]
    if isinstance(value, dict):
        children = chain(value, value.values())
    elif isinstance(value, list | tuple):  # a tuple is a sequence used as a mapping key
        children = value
    else:
        try:
            text = value if isinstance(value, str) else str(value)
        except ValueError:  # an int past sys.get_int_max_str_digits(); no report can hold it
            raise ValueError(f"an integer has more than {sys.get_int_max_str_digits()} digits; not read") from None
        sizes[key] = (1, len(text))
        return sizes[key]
    open_ids.add(key)
    nodes, characters = 2, 0
    for child in children:
        child_nodes, child_characters = _expanded_size(child, sizes, open_ids)
        nodes += child_nodes
        characters += child_characters
    open_ids.remove(key)
    sizes[key] = (nodes, characters)
    return sizes[key]


def _check_expansion(data: Any) -> None:
    """Refuse a document that GitHub would not read once its aliases are written out.

    A recursive alias (`l: &l [*l]`) never finishes expanding; it crashed the
    report writer with "Circular reference detected" and aborted the scan.
    """
    nodes, characters = _expanded_size(data, {}, set())
    if nodes > _MAX_YAML_NODES:
        raise ValueError(f"the document expands past GitHub's limit of {_MAX_YAML_NODES:,} YAML nodes; not read")
    if characters > _MAX_YAML_CHARACTERS:
        raise ValueError(f"the document expands past GitHub's limit of {_MAX_YAML_CHARACTERS:,} characters; not read")


class Parser:
    """Parse workflow and action YAML files."""

    def __init__(self, repo_path: Path | None = None) -> None:
        """Initialize parser.

        The path is resolved because Scanner yields resolved file paths; an
        unresolved root reached through a symlink (macOS ``/var``) made every
        ``relative_to`` call fail.
        """
        self.repo_path = (repo_path or Path.cwd()).resolve()

    @staticmethod
    def _load(content: str) -> Any:
        """Parse YAML with a per-call loader.

        ruamel's ``YAML`` instance keeps reader/scanner/parser state while
        loading, and the resolver calls this parser from worker threads; a shared
        instance made concurrent parses fail or return another document's data.
        Values are built by :class:`_GitHubConstructor`, and a document that
        expands past GitHub's limits is refused before anything walks it.
        """
        yaml = YAML(typ="safe")
        yaml.Constructor = _GitHubConstructor
        data = yaml.load(content)
        _check_expansion(data)
        return data

    def _read(self, path: Path) -> str:
        """Read a file of the repository, refusing one that resolves outside it.

        Scanner paths are not resolved, so a workflow or action.yml symlinked
        to a file outside the checkout was read like any other, and a YAML
        error quoted a line of that file into parse_errors, the console and the
        report. Symlinks that stay inside the repository are still followed.
        The error names the repository path, never the target.
        """
        resolved = path.resolve()
        if not resolved.is_relative_to(self.repo_path):
            raise ValueError(f"{path.name} resolves outside the repository; not read")
        with open(resolved, encoding="utf-8") as f:
            return f.read()

    def parse_workflow(self, path: Path) -> WorkflowMeta:
        """Parse a workflow file."""
        data = self._load(self._read(path))

        if not data:
            raise ValueError(f"Empty workflow file: {path}")
        if not isinstance(data, dict):
            raise ValueError(f"Workflow file must contain a YAML mapping: {path}")

        name = data.get("name", path.stem)
        triggers = self._extract_triggers(data.get("on", {}))
        permissions = self._parse_permissions(data.get("permissions"))
        env = data.get("env", {})
        concurrency = data.get("concurrency")
        defaults = data.get("defaults", {})

        # Check if reusable workflow
        is_reusable = "workflow_call" in triggers
        reusable_contract = None
        if is_reusable:
            on_data = data.get("on", {})
            if isinstance(on_data, dict) and "workflow_call" in on_data:
                call_data = on_data["workflow_call"]
                if call_data is not None:
                    reusable_contract = ReusableContract(
                        inputs=call_data.get("inputs", {}),
                        outputs=call_data.get("outputs", {}),
                        secrets=call_data.get("secrets", {}),
                    )

        # Parse jobs. Workflow-level env and defaults can reference secrets too.
        jobs = {}
        secrets_used: set[str] = self._extract_secrets([env, defaults])
        actions_used: list[ActionRef] = []

        jobs_data = data.get("jobs")
        if jobs_data:
            for job_name, job_data in jobs_data.items():
                job_meta = self._parse_job(job_name, job_data, path)
                jobs[job_name] = job_meta
                secrets_used.update(job_meta.secrets_used)
                actions_used.extend(job_meta.actions_used)

        return WorkflowMeta(
            name=name,
            path=str(path.resolve().relative_to(self.repo_path)),
            triggers=triggers,
            permissions=permissions,
            concurrency=concurrency,
            env=env,
            defaults=defaults,
            jobs=jobs,
            is_reusable=is_reusable,
            reusable_contract=reusable_contract,
            secrets_used=secrets_used,
            actions_used=actions_used,
        )

    def _extract_triggers(self, on_data: Any) -> list[str]:
        """Extract trigger events from 'on' field."""
        if isinstance(on_data, str):
            return [on_data]
        elif isinstance(on_data, list):
            return on_data
        elif isinstance(on_data, dict):
            return list(on_data.keys())
        return []

    # Bare-string permission forms expand across every scope. Expanding (rather
    # than recording a flag) keeps analyzer/renderer/policy correct unchanged.
    _GLOBAL_PERMISSIONS = {
        "write-all": PermissionLevel.WRITE,
        "read-all": PermissionLevel.READ,
        "none": PermissionLevel.NONE,
    }

    def _parse_permissions(self, perms: Any) -> Permissions | None:
        """Parse permissions."""
        if perms is None:
            return None
        if isinstance(perms, str):
            level = self._GLOBAL_PERMISSIONS.get(perms)
            if level is None:
                logger.warning(f"Unrecognized permissions value: {perms!r}")
                return None
            return Permissions(**dict.fromkeys(Permissions.model_fields, level))
        if isinstance(perms, dict):
            return Permissions(**self._normalize_permission_scopes(perms))
        return None

    def _normalize_permission_scopes(self, perms: dict[Any, Any]) -> dict[str, PermissionLevel]:
        """Map GitHub Actions permission keys onto Permissions field names.

        Actions spells these scopes with hyphens (`id-token`, `pull-requests`,
        `security-events`, `repository-projects`) while the model uses
        snake_case. Passing the hyphenated key straight through leaves it
        unmatched, and pydantic drops unknown fields silently -- so
        `id-token: write` would read as "not granted".
        """
        scopes: dict[str, PermissionLevel] = {}

        for key, value in perms.items():
            if not value:
                continue
            field = str(key).replace("-", "_")
            if field not in Permissions.model_fields:
                logger.warning(f"Unrecognized permission scope: {key!r}")
                continue
            scopes[field] = PermissionLevel(value)

        return scopes

    def _parse_job(self, name: str, data: dict[str, Any] | None, path: Path) -> JobMeta:
        """Parse a job."""
        if data is None:
            data = {}

        # Check if this is a reusable workflow call
        uses = data.get("uses")
        is_reusable_call = uses is not None

        # runs-on is optional for reusable workflow calls. Never invent a value:
        # a non-call job without runs-on is an invalid workflow, and recording a
        # fabricated "ubuntu-latest" would corrupt the runner inventory.
        runs_on = data.get("runs-on")
        if runs_on is None:
            if not is_reusable_call:
                logger.warning(f"Job '{name}' in {path} declares no runs-on")
            runs_on = ""

        needs = data.get("needs", [])
        if isinstance(needs, str):
            needs = [needs]

        permissions = self._parse_permissions(data.get("permissions"))
        environment = data.get("environment")
        concurrency = data.get("concurrency")
        timeout_minutes = data.get("timeout-minutes")
        continue_on_error = data.get("continue-on-error", False)
        container = self._parse_container(data.get("container"))
        services = self._parse_services(data.get("services", {}))
        strategy = self._parse_strategy(data.get("strategy"))

        # Reusable workflow fields
        with_inputs = data.get("with", {})
        outputs = data.get("outputs", {})

        # Parse secrets for reusable workflows
        secrets_passed, inherit_secrets = self._parse_job_secrets(data.get("secrets"))

        # Extract actions from steps or reusable workflow
        actions_used = self._extract_job_actions(data, uses, is_reusable_call, path)

        # Extract secrets from entire job content
        secrets_used: set[str] = self._extract_secrets(data)

        job_data = {
            "name": name,
            "runs_on": runs_on,
            "needs": needs,
            "permissions": permissions,
            "environment": environment,
            "concurrency": concurrency,
            "timeout_minutes": timeout_minutes,
            "continue_on_error": continue_on_error,
            "container": container,
            "services": services,
            "strategy": strategy,
            "uses": uses,
            "with_inputs": with_inputs,
            "secrets_passed": secrets_passed,
            "inherit_secrets": inherit_secrets,
            "outputs": outputs,
            "actions_used": actions_used,
            "secrets_used": secrets_used,
            "env_vars": data.get("env", {}),
        }

        # Use alias for 'if' field
        if data.get("if") is not None:
            job_data["if"] = data.get("if")

        return JobMeta(**job_data)

    def _parse_job_secrets(self, secrets_data: Any) -> tuple[dict[str, str] | None, bool]:
        """Split a job's `secrets:` value into (explicit mapping, inherit flag)."""
        if secrets_data == "inherit":
            return None, True
        if isinstance(secrets_data, dict):
            return secrets_data, False
        return None, False

    def _extract_job_actions(
        self, data: dict[str, Any], uses: Any, is_reusable_call: bool, path: Path
    ) -> list[ActionRef]:
        """Collect every action reference a job makes."""
        if is_reusable_call and isinstance(uses, str):
            return [self._parse_reusable_workflow_ref(uses, path)]

        actions_used: list[ActionRef] = []
        for step in data.get("steps") or []:
            if step is None:
                continue
            if "uses" in step:
                actions_used.append(self._parse_action_ref(step["uses"], path))
        return actions_used

    def _parse_action_ref(self, uses: str, source_file: Path) -> ActionRef:
        """Parse a 'uses' string into ActionRef."""
        uses = uses.strip()

        # Local action: ./path or ./.github/actions/name
        if uses.startswith("./"):
            return ActionRef(
                type=ActionType.LOCAL,
                path=uses,
                source_file=str(source_file),
            )

        # Docker action: docker://
        if uses.startswith("docker://"):
            return ActionRef(
                type=ActionType.DOCKER,
                path=uses,
                source_file=str(source_file),
            )

        # GitHub action: owner/repo@ref or owner/repo/path@ref
        match = re.match(r"^([^/]+)/([^/@]+)(?:/([^@]+))?@(.+)$", uses)
        if match:
            owner, repo, path, ref = match.groups()
            return ActionRef(
                type=ActionType.GITHUB,
                owner=owner,
                repo=repo,
                path=path or "action.yml",
                ref=ref,
                source_file=str(source_file),
            )

        raise ValueError(f"Invalid action reference: {uses}")

    def _parse_reusable_workflow_ref(self, uses: str, source_file: Path) -> ActionRef:
        """Parse a reusable workflow 'uses' string into ActionRef.

        Format: owner/repo/.github/workflows/workflow.yml@ref
        or: ./.github/workflows/workflow.yml (local)
        """
        uses = uses.strip()

        # Local reusable workflow
        if uses.startswith("./"):
            return ActionRef(
                type=ActionType.REUSABLE_WORKFLOW,
                path=uses,
                source_file=str(source_file),
            )

        # GitHub reusable workflow: owner/repo/path/to/workflow.yml@ref
        match = re.match(r"^([^/]+)/([^/@]+)/(.+\.ya?ml)@(.+)$", uses)
        if match:
            owner, repo, path, ref = match.groups()
            return ActionRef(
                type=ActionType.REUSABLE_WORKFLOW,
                owner=owner,
                repo=repo,
                path=path,
                ref=ref,
                source_file=str(source_file),
            )

        raise ValueError(f"Invalid reusable workflow reference: {uses}")

    @staticmethod
    def _container_fields(data: Any) -> dict[str, Any]:
        """Map a `container:` or `services.<name>:` value onto Container fields.

        A bare string is shorthand for the image. Shared by job containers and
        service containers so the two cannot drift apart.
        """
        if isinstance(data, str):
            return {"image": data}
        return {
            "image": data.get("image", ""),
            "credentials": data.get("credentials"),
            "env": data.get("env", {}),
            "ports": data.get("ports", []),
            "volumes": data.get("volumes", []),
            "options": data.get("options"),
        }

    def _parse_container(self, data: Any) -> Container | None:
        """Parse container configuration."""
        if data is None:
            return None
        return Container(**self._container_fields(data))

    def _parse_services(self, data: dict[str, Any] | None) -> dict[str, Service]:
        """Parse services."""
        if data is None:
            return {}
        return {name: Service(name=name, **self._container_fields(svc_data)) for name, svc_data in data.items()}

    def _parse_strategy(self, data: Any) -> Strategy | None:
        """Parse strategy."""
        if data is None:
            return None
        return Strategy(
            matrix=data.get("matrix", {}),
            fail_fast=data.get("fail-fast", True),
            max_parallel=data.get("max-parallel"),
        )

    @classmethod
    def _iter_strings(cls, value: Any) -> Iterator[str]:
        """Yield every string value in parsed YAML (mapping keys are not expressions).

        Every path is walked, aliases included: :meth:`_load` refuses a document
        that expands past GitHub's node limit, so the walk is bounded.
        """
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict | list):
            for item in value.values() if isinstance(value, dict) else value:
                yield from cls._iter_strings(item)

    def _extract_secrets(self, content: Any) -> set[str]:
        """Collect secret names referenced in any `${{ … }}` expression in content.

        ``content`` is parsed YAML (or a string). Every expression body is
        searched, so `secrets.A || github.token` and `secrets['A']` count;
        `toJSON(secrets)` adds :data:`ALL_SECRETS` because it exposes them all.
        Text inside a string literal (`'secrets.A'`) reads no secret and counts
        for nothing; see :data:`_SECRET_TOKEN_RE`.
        """
        found: set[str] = set()
        for text in self._iter_strings(content):
            for expression in _expressions(text):
                for token in _SECRET_TOKEN_RE.finditer(expression):
                    if token["all"]:
                        found.add(ALL_SECRETS)
                    elif name := token["indexed"] or token["dotted"]:
                        found.add(name)
        return found

    def parse_action(self, path: Path) -> ActionManifest:
        """Parse an action.yml file."""
        content = self._read(path)

        return self.parse_action_content(content, origin=str(path), default_name=path.parent.name)

    def parse_action_content(self, content: str, origin: str, default_name: str = "") -> ActionManifest:
        """Parse action manifest YAML from a string.

        Lets remotely-fetched manifests be parsed without a temp file.
        ``origin`` is used only for error messages.
        """
        data = self._load(content)

        if not data:
            raise ValueError(f"Empty action file: {origin}")

        name = data.get("name", default_name)
        description = data.get("description")
        author = data.get("author")

        # Parse inputs
        inputs = {}
        for input_name, input_data in data.get("inputs", {}).items():
            if isinstance(input_data, dict):
                inputs[input_name] = ActionInput(
                    name=input_name,
                    description=input_data.get("description"),
                    required=input_data.get("required", False),
                    default=input_data.get("default"),
                )

        # Parse outputs
        outputs = {}
        for output_name, output_data in data.get("outputs", {}).items():
            if isinstance(output_data, dict):
                outputs[output_name] = ActionOutput(
                    name=output_name,
                    description=output_data.get("description"),
                )

        # Parse runs. `or {}` / `or ""` rather than dict.get defaults: a key that
        # is present but null yields None, which .get would happily return.
        runs = data.get("runs") or {}
        using = runs.get("using") or ""
        is_composite = using == "composite"
        is_docker = using in ("docker", "Dockerfile")
        is_javascript = using.startswith("node")

        # A composite action runs other actions; record them so policy can check
        # what a workflow reaches through `uses: ./local-composite`.
        actions_used: list[ActionRef] = []
        if is_composite:
            for step in runs.get("steps") or []:
                if isinstance(step, dict) and "uses" in step:
                    actions_used.append(self._parse_action_ref(step["uses"], Path(origin)))

        return ActionManifest(
            name=name,
            description=description,
            author=author,
            inputs=inputs,
            outputs=outputs,
            runs=runs,
            branding=data.get("branding"),
            is_composite=is_composite,
            is_docker=is_docker,
            is_javascript=is_javascript,
            actions_used=actions_used,
        )
