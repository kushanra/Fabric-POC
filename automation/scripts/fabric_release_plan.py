#---------------------------------------------------------
# Release plan
#
# Shows what a release would publish, without touching Fabric:
#   - the exact item list (from bundles and/or item selectors, or everything)
#   - problems that would block it (unknown names, Dataflow/CopyJob, references
#     to items that are not in the target environment)
#   - what changed since a git ref but is being left out
#
# Uses the same selection code as fabric_release.py. Exits 1 on blocking problems.
#
# Examples (run from the repository root):
#   python automation/scripts/fabric_release_plan.py --environment prd --bundles ice
#   python automation/scripts/fabric_release_plan.py --environment prd --items "nb_poc_gold_dim_date.Notebook" --compare_ref <sha>
#   python automation/scripts/fabric_release_plan.py --list_bundles
#---------------------------------------------------------
default_item_types_in_scope = "Notebook,DataPipeline,Lakehouse,SQLDatabase,SemanticModel,Report,Environment"
default_stages_in_scope = "data-stores,ingestion,orchestration,reporting"

import os, sys, io, argparse
import modules.release_selection as release_selection

if hasattr(sys.stdout, "buffer"):
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)

script_dir = os.path.dirname(os.path.abspath(__file__))
repo_root_default = os.path.abspath(os.path.join(script_dir, "../.."))

parser = argparse.ArgumentParser(description="Show what a Fabric release would publish.")
parser.add_argument("--environment", required=False, default="prd", help="Target environment (used for the dependency check).")
parser.add_argument("--bundles", required=False, default=os.environ.get("RELEASE_BUNDLES", ""), help="Comma separated bundle names from bundles.yml. Defaults to the RELEASE_BUNDLES environment variable.")
parser.add_argument("--items", required=False, default=os.environ.get("RELEASE_ITEMS", ""), help="Comma separated item selectors, e.g. 'sm-poc-sample.SemanticModel,nb_poc_gold_*.Notebook'. Defaults to the RELEASE_ITEMS environment variable.")
parser.add_argument("--release_mode", required=False, default="auto", help="auto (selective when bundles/items are given), selective or full.")
parser.add_argument("--layers", required=False, default=default_stages_in_scope, help="Layers for a full release.")
parser.add_argument("--item_types", required=False, default=default_item_types_in_scope, help="Item types for a full release.")
parser.add_argument("--allow_dataflows", required=False, default="false", help="Allow Dataflow/CopyJob items in the release.")
parser.add_argument("--compare_ref", required=False, default="", help="Git ref to compare with (for example the commit of the previous prd release).")
parser.add_argument("--repo_path", required=False, default=os.path.join(repo_root_default, "solution"), help="Path to the solution folder.")
parser.add_argument("--bundles_file", required=False, default=os.path.join(script_dir, "../resources/release/bundles.yml"))
parser.add_argument("--inventory", required=False, default=os.path.join(script_dir, "../resources/parameters/environment_items.json"), help="Environment inventory written by utils_build_parameter_file.py.")
parser.add_argument("--summary_file", required=False, default=os.environ.get("GITHUB_STEP_SUMMARY", ""), help="File to append the plan to (markdown).")
parser.add_argument("--list_bundles", action="store_true", help="List the bundles and their items, then exit.")
args = parser.parse_args()


def is_true(value) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


inventory = release_selection.scan_repository(args.repo_path)
bundles = release_selection.load_bundles(args.bundles_file)

if args.list_bundles:
    for bundle_name in sorted(bundles):
        resolved = release_selection.resolve_selection(inventory, bundles, [bundle_name], [])
        print(f"{bundle_name} ({len(resolved.items)} items) - {bundles[bundle_name].get('description', '')}")
        for item in resolved.items:
            print(f"    {item.layer:<12} {item.unique_name}")
        for error in resolved.errors:
            print(f"    ERROR: {error}")
    sys.exit(0)

bundle_names = release_selection.split_tokens(args.bundles)
item_tokens = release_selection.split_tokens(args.items)

try:
    mode, selection = release_selection.build_selection(
        inventory, bundles, args.release_mode, bundle_names, item_tokens,
        args.layers.split(","), args.item_types.split(","),
    )
except ValueError as error:
    print(f"ERROR: {error}")
    sys.exit(1)

env_inventory = release_selection.EnvironmentInventory.load(args.inventory)
preflight = release_selection.run_preflight(
    selection, inventory, args.environment, env_inventory, allow_guarded=is_true(args.allow_dataflows)
)

changes = None
if args.compare_ref.strip():
    repo_root = os.path.abspath(os.path.join(args.repo_path, ".."))
    changes = release_selection.detect_changes(repo_root, args.repo_path, inventory, args.compare_ref.strip())

plan = release_selection.render_plan(
    environment=args.environment,
    mode=mode,
    selection=selection,
    preflight=preflight,
    membership=release_selection.bundle_membership(inventory, bundles),
    changes=changes,
    inventory=inventory,
    ref_label=os.environ.get("GITHUB_REF_NAME", ""),
)
print(plan)

if args.summary_file:
    with open(args.summary_file, "a", encoding="utf-8") as handle:
        handle.write(plan + "\n")

problems = selection.errors + preflight.errors
if problems:
    print(f"Release plan has {len(problems)} blocking problem(s). Nothing will be published.")
    sys.exit(1)
