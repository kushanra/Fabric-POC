"""
Sync Fabric dev (or other non-feature) workspaces from Git.
Uses infrastructure.json + infrastructure.{environment}.json to resolve workspace names,
then calls Fabric API to update each workspace from its connected Git remote (e.g. main).
Intended for use with a manually triggered workflow (e.g. main_dev_fabric_update).
"""
import os
import sys
import argparse
import modules.fabric_cli_functions as fabcli
import modules.misc_functions as misc

parser = argparse.ArgumentParser(
    description="Sync Fabric dev workspaces from Git (e.g. main branch). Uses infrastructure + infrastructure.{environment}.json."
)
parser.add_argument(
    "--environment",
    required=False,
    default="dev",
    help="Environment to sync (e.g. dev). Default is dev.",
)
parser.add_argument(
    "--tenant_id",
    required=False,
    default=os.environ.get("FAB_TENANT_ID"),
    help="Fabric API tenant ID. Defaults to FAB_TENANT_ID.",
)
parser.add_argument(
    "--client_id",
    required=False,
    default=os.environ.get("FAB_SPN_CLIENT_ID"),
    help="Fabric API client ID. Defaults to FAB_SPN_CLIENT_ID.",
)
parser.add_argument(
    "--client_secret",
    required=False,
    default=os.environ.get("FAB_SPN_CLIENT_SECRET"),
    help="Fabric API client secret. Defaults to FAB_SPN_CLIENT_SECRET.",
)
args = parser.parse_args()

tenant_id = args.tenant_id
client_id = args.client_id
client_secret = args.client_secret
environment = args.environment

if not tenant_id or not client_id or not client_secret:
    missing = []
    if not tenant_id:
        missing.append("FAB_TENANT_ID")
    if not client_id:
        missing.append("FAB_SPN_CLIENT_ID")
    if not client_secret:
        missing.append("FAB_SPN_CLIENT_SECRET")
    misc.print_error(f"Missing credentials: {', '.join(missing)}")
    sys.exit(1)

script_dir = os.path.dirname(os.path.abspath(__file__))
resources_dir = os.path.join(script_dir, "..", "resources", "environments")
main_json = misc.load_json(os.path.join(resources_dir, "infrastructure.json"))
env_path = os.path.join(resources_dir, f"infrastructure.{environment}.json")
if not os.path.exists(env_path):
    misc.print_error(f"Environment config not found: {env_path}")
    sys.exit(1)
env_json = misc.load_json(env_path)
env_definition = misc.merge_json(main_json, env_json)

solution_name = env_definition.get("name")
if not solution_name:
    misc.print_error("infrastructure.json must define 'name' (solution name template).")
    sys.exit(1)
environment_name = env_definition.get("generic", {}).get("environment_name") or environment
layers = env_definition.get("layers") or {}

if not layers:
    misc.print_warning("No layers defined; nothing to sync.")
    sys.exit(0)

fabcli.run_command("config set encryption_fallback_enabled true")
fabcli.run_command(f"auth login -u {client_id} -p {client_secret} --tenant {tenant_id}")

misc.print_header(f"Syncing {environment_name} Fabric workspaces from Git")
for layer, layer_definition in layers.items():
    workspace_name = solution_name.format(layer=layer, environment=environment_name)
    workspace_name_escaped = workspace_name.replace("/", "\\/")

    exists = fabcli.run_command(f"exists '{workspace_name_escaped}.Workspace'").replace("*", "").strip().lower()
    if exists != "true":
        misc.print_warning(f"Workspace '{workspace_name}' does not exist. Skipping.")
        continue

    misc.print_info(f"Syncing workspace '{workspace_name}' with Git...", bold=True, end="")
    try:
        workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
    except Exception:
        misc.print_error(" ✖ Failed to get workspace ID.")
        continue

    git_status = fabcli.get_git_status(workspace_id)
    if not git_status:
        misc.print_warning(" ⚠ No Git status (workspace may not be connected to Git). Skipping.")
        continue
    if git_status.get("workspaceHead") == git_status.get("remoteCommitHash"):
        misc.print_warning(" ⚠ Already up to date.")
        continue

    remote_hash = git_status.get("remoteCommitHash")
    if not remote_hash:
        misc.print_warning(" ⚠ No remote commit hash. Skipping.")
        continue

    workspace_head = git_status.get("workspaceHead")
    result = fabcli.update_workspace_from_git(workspace_id, remote_hash, workspace_head)
    if result is None:
        misc.print_success(" ✔")
    else:
        misc.print_error(f" ✖ Sync failed: {result}")
    print("")

misc.print_success("Dev workspace sync completed.")
