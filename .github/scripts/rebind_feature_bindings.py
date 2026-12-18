"""Point notebook lakehouses and pipeline notebooks at one workspace's items.

Git is updated with the dev workspace ids. The feature-branch script then calls
this against copies of the feature workspace item definitions so those
workspaces use their own items without committing those ids.

Pipeline activities are not matched by activity name. The notebook GUID in the
pipeline is translated to the same notebook's GUID in the target workspace.
Notebooks are paired by their display name.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

META_BLOCK = re.compile(r"(?ms)^# META \{.*?^# META \}[ \t]*\r?\n")
LAKEHOUSE_CONSTANT = re.compile(r"(?m)^[A-Z0-9_]*LAKEHOUSE\s*=\s*\"([^\"]+)\"")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("kind", choices=("notebooks", "pipelines", "map"))
    parser.add_argument("--workspace-id")
    parser.add_argument("--items", help="Notebooks: display name to item id. Pipelines: notebook id to target notebook id.")
    parser.add_argument("--id-names", default="{}", help="Notebook id to display name, used when a pipeline reference cannot be mapped.")
    parser.add_argument("--root")
    parser.add_argument("--source", help="For map: display name to item id in the workspace the pipeline currently references.")
    parser.add_argument("--target", help="For map: display name to item id in the workspace the pipeline should reference.")
    return parser.parse_args()


def meta_json(block: str) -> dict:
    lines = []
    for line in block.splitlines():
        if line.startswith("# META "):
            lines.append(line[len("# META ") :])
        elif line.startswith("# META"):
            lines.append(line[len("# META") :])
        else:
            raise SystemExit(f"Unexpected notebook metadata line: {line}")
    return json.loads("\n".join(lines))


def render_meta(payload: dict) -> str:
    rendered = json.dumps(payload, indent=2)
    return "\n".join("# META " + line if line else "# META" for line in rendered.splitlines()) + "\n"


def referenced_lakehouses(text: str, default_name: str) -> list[str]:
    names: list[str] = []
    if default_name:
        names.append(default_name)
    for match in LAKEHOUSE_CONSTANT.finditer(text):
        name = match.group(1)
        if name not in names:
            names.append(name)
    return names


def rebind_notebook(path: Path, workspace_id: str, lakehouses: dict[str, str]) -> bool:
    original = path.read_text(encoding="utf-8")
    missing: list[str] = []
    changed = False

    def replace(match: re.Match[str]) -> str:
        nonlocal changed
        block = match.group(0)
        payload = meta_json(block)
        lakehouse = payload.get("dependencies", {}).get("lakehouse")
        if not isinstance(lakehouse, dict) or not lakehouse.get("default_lakehouse_name"):
            return block
        default_name = lakehouse["default_lakehouse_name"]
        names = referenced_lakehouses(original, default_name)
        unknown = [name for name in names if name not in lakehouses]
        if unknown:
            missing.extend(f"{path}: {name}" for name in unknown)
            return block
        known = [{"id": lakehouses[name]} for name in names]
        updated = {
            "default_lakehouse": lakehouses[default_name],
            "default_lakehouse_name": default_name,
            "default_lakehouse_workspace_id": workspace_id,
            "known_lakehouses": known,
        }
        for key, value in lakehouse.items():
            if key not in updated:
                updated[key] = value
        if (
            lakehouse.get("default_lakehouse") == updated["default_lakehouse"]
            and lakehouse.get("default_lakehouse_workspace_id") == workspace_id
            and lakehouse.get("known_lakehouses") == known
        ):
            return block
        payload.setdefault("dependencies", {})["lakehouse"] = updated
        changed = True
        return render_meta(payload)

    rewritten = META_BLOCK.sub(replace, original)
    if missing:
        raise SystemExit(
            f"These notebooks reference lakehouses that are not in workspace {workspace_id}:\n"
            + "\n".join(missing)
        )
    if rewritten != original:
        path.write_text(rewritten, encoding="utf-8", newline="\n")
        print(f"Bound {path.as_posix()} to workspace {workspace_id}.")
        return True
    return changed


def notebook_id_map(source: dict[str, str], target: dict[str, str]) -> dict:
    """Pair notebooks that share a display name and return GUID translations.

    `source` and `target` are display name to item id. A pipeline activity keeps
    its own name; its notebookId is translated from the source workspace's item
    id to the target workspace's item id. Target ids map to themselves so a
    binding that is already correct is left unchanged.
    """
    mapping = {item_id: item_id for item_id in target.values()}
    names = {item_id: name for name, item_id in target.items()}
    for name, source_id in source.items():
        names[source_id] = name
        target_id = target.get(name)
        if target_id:
            mapping[source_id] = target_id
    return {"ids": mapping, "names": names}


def rebind_pipeline(path: Path, workspace_id: str, notebook_ids: dict[str, str], id_names: dict[str, str]) -> bool:
    document = json.loads(path.read_text(encoding="utf-8"))
    missing: list[str] = []
    changed = False
    for activity in document.get("properties", {}).get("activities", []):
        if activity.get("type") != "TridentNotebook":
            continue
        name = activity.get("name", "")
        properties = activity.setdefault("typeProperties", {})
        current_id = properties.get("notebookId") or ""
        notebook_id = notebook_ids.get(current_id)
        if not notebook_id:
            label = id_names.get(current_id) or current_id or "(missing notebookId)"
            missing.append(
                f"{path}: activity {name} references notebook {label} ({current_id}), "
                f"which has no GUID mapping to workspace {workspace_id}"
            )
            continue
        if properties.get("notebookId") == notebook_id and properties.get("workspaceId") == workspace_id:
            continue
        properties["notebookId"] = notebook_id
        properties["workspaceId"] = workspace_id
        changed = True
    if missing:
        raise SystemExit(
            f"These pipeline activities reference notebooks that are not mapped to workspace {workspace_id}:\n"
            + "\n".join(missing)
        )
    if changed:
        path.write_text(json.dumps(document, indent=2), encoding="utf-8", newline="\n")
        print(f"Bound {path.as_posix()} to workspace {workspace_id}.")
    return changed


def main() -> int:
    args = parse_args()
    if args.kind == "map":
        if not args.source or not args.target:
            raise SystemExit("map requires --source and --target.")
        source = json.loads(args.source)
        target = json.loads(args.target)
        if not isinstance(source, dict) or not isinstance(target, dict):
            raise SystemExit("map --source and --target must be JSON objects of display name to item id.")
        if not target:
            raise SystemExit("map --target did not include any notebooks.")
        json.dump(notebook_id_map(source, target), sys.stdout)
        return 0
    if not args.workspace_id or not args.items or not args.root:
        raise SystemExit(f"{args.kind} requires --workspace-id, --items, and --root.")
    items = json.loads(args.items)
    if not isinstance(items, dict) or not items:
        raise SystemExit(f"No items were passed for {args.kind}.")
    root = Path(args.root)
    changed = False
    if args.kind == "notebooks":
        files = sorted(root.rglob("notebook-content.py"))
        if not files:
            raise SystemExit(f"No notebooks under {root}.")
        for path in files:
            changed = rebind_notebook(path, args.workspace_id, items) or changed
    else:
        id_names = json.loads(args.id_names)
        if not isinstance(id_names, dict):
            raise SystemExit("--id-names must be a JSON object of notebook id to display name.")
        files = sorted(root.rglob("pipeline-content.json"))
        if not files:
            raise SystemExit(f"No pipelines under {root}.")
        for path in files:
            changed = rebind_pipeline(path, args.workspace_id, items, id_names) or changed
    if not changed:
        print(f"{args.kind} already bind to workspace {args.workspace_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
