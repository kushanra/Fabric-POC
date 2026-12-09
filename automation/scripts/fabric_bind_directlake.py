#!/usr/bin/env python3
"""
One-off: bind sm-icev2 (and other configured models) to fixed Direct Lake cloud connections.

Example (prd):
  python fabric_bind_directlake.py --environment prd \\
    --credentials automation/credentials/credentials.json
"""

import argparse
import os
import sys

import modules.fabric_cli_functions as fabcli
import modules.fabric_directlake_binding as directlake_binding
import modules.misc_functions as misc

parser = argparse.ArgumentParser(description="Bind Direct Lake semantic models to cloud connections")
parser.add_argument("--environment", required=True, help="dev, tst, or prd")
parser.add_argument("--credentials", help="Path to credentials.json (tenant_id, client_id, client_secret)")
parser.add_argument("--tenant_id", default=os.environ.get("FAB_TENANT_ID"))
parser.add_argument("--client_id", default=os.environ.get("FAB_SPN_CLIENT_ID"))
parser.add_argument("--client_secret", default=os.environ.get("FAB_SPN_CLIENT_SECRET"))
args = parser.parse_args()

if args.credentials:
    creds = misc.load_json(args.credentials) or {}
    args.tenant_id = args.tenant_id or creds.get("tenant_id")
    args.client_id = args.client_id or creds.get("client_id")
    args.client_secret = args.client_secret or creds.get("client_secret")

if not all([args.tenant_id, args.client_id, args.client_secret]):
    misc.print_error("Missing SPN credentials. Use --credentials or FAB_* env vars.", True)
    sys.exit(1)

fabcli.run_command("config set encryption_fallback_enabled true")
fabcli.run_command(
    f"auth login -u {args.client_id} -p {args.client_secret} --tenant {args.tenant_id}",
    silent=True,
)

main_json = misc.load_json(
    os.path.join(os.path.dirname(__file__), "../resources/environments/infrastructure.json")
)
env_json = misc.load_json(
    os.path.join(os.path.dirname(__file__), f"../resources/environments/infrastructure.{args.environment}.json")
)
env_definition = misc.merge_json(main_json, env_json)
if not env_definition:
    misc.print_error(f"No infrastructure definition for {args.environment}")
    sys.exit(1)

solution_name = env_definition["name"]
layer_definition = env_definition["layers"]["reporting"]
workspace_name = solution_name.format(layer="reporting", environment=args.environment)
workspace_name_escaped = workspace_name.replace("/", "\\/")
workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()

if not misc.is_guid(workspace_id):
    misc.print_error(f"Workspace not found: {workspace_name}")
    sys.exit(1)

misc.print_header(f"Direct Lake binding — {args.environment} ({workspace_name})")
succeeded, failed, skipped = directlake_binding.bind_from_layer_definition(
    workspace_id, args.environment, layer_definition, take_over=True
)
if skipped:
    misc.print_warning(f"Skipped {skipped} model(s) still on OneLake Direct Lake (not a bind failure).")
if failed:
    misc.print_error(
        f"Direct Lake bind finished with failures (succeeded={succeeded}, failed={failed}, skipped={skipped})."
    )
    sys.exit(1)
misc.print_success(f"Direct Lake bind succeeded ({succeeded} binding(s), skipped={skipped}).")
