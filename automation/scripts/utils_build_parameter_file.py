#---------------------------------------------------------
# Main script
#---------------------------------------------------------
import os, sys, io, argparse, copy, json
import modules.fabric_cli_functions as fabcli
import modules.misc_functions as misc
import shutil

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stdout.reconfigure(line_buffering=True)

# Get arguments
parser = argparse.ArgumentParser(description="Fabric IaC setup arguments")
parser.add_argument("--environments", required=False, default="dev,tst,prd", help="Comma seperated list of environments to include in parameter file.")
parser.add_argument("--source_environment", required=False, default="dev", help="The source environment serving as source for the values being replaced.")
parser.add_argument("--credentials", required=False, help="Path to a JSON credentials file (e.g. automation/credentials/credentials.json). Overrides env vars for tenant_id, client_id, and client_secret.")
parser.add_argument("--tenant_id", required=False, default=os.environ.get('FAB_TENANT_ID'), help="Azure Active Directory (Microsoft Entra ID) tenant ID used for authenticating with Fabric APIs. Defaults to the TENANT_ID environment variable.")
parser.add_argument("--client_id", required=False, default=os.environ.get('FAB_SPN_CLIENT_ID'), help="Client ID of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_ID environment variable.")
parser.add_argument("--client_secret", required=False, default=os.environ.get('FAB_SPN_CLIENT_SECRET'), help="Client secret of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_SECRET environment variable.")

args = parser.parse_args()
environments = args.environments.split(",")
source_environment = args.source_environment
tenant_id = args.tenant_id
client_id = args.client_id
client_secret = args.client_secret

if args.credentials:
    creds = misc.load_json(args.credentials) or {}
    if not tenant_id:
        tenant_id = creds.get("tenant_id")
    if not client_id:
        client_id = creds.get("client_id")
    if not client_secret:
        client_secret = creds.get("client_secret")

# Authenticate
fabcli.run_command("config set encryption_fallback_enabled true")
fabcli.run_command(f"auth login -u {client_id} -p {client_secret} --tenant {tenant_id}", silent=True)

data = {
    "environments": []
}

misc.print_header(f"Fetching environment details")

for environment in environments:    
    # Load JSON environment files (main and environment specific) and merge
    main_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.json'))
    env_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.{environment}.json'))
    env_definition = misc.merge_json(main_json, env_json)

    if env_definition:
        misc.print_info(f"Fetching details for {environment}...", bold=True, end="")
        
        solution_name = env_definition.get("name")
        layers = env_definition.get("layers")
        default_capacity_name = env_definition.get("generic").get("capacity_name")

        environment_definition = {
            "name": environment,
            "layers": [],
            # Optional: map DEV unique_name → env-specific item when names differ.
            # Only set in infrastructure.<env>.json; leaves DEV source names untouched.
            "item_name_aliases": env_definition.get("item_name_aliases") or {},
        }
        
        has_item_connections = False
        for layer_name, layer_definition in layers.items():
            workspace_name = solution_name.format(layer=layer_name, environment=environment)
            workspace_name_escaped = workspace_name.replace("/", "\\/")
            workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
            print(f"Getting data for {workspace_id}, {workspace_name}")
            if(misc.is_guid(workspace_id)):
                workspace_items = fabcli.list_all_workspace_items(workspace_id)

                layer = {
                    "name": layer_name,
                    "workspace_name": workspace_name,
                    "workspace_id": workspace_id,
                    "items": []
                }
    
                # Get all items in the workspace
                for item in workspace_items:
                    fabric_item = {
                        "unique_name": f"{item.get('displayName')}.{item.get('type')}",
                        "name": item.get("displayName"),
                        "id": item.get("id"),
                        "type": item.get("type")
                    }

                    if item.get("type") in {"Lakehouse", "SQLDatabase", "Warehouse"}:
                        # SQLDatabase (esp. Metadata) can take >60s under load; do not fail the
                        # whole parameter build — ICE/store releases only need Lakehouse details.
                        item_details = fabcli.get_item(
                            f"/{workspace_name_escaped}.Workspace/{item.get('displayName')}.{item.get('type')}",
                            retry_count=2,
                            timeout=180,
                        )
                        props = (item_details or {}).get("properties") or {}
                        if not props:
                            misc.print_warning(
                                f"Skipping connection metadata for {fabric_item['unique_name']} "
                                f"(fab get timed out or returned empty)."
                            )
                        else:
                            sql_endpoint = props.get("sqlEndpointProperties") or {}
                            fabric_item.update({
                                "connectionString": (
                                    props.get("connectionString")
                                    if item.get("type") != "Lakehouse"
                                    else sql_endpoint.get("connectionString")
                                ),
                                "databaseName": (
                                    props.get("databaseName")
                                    if item.get("type") == "SQLDatabase"
                                    else item_details.get("displayName")
                                    if item.get("type") == "Warehouse"
                                    else None
                                ),
                                "serverFqdn": props.get("serverFqdn") if item.get("type") == "SQLDatabase" else None,
                                "sqlEndpointId": sql_endpoint.get("id") if item.get("type") == "Lakehouse" else None,
                            })

                    layer["items"].append(fabric_item)

                # Get all layer connections
                if layer_definition.get("items"):
                    for item_type, items in layer_definition.get("items").items():
                        for item in items: 
                            if item.get("connection_name") and item_type in {"Lakehouse", "SQLDatabase", "Warehouse"}:
                                connection_name = item.get("connection_name").format(layer=layer_name, environment=environment)
                                if fabcli.connection_exists(connection_name):
                                    connection = fabcli.get_item(f".connections/{connection_name}.Connection")
                                    upd_item = next((i for i in layer["items"] if i.get('unique_name') == f"{item.get('item_name')}.{item_type}"), None)
                                    if upd_item:
                                        upd_item['connectionId'] = connection.get("id")

                environment_definition["layers"].append(layer)
        
        data["environments"].append(environment_definition)
    else:
        misc.print_warning(f"No environment definition found for {environment}... Skipping!")

    print("")

print(f"DATA: {data}")

# Save which items exist in each environment right now. The release plan and
# fabric_release.py use it to check that a selective release does not reference
# items missing from the target, and to remap ids of items created mid-release.
# Travels with the automation artifact; ids and names only, no connection details.
environment_items_file = os.path.join(os.path.dirname(__file__), "../resources/parameters/environment_items.json")
environment_items = {
    "source_environment": source_environment,
    "environments": [
        {
            "name": env.get("name"),
            "item_name_aliases": env.get("item_name_aliases") or {},
            "layers": [
                {
                    "name": layer.get("name"),
                    "workspace_id": layer.get("workspace_id"),
                    "items": [
                        {"unique_name": item.get("unique_name"), "id": item.get("id"), "type": item.get("type")}
                        for item in layer.get("items", [])
                    ],
                }
                for layer in env.get("layers", [])
            ],
        }
        for env in data["environments"]
    ],
}
with open(environment_items_file, "w", encoding="utf-8") as handle:
    json.dump(environment_items, handle, indent=2)
misc.print_info(f"Environment inventory written to {os.path.normpath(environment_items_file)}")

parameter_file_src = os.path.join(os.path.dirname(__file__), "../resources/parameters/parameter.yml")
cross_workspace_reference_file = os.path.join(
    os.path.dirname(__file__),
    "../resources/parameters/cross_workspace_references.json"
)
cross_workspace_reference_data = misc.load_json(cross_workspace_reference_file) or {}
cross_workspace_references = cross_workspace_reference_data.get("cross_workspace_references", [])

yml_data = misc.build_parameter_yml(
    parameter_file_src,
    data,
    cross_workspace_references
)
misc.remove_empty_replacements(parameter_file_src)

# Copy the parameter file to each solution folder, scoping cross-workspace
# key-value rules to the layer that owns the source item.
solution_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '../../solution'))
base_parameter_data = misc.load_parameter_yaml(parameter_file_src)
for folder in os.listdir(solution_root):
    folder_path = os.path.join(solution_root, folder)
    if os.path.isdir(folder_path):
        layer_parameter_data = copy.deepcopy(base_parameter_data)
        allowed_item_filters = {
            (
                reference.get("source_item_type", "DataPipeline"),
                reference.get("source_item_name")
            )
            for reference in cross_workspace_references
            if reference.get("source_layer", "").lower() == folder.lower()
        }

        key_value_entries = layer_parameter_data.get("key_value_replace", [])
        layer_parameter_data["key_value_replace"] = [
            entry for entry in key_value_entries
            if (entry.get("item_type"), entry.get("item_name")) in allowed_item_filters
        ]

        dest_path = os.path.join(folder_path, 'parameter.yml')
        misc.save_parameter_yaml(dest_path, layer_parameter_data)