"""Point notebook lakehouses and pipeline notebooks at one workspace's items.

Git is updated with the dev workspace ids. The feature-branch script then calls
this against copies of the feature workspace item definitions so those
workspaces use their own items without committing those ids.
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
    parser.add_argument("kind", choices=("notebooks", "pipelines"))
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--items", required=True, help="JSON object of display name to item id")
    parser.add_argument("--root", required=True)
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


def rebind_pipeline(path: Path, workspace_id: str, notebooks: dict[str, str]) -> bool:
    document = json.loads(path.read_text(encoding="utf-8"))
    missing: list[str] = []
    changed = False
    for activity in document.get("properties", {}).get("activities", []):
        if activity.get("type") != "TridentNotebook":
            continue
        name = activity.get("name", "")
        notebook_id = notebooks.get(name)
        if not notebook_id:
            missing.append(f"{path}: {name}")
            continue
        properties = activity.setdefault("typeProperties", {})
        if properties.get("notebookId") == notebook_id and properties.get("workspaceId") == workspace_id:
            continue
        properties["notebookId"] = notebook_id
        properties["workspaceId"] = workspace_id
        changed = True
    if missing:
        raise SystemExit(
            f"These pipeline activities have no notebook with the same name in workspace {workspace_id}:\n"
            + "\n".join(missing)
        )
    if changed:
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8", newline="\n")
        print(f"Bound {path.as_posix()} to workspace {workspace_id}.")
    return changed


def main() -> int:
    args = parse_args()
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
        files = sorted(root.rglob("pipeline-content.json"))
        if not files:
            raise SystemExit(f"No pipelines under {root}.")
        for path in files:
            changed = rebind_pipeline(path, args.workspace_id, items) or changed
    if not changed:
        print(f"{args.kind} already bind to workspace {args.workspace_id}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
