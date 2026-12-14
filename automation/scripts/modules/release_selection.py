"""
Release selection: decide which Fabric items a release publishes, and check
that the selection is safe before anything is touched.

This module makes no Fabric calls. It reads the repository (``solution/``),
the bundle definitions (``automation/resources/release/bundles.yml``) and,
when available, the environment inventory written by
``utils_build_parameter_file.py`` (``environment_items.json``).

It is shared by ``fabric_release_plan.py`` (shows the plan) and
``fabric_release.py`` (publishes), so both resolve the same item list.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

# Deployment order. A layer may only depend on new items from layers before it.
LAYER_ORDER = ["data-stores", "ingestion", "orchestration", "reporting"]

# Redeploying these through fabric-cicd breaks SPN/pipeline refresh on Gen2
# dataflows (SPNBasedRefreshNotAllowed). They need an explicit opt-in.
GUARDED_ITEM_TYPES = {"Dataflow", "CopyJob"}

SOURCE_ENVIRONMENT = "dev"

_GUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
_MAX_SCAN_BYTES = 5 * 1024 * 1024


# ---------------------------------------------------------------------------
# Repository inventory
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RepoItem:
    layer: str        # solution sub-folder, lower-case (e.g. "ingestion")
    name: str         # displayName from .platform (kept exactly, including spaces)
    type: str         # Fabric item type (e.g. "Notebook")
    path: str         # item folder on disk
    logical_id: str

    @property
    def unique_name(self) -> str:
        """The "name.type" form fabric-cicd expects in items_to_include."""
        return f"{self.name}.{self.type}"

    @property
    def key(self) -> tuple[str, str]:
        return (self.layer, self.unique_name)


def layer_rank(layer: str) -> int:
    layer = layer.lower()
    return LAYER_ORDER.index(layer) if layer in LAYER_ORDER else len(LAYER_ORDER)


def scan_repository(solution_root: str) -> list[RepoItem]:
    """Find every Fabric item (a folder holding a .platform file) under solution/."""
    items: list[RepoItem] = []
    solution_root = os.path.abspath(solution_root)
    for current, dirs, files in os.walk(solution_root):
        if ".platform" not in files:
            continue
        dirs[:] = []  # an item folder never contains other items
        try:
            with open(os.path.join(current, ".platform"), "r", encoding="utf-8") as handle:
                platform = json.load(handle)
        except (OSError, json.JSONDecodeError):
            continue
        metadata = platform.get("metadata") or {}
        name, item_type = metadata.get("displayName"), metadata.get("type")
        if not name or not item_type:
            continue
        relative = os.path.relpath(current, solution_root)
        items.append(
            RepoItem(
                layer=relative.split(os.sep)[0].lower(),
                name=name,
                type=item_type,
                path=current,
                logical_id=((platform.get("config") or {}).get("logicalId") or "").lower(),
            )
        )
    return sorted(items, key=lambda i: (layer_rank(i.layer), i.type, i.name.lower()))


# ---------------------------------------------------------------------------
# Selection (bundles + explicit items)
# ---------------------------------------------------------------------------

def _normalize(unique_name: str) -> str:
    """Case-insensitive, and tolerant of spaces around the name ("P&L .Report")."""
    name, dot, item_type = unique_name.strip().rpartition(".")
    if not dot:
        return unique_name.strip().casefold()
    return f"{name.strip()}.{item_type.strip()}".casefold()


def split_tokens(value: Optional[str]) -> list[str]:
    """Split a comma/newline separated workflow input into tokens."""
    if not value:
        return []
    return [token.strip() for token in re.split(r"[,\n]", value) if token.strip()]


def match_token(token: str, inventory: Iterable[RepoItem]) -> list[RepoItem]:
    """
    Match one selector against the inventory.

    A selector is "Name.Type", optionally prefixed with "layer/" and optionally
    using * and ? wildcards, e.g. "nb_poc_gold_ice_*.Notebook" or
    "orchestration/*.DataPipeline".
    """
    layer: Optional[str] = None
    pattern = token.strip()
    if "/" in pattern:
        layer, pattern = pattern.split("/", 1)
        layer = layer.strip().lower()
    wanted = _normalize(pattern)
    candidates = [i for i in inventory if layer is None or i.layer == layer]

    exact = [i for i in candidates if _normalize(i.unique_name) == wanted]
    if exact:
        return exact
    if any(ch in wanted for ch in "*?"):
        return [i for i in candidates if fnmatch.fnmatchcase(_normalize(i.unique_name), wanted)]
    return []


def load_bundles(bundles_file: str) -> dict[str, dict[str, Any]]:
    """Load bundle definitions. Returns {} when the file does not exist."""
    if not bundles_file or not os.path.isfile(bundles_file):
        return {}
    from ruamel.yaml import YAML  # imported lazily so the rest works without it

    with open(bundles_file, "r", encoding="utf-8") as handle:
        data = YAML(typ="safe").load(handle) or {}
    bundles = data.get("bundles") or {}
    return {str(name).lower(): (definition or {}) for name, definition in bundles.items()}


@dataclass
class Selection:
    items: list[RepoItem] = field(default_factory=list)
    reasons: dict[tuple[str, str], list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)

    @property
    def keys(self) -> set[tuple[str, str]]:
        return {item.key for item in self.items}

    def layers(self) -> list[str]:
        return sorted({item.layer for item in self.items}, key=layer_rank)

    def for_layer(self, layer: str) -> list[RepoItem]:
        return [item for item in self.items if item.layer == layer.lower()]


def resolve_selection(
    inventory: list[RepoItem],
    bundles: dict[str, dict[str, Any]],
    bundle_names: Iterable[str],
    item_tokens: Iterable[str],
) -> Selection:
    """Turn bundle names and item selectors into a concrete, ordered item list."""
    selection = Selection()
    chosen: dict[tuple[str, str], RepoItem] = {}

    def add(token: str, reason: str) -> None:
        matches = match_token(token, inventory)
        if not matches:
            selection.errors.append(f"{reason}: '{token}' does not match any item in the repository.")
            return
        is_pattern = any(ch in token for ch in "*?")
        if not is_pattern and len(matches) > 1:
            where = ", ".join(sorted(m.layer for m in matches))
            selection.errors.append(
                f"{reason}: '{token}' exists in more than one layer ({where}). Prefix it with the layer, e.g. '{matches[0].layer}/{token}'."
            )
            return
        for match in matches:
            chosen[match.key] = match
            selection.reasons.setdefault(match.key, [])
            if reason not in selection.reasons[match.key]:
                selection.reasons[match.key].append(reason)

    for bundle_name in bundle_names:
        definition = bundles.get(bundle_name.lower())
        if definition is None:
            known = ", ".join(sorted(bundles)) or "(none defined)"
            selection.errors.append(f"Unknown bundle '{bundle_name}'. Known bundles: {known}.")
            continue
        for token in definition.get("items") or []:
            add(str(token), f"bundle {bundle_name.lower()}")

    for token in item_tokens:
        add(token, "item")

    selection.items = sorted(chosen.values(), key=lambda i: (layer_rank(i.layer), i.type, i.name.lower()))
    return selection


def resolve_mode(release_mode: str, bundle_names: list[str], item_tokens: list[str]) -> str:
    """'auto' means selective when bundles or items were given, otherwise a full release."""
    mode = (release_mode or "auto").strip().lower()
    if mode not in {"auto", "selective", "full"}:
        raise ValueError(f"Unknown release mode '{release_mode}'. Use auto, selective or full.")
    if mode == "auto":
        return "selective" if (bundle_names or item_tokens) else "full"
    return mode


def select_all(inventory: list[RepoItem], layers: Iterable[str], item_types: Iterable[str]) -> Selection:
    """Full release: every repository item in the given layers and item types."""
    wanted_layers = {layer.strip().lower() for layer in layers if layer.strip()}
    wanted_types = {item_type.strip() for item_type in item_types if item_type.strip()}
    return Selection(items=[i for i in inventory if i.layer in wanted_layers and i.type in wanted_types])


def build_selection(
    inventory: list[RepoItem],
    bundles: dict[str, dict[str, Any]],
    release_mode: str,
    bundle_names: list[str],
    item_tokens: list[str],
    layers: Iterable[str],
    item_types: Iterable[str],
) -> tuple[str, Selection]:
    """Resolve the mode and the item list. Used by both the plan and the release script."""
    mode = resolve_mode(release_mode, bundle_names, item_tokens)
    if mode == "full":
        selection = select_all(inventory, layers, item_types)
        if bundle_names or item_tokens:
            selection.errors.append(
                "Release mode is 'full' but bundles/items were also given. Use 'selective' to release only those, "
                "or clear bundles and items to release everything."
            )
        return mode, selection
    selection = resolve_selection(inventory, bundles, bundle_names, item_tokens)
    if not selection.items and not selection.errors:
        selection.errors.append("Selective release with nothing selected. Give at least one bundle or item.")
    return mode, selection


def bundle_membership(inventory: list[RepoItem], bundles: dict[str, dict[str, Any]]) -> dict[tuple[str, str], list[str]]:
    """Which bundles each item belongs to (used to show what a shared item also affects)."""
    membership: dict[tuple[str, str], list[str]] = {}
    for bundle_name, definition in bundles.items():
        for token in definition.get("items") or []:
            for match in match_token(str(token), inventory):
                membership.setdefault(match.key, [])
                if bundle_name not in membership[match.key]:
                    membership[match.key].append(bundle_name)
    return membership


# ---------------------------------------------------------------------------
# Environment inventory (written by utils_build_parameter_file.py)
# ---------------------------------------------------------------------------

class EnvironmentInventory:
    """Items that exist in each environment's workspaces at build time."""

    def __init__(self, data: dict[str, Any]):
        self._environments = {env.get("name"): env for env in (data or {}).get("environments", [])}

    @classmethod
    def load(cls, path: Optional[str]) -> Optional["EnvironmentInventory"]:
        if not path or not os.path.isfile(path):
            return None
        with open(path, "r", encoding="utf-8") as handle:
            return cls(json.load(handle))

    def has_environment(self, environment: str) -> bool:
        return environment in self._environments

    def _items(self, environment: str, layer: str) -> list[dict[str, Any]]:
        env = self._environments.get(environment) or {}
        for env_layer in env.get("layers", []):
            if str(env_layer.get("name", "")).lower() == layer.lower():
                return env_layer.get("items", [])
        return []

    def item_id(self, environment: str, layer: str, unique_name: str) -> Optional[str]:
        aliases = (self._environments.get(environment) or {}).get("item_name_aliases") or {}
        lookup = aliases.get(unique_name, unique_name)
        for item in self._items(environment, layer):
            if item.get("unique_name") == lookup:
                return item.get("id")
        return None

    def has_item(self, environment: str, layer: str, unique_name: str) -> bool:
        return self.item_id(environment, layer, unique_name) is not None

    def lakehouse_targets(self, environment: str) -> dict[str, dict[str, str]]:
        """Lakehouse display name -> {guid, workspace_id} in the target environment."""
        targets: dict[str, dict[str, str]] = {}
        env = self._environments.get(environment) or {}
        for layer in env.get("layers", []):
            workspace_id = layer.get("workspace_id")
            for item in layer.get("items", []):
                if item.get("type") != "Lakehouse" or not item.get("id") or not item.get("unique_name"):
                    continue
                suffix = ".Lakehouse"
                name = item["unique_name"][: -len(suffix)] if item["unique_name"].endswith(suffix) else item["unique_name"]
                targets[name] = {"guid": item["id"], "workspace_id": workspace_id}
        return targets

    def notebook_and_pipeline_targets(self, environment: str) -> dict[str, dict[str, str]]:
        """display name -> {guid, workspace_id, id_field} for notebooks and pipelines already in the target."""
        targets: dict[str, dict[str, str]] = {}
        env = self._environments.get(environment) or {}
        id_field = {"Notebook": "notebookId", "DataPipeline": "pipelineId"}
        for layer in env.get("layers", []):
            workspace_id = layer.get("workspace_id")
            for item in layer.get("items", []):
                item_type = item.get("type")
                if item_type not in id_field or not item.get("id") or not item.get("unique_name"):
                    continue
                suffix = f".{item_type}"
                name = item["unique_name"][: -len(suffix)] if item["unique_name"].endswith(suffix) else item["unique_name"]
                targets[name] = {
                    "guid": item["id"],
                    "workspace_id": workspace_id,
                    "id_field": id_field[item_type],
                }
        return targets

    def source_index(self) -> dict[str, tuple[str, str]]:
        """dev item GUID -> (layer, unique_name). Cross-workspace references use dev GUIDs."""
        index: dict[str, tuple[str, str]] = {}
        for env_layer in (self._environments.get(SOURCE_ENVIRONMENT) or {}).get("layers", []):
            layer = str(env_layer.get("name", "")).lower()
            for item in env_layer.get("items", []):
                if item.get("id"):
                    index[str(item["id"]).lower()] = (layer, item.get("unique_name"))
        return index


# ---------------------------------------------------------------------------
# Dependency preflight
# ---------------------------------------------------------------------------

def item_guids(item: RepoItem) -> set[str]:
    """Every GUID that appears in an item's definition files."""
    found: set[str] = set()
    for current, _dirs, files in os.walk(item.path):
        for file_name in files:
            file_path = os.path.join(current, file_name)
            try:
                if os.path.getsize(file_path) > _MAX_SCAN_BYTES:
                    continue
                with open(file_path, "r", encoding="utf-8") as handle:
                    found.update(match.lower() for match in _GUID_RE.findall(handle.read()))
            except (OSError, UnicodeDecodeError):
                continue  # binary or unreadable file
    found.discard(item.logical_id)
    return found


@dataclass
class PreflightResult:
    errors: list[str] = field(default_factory=list)          # everything that blocks a selective release
    guarded_errors: list[str] = field(default_factory=list)  # the Dataflow/CopyJob subset of errors
    warnings: list[str] = field(default_factory=list)
    new_in_target: set[tuple[str, str]] = field(default_factory=set)
    checked_target: bool = False


def run_preflight(
    selection: Selection,
    inventory: list[RepoItem],
    environment: str,
    env_inventory: Optional[EnvironmentInventory],
    allow_guarded: bool = False,
) -> PreflightResult:
    """
    Check the selection before publishing.

    Errors (block the release):
      - a guarded item type (Dataflow/CopyJob) selected without the opt-in
      - a selected item references an item that is neither in the target
        environment nor part of this release
      - a selected item references a new item that is deployed in a later layer
    """
    result = PreflightResult()

    for item in selection.items:
        if item.type in GUARDED_ITEM_TYPES and not allow_guarded:
            result.guarded_errors.append(
                f"{item.unique_name} is a {item.type}. Redeploying it breaks SPN/pipeline refresh "
                "(SPNBasedRefreshNotAllowed). Remove it, or opt in with allow_dataflows and re-validate refresh afterwards."
            )
    result.errors.extend(result.guarded_errors)

    can_check_target = bool(env_inventory and env_inventory.has_environment(environment))
    result.checked_target = can_check_target
    if not can_check_target:
        result.warnings.append(
            f"No environment inventory for '{environment}': cannot check that the items this release references "
            "exist there. Dependency checks were skipped."
        )

    by_logical_id = {i.logical_id: i for i in inventory if i.logical_id}
    by_key = {i.key: i for i in inventory}
    source_index = env_inventory.source_index() if env_inventory else {}
    selected = selection.keys

    def in_target(layer: str, unique_name: str) -> bool:
        return bool(can_check_target and env_inventory.has_item(environment, layer, unique_name))

    if can_check_target:
        result.new_in_target = {item.key for item in selection.items if not in_target(item.layer, item.unique_name)}

    for item in selection.items:
        references: dict[tuple[str, str], str] = {}
        for guid in item_guids(item):
            if guid in by_logical_id:
                references[by_logical_id[guid].key] = "logical id"
            elif guid in source_index:
                references.setdefault(source_index[guid], "dev item id")

        for (ref_layer, ref_name), how in sorted(references.items()):
            if (ref_layer, ref_name) == item.key or not ref_name:
                continue
            if not can_check_target or in_target(ref_layer, ref_name):
                continue
            ref_key = (ref_layer, ref_name)
            if ref_key not in selected:
                if ref_key in by_key:
                    result.errors.append(
                        f"{item.unique_name} ({item.layer}) references {ref_name} ({ref_layer}), which is not in "
                        f"{environment} and is not part of this release. Add it to the release."
                    )
                else:
                    result.errors.append(
                        f"{item.unique_name} ({item.layer}) references {ref_name} ({ref_layer}), which is not in "
                        f"{environment} and is not in this repository. Create it in {environment} first."
                    )
            elif layer_rank(ref_layer) > layer_rank(item.layer):
                result.errors.append(
                    f"{item.unique_name} ({item.layer}) references the new item {ref_name}, but its layer "
                    f"({ref_layer}) is deployed after {item.layer}. Release {ref_name} first, then {item.unique_name}."
                )
            elif ref_layer == item.layer and how == "dev item id":
                result.warnings.append(
                    f"{item.unique_name} references the new item {ref_name} in the same layer by its dev id. "
                    "That id can only be remapped after the item exists, so release again once to fix the reference."
                )
    return result


# ---------------------------------------------------------------------------
# Changes since a git ref
# ---------------------------------------------------------------------------

@dataclass
class ChangeSet:
    compare_ref: str
    changed: set[tuple[str, str]] = field(default_factory=set)   # modified or added items
    added: set[tuple[str, str]] = field(default_factory=set)
    renamed: list[tuple[str, RepoItem]] = field(default_factory=list)  # (old unique name, item now)
    removed: list[str] = field(default_factory=list)                   # "name.type (layer)" no longer in repo
    error: Optional[str] = None


def _git(repo_root: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", repo_root, *args], capture_output=True, text=True, check=True
    ).stdout


def detect_changes(repo_root: str, solution_root: str, inventory: list[RepoItem], compare_ref: str) -> ChangeSet:
    """What differs between ``compare_ref`` and the checked-out commit, per item."""
    changes = ChangeSet(compare_ref=compare_ref)
    repo_root = os.path.abspath(repo_root)
    solution_rel = os.path.relpath(os.path.abspath(solution_root), repo_root).replace(os.sep, "/")
    try:
        raw = _git(repo_root, "diff", "--name-status", "-M", "-z", compare_ref, "HEAD", "--", solution_rel)
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        changes.error = f"Could not compare with '{compare_ref}': {detail.strip()[:300]}"
        return changes

    # With -z, git emits: status NUL path NUL, or for renames/copies: status NUL old NUL new NUL.
    fields = raw.split("\0")
    new_paths: list[str] = []            # paths that exist now and differ from compare_ref
    old_platform_paths: list[str] = []   # .platform files as they were at compare_ref
    added_platform_dirs: set[str] = set()
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index][0]
        if status in ("R", "C"):
            old_path, new_path = fields[index + 1], fields[index + 2]
            index += 3
            new_paths.append(new_path)
            if status == "R" and old_path.endswith("/.platform"):
                old_platform_paths.append(old_path)
            continue
        path = fields[index + 1]
        index += 2
        if status == "D":
            if path.endswith("/.platform"):
                old_platform_paths.append(path)
            continue
        new_paths.append(path)
        if path.endswith("/.platform"):
            if status == "A":
                added_platform_dirs.add(path[: -len("/.platform")])
            else:
                old_platform_paths.append(path)

    by_dir = {os.path.relpath(i.path, repo_root).replace(os.sep, "/"): i for i in inventory}
    for path in new_paths:
        parts = path.split("/")
        for depth in range(len(parts) - 1, 0, -1):
            item = by_dir.get("/".join(parts[:depth]))
            if item:
                changes.changed.add(item.key)
                break

    # Compare identities (logicalId + displayName) at compare_ref with now.
    by_logical_id = {i.logical_id: i for i in inventory if i.logical_id}
    old_logical_ids: set[str] = set()
    for old_path in old_platform_paths:
        try:
            platform = json.loads(_git(repo_root, "show", f"{compare_ref}:{old_path}"))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        metadata = platform.get("metadata") or {}
        old_unique = f"{metadata.get('displayName')}.{metadata.get('type')}"
        logical_id = ((platform.get("config") or {}).get("logicalId") or "").lower()
        old_logical_ids.add(logical_id)
        current = by_logical_id.get(logical_id)
        if current is None:
            layer = old_path[len(solution_rel) + 1:].split("/")[0] if old_path.startswith(solution_rel + "/") else "?"
            changes.removed.append(f"{old_unique} ({layer})")
        elif current.unique_name != old_unique:
            changes.renamed.append((old_unique, current))

    for directory in added_platform_dirs:
        item = by_dir.get(directory)
        if item and item.logical_id not in old_logical_ids:
            changes.added.add(item.key)
    return changes


# ---------------------------------------------------------------------------
# Plan rendering
# ---------------------------------------------------------------------------

def render_plan(
    *,
    environment: str,
    mode: str,
    selection: Selection,
    preflight: PreflightResult,
    membership: dict[tuple[str, str], list[str]],
    changes: Optional[ChangeSet],
    inventory: list[RepoItem],
    ref_label: str = "",
) -> str:
    """Markdown summary of what a release will do. Used for the GitHub step summary."""
    lines: list[str] = []
    title = f"Release plan: {environment}"
    lines.append(f"## {title}")
    lines.append("")
    lines.append(f"- Mode: **{mode}**" + (f" from `{ref_label}`" if ref_label else ""))
    lines.append(f"- Items to publish: **{len(selection.items)}** of {len(inventory)} in the repository")
    if changes and not changes.error:
        lines.append(f"- Compared with: `{changes.compare_ref}`")
    lines.append("")

    problems = selection.errors + preflight.errors
    if problems:
        lines.append("### Blocking problems")
        lines.append("")
        lines.extend(f"- {problem}" for problem in problems)
        lines.append("")
    warnings = list(preflight.warnings)
    if changes and changes.error:
        warnings.append(changes.error)
    if warnings:
        lines.append("### Warnings")
        lines.append("")
        lines.extend(f"- {warning}" for warning in warnings)
        lines.append("")

    if changes and not changes.error and (changes.renamed or changes.removed):
        lines.append("### Renamed or removed since the compared ref")
        lines.append("")
        for old_unique, item in changes.renamed:
            lines.append(
                f"- `{old_unique}` is now `{item.unique_name}`. Items are matched by name, so publishing it creates a "
                f"new item in {environment} and leaves `{old_unique}` in place."
            )
        for removed in changes.removed:
            lines.append(f"- `{removed}` was removed from the repository. It is not deleted from {environment}.")
        lines.append("")

    def change_label(item: RepoItem) -> str:
        if not changes or changes.error:
            return ""
        if item.key in changes.added:
            return "new"
        return "changed" if item.key in changes.changed else "unchanged"

    if selection.items:
        lines.append("### Will be published")
        lines.append("")
        header = "| Layer | Item | Selected by | Also in bundles |"
        divider = "|---|---|---|---|"
        show_changes = bool(changes and not changes.error)
        if show_changes:
            header += " Since ref |"
            divider += "---|"
        if preflight.checked_target:
            header += f" In {environment} today |"
            divider += "---|"
        lines.extend([header, divider])
        for item in selection.items:
            reasons = selection.reasons.get(item.key, [])
            reason_bundles = {r.split(" ", 1)[1] for r in reasons if r.startswith("bundle ")}
            others = [b for b in membership.get(item.key, []) if b not in reason_bundles]
            row = f"| {item.layer} | `{item.unique_name}` | {', '.join(reasons) or mode} | {', '.join(others)} |"
            if show_changes:
                row += f" {change_label(item)} |"
            if preflight.checked_target:
                row += f" {'no (new)' if item.key in preflight.new_in_target else 'yes'} |"
            lines.append(row)
        lines.append("")

    if changes and not changes.error:
        left_behind = sorted(
            (i for i in inventory if i.key in changes.changed and i.key not in selection.keys),
            key=lambda i: (layer_rank(i.layer), i.name.lower()),
        )
        lines.append(f"### Changed since `{changes.compare_ref}` but not in this release")
        lines.append("")
        if left_behind:
            lines.append(f"These stay as they are in {environment}:")
            lines.append("")
            for item in left_behind:
                tag = " (new)" if item.key in changes.added else ""
                bundles = membership.get(item.key, [])
                hint = f" — bundles: {', '.join(bundles)}" if bundles else ""
                lines.append(f"- `{item.unique_name}` ({item.layer}){tag}{hint}")
        else:
            lines.append("Nothing. Every changed item is part of this release.")
        lines.append("")

    models = [i for i in selection.items if i.type == "SemanticModel"]
    if models:
        lines.append("### After publishing")
        lines.append("")
        lines.append(
            "The connection binding of each published semantic model is re-applied. Unless post-deploy checks are "
            "off, each model is then refreshed and queried, and the release fails if a model that worked before "
            "no longer does: " + ", ".join(f"`{m.name}`" for m in models) + "."
        )
        lines.append("")

    lines.append(
        "_Publishing changes code only. Table rebuilds (for example a gold notebook `FULL_REFRESH`) "
        "are not run by the release._"
    )
    return "\n".join(lines) + "\n"
