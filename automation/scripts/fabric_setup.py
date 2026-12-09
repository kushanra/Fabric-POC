#---------------------------------------------------------
# Default values
#---------------------------------------------------------
action = "create" # Options: create/delete. Defaults to create if not set
default_environment = "dev"

# Timeouts for item operations when skip_item_creation is False (seconds).
# Based on: Fabric SQL Database "seconds" (Learn); Lakehouse "~1 min" (mslearn-fabric);
# Lakehouse SQL endpoint provisioning ~1 min; LRO/polling often 60–120s.
ITEM_EXISTS_TIMEOUT = 20       # exists check is a quick metadata call
ITEM_CREATE_TIMEOUT = 180      # 3 min: SQL DB fast, Lakehouse ~1 min, headroom for slow capacity
ITEM_GET_AFTER_CREATE_TIMEOUT = 90   # first metadata get after create; API can be briefly slow
LAKEHOUSE_SQL_ENDPOINT_POLL_TIMEOUT = 90   # poll until provisioningStatus != InProgress (~1 min typical)

#---------------------------------------------------------
# Main script
#---------------------------------------------------------
import os, sys, io, argparse, time, json, copy
import modules.fabric_cli_functions as fabcli
import modules.misc_functions as misc

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
sys.stdout.reconfigure(line_buffering=True)

# Get arguments
parser = argparse.ArgumentParser(description="Fabric IaC setup arguments")
parser.add_argument("--environment", required=False, default=default_environment, help="Environment to setup. Default is dev.")
parser.add_argument("--action", required=False, default=action, help="Indicates the action to perform (Create/Delete). Default is Create.")
parser.add_argument("--credentials", required=False, help="Path to a JSON credentials file (e.g. automation/credentials/credentials.json). Overrides env vars for tenant_id, client_id, client_secret, and github_pat.")
parser.add_argument("--tenant_id", required=False, default=os.environ.get('FAB_TENANT_ID'), help="Azure Active Directory (Microsoft Entra ID) tenant ID. Defaults to FAB_TENANT_ID env var.")
parser.add_argument("--client_id", required=False, default=os.environ.get('FAB_SPN_CLIENT_ID'), help="Client ID of the Azure AD application. Defaults to FAB_SPN_CLIENT_ID env var.")
parser.add_argument("--client_secret", required=False, default=os.environ.get('FAB_SPN_CLIENT_SECRET'), help="Client secret of the Azure AD application. Defaults to FAB_SPN_CLIENT_SECRET env var.")
parser.add_argument("--github_pat", required=False, default=os.environ.get('GITHUB_PAT'), help="Github Personal Access Token. Defaults to GITHUB_PAT env var.")

args = parser.parse_args()

# Load credentials from JSON file if provided (values from CLI args take precedence)
if args.credentials:
    try:
        with open(args.credentials, 'r') as f:
            creds = json.load(f)
        if not args.tenant_id:
            args.tenant_id = creds.get("tenant_id")
        if not args.client_id:
            args.client_id = creds.get("client_id")
        if not args.client_secret:
            args.client_secret = creds.get("client_secret")
        if not args.github_pat:
            args.github_pat = creds.get("github_pat")
        print(f"[info] Loaded credentials from {args.credentials}")
    except FileNotFoundError:
        print(f"[error] Credentials file not found: {args.credentials}")
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"[error] Invalid JSON in credentials file: {e}")
        sys.exit(1)

environment = args.environment
tenant_id = args.tenant_id
client_id = args.client_id
client_secret = args.client_secret
github_pat = args.github_pat
action = args.action.lower()

# Validate credentials are present
if not tenant_id or not client_id or not client_secret:
    missing = []
    if not tenant_id: missing.append("FAB_TENANT_ID / credentials.tenant_id")
    if not client_id: missing.append("FAB_SPN_CLIENT_ID / credentials.client_id")
    if not client_secret: missing.append("FAB_SPN_CLIENT_SECRET / credentials.client_secret")
    misc.print_error(f"Missing required credentials: {', '.join(missing)}")
    misc.print_error("Provide via --credentials file, CLI args, or environment variables.")
    sys.exit(1)

# Authenticate
misc.print_info("Authenticating with Fabric...", end="")
fabcli.run_command("config set encryption_fallback_enabled true", silent=True)
fabcli.run_command("config set folder_listing_enabled true", silent=True)
fabcli.run_command(f"auth login -u {client_id} -p {client_secret} --tenant {tenant_id}", silent=True)
auth_status = fabcli.run_command("auth status", silent=True)
print(f"\n    [debug] Auth status: {auth_status}")
if "error" in auth_status.lower() or "not " in auth_status.lower() or not auth_status.strip():
    misc.print_error(f" ✖ Authentication failed!")
    print(f"    [hint] Verify SPN_TENANT_ID, SPN_CLIENT_ID, SPN_CLIENT_SECRET secrets are correct.")
    print(f"    [hint] Verify the service principal is a member of the Fabric Admin group.")
    sys.exit(1)
else:
    misc.print_success(" ✔")

# Load JSON environment files (main and environment specific) and merge
main_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.json'))
env_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.{environment}.json'))
env_definition = misc.merge_json(main_json, env_json)

if action == "create":
    generic_connection_header_printed = False
    connection_permissions = env_definition.get("generic", {}).get("permissions")

    if (env_definition.get("generic").get("fabric_connections") and env_definition.get("generic").get("is_primary")):
        misc.print_header(f"Configuring generic solution connections") if not generic_connection_header_printed else None
        generic_connection_header_printed = True

        for connection in env_definition.get("generic").get("fabric_connections"):
            misc.print_info(f"Creating Fabric connection '{connection.get('name')}'...", bold=True, end="")
            fabric_connection = False
            if not fabcli.connection_exists(connection.get("name")):
                fabric_connection = fabcli.create_fabric_connection(
                    connection.get("name"),
                    connection.get("type"),
                    tenant_id,
                    client_id,
                    client_secret
                )
                if fabric_connection:
                    misc.print_success(" ✔")
                else: 
                    misc.print_error(f" ✖ Failed!")    
            else:
                misc.print_warning(" ⚠ Already exists")
                fabric_connection = fabcli.get_connection(connection.get('name'))

            if connection_permissions and fabric_connection:
                print(f"  • Assigning connection permissions...", end="")
                
                for permission, definitions in connection_permissions.items():
                    for definition in definitions:
                        role = "Owner" if permission == "Admin" else "User"
                        fabcli.add_connection_roleassignment(
                            fabric_connection.get("id"),
                            definition.get("id"),
                            definition.get("type"),
                            role
                            )
                misc.print_success(" ✔")


    git_settings = env_definition.get("generic").get("git_settings")
    git_connection = None
        
    if git_settings:
        misc.print_header(f"Configuring generic solution connections") if not generic_connection_header_printed else None
        generic_connection_header_printed = True
        misc.print_info(f"Creating source control connection '{git_settings.get("myGitCredentials").get("connection_name")}'", bold=True, end="")
        
        git_permissions = env_definition.get("generic", {}).get("permissions")
        connection_identifier = git_settings.get("myGitCredentials").get("connection_name") if git_settings.get("myGitCredentials").get("connection_name") else git_settings.get("myGitCredentials").get("connectionId")

        if fabcli.connection_exists(connection_identifier):
            git_connection = fabcli.get_connection(connection_identifier)
            misc.print_warning(f" ⚠ Already exists")
        else:           
            if git_settings.get('gitProviderDetails').get('gitProviderType').lower() == "github":
                repo_url = f"https://github.com/{git_settings.get('gitProviderDetails').get('ownerName')}/{git_settings.get('gitProviderDetails').get('repositoryName')}"
                fabcli.create_github_connection(git_settings.get("myGitCredentials").get("connection_name"), repo_url, github_pat)
                git_connection = fabcli.get_connection(connection_identifier)
            else:
                repo_url = f"https://dev.azure.com/{git_settings.get('gitProviderDetails').get('organizationName')}/{git_settings.get('gitProviderDetails').get('projectName')}/_git/{git_settings.get('gitProviderDetails').get('repositoryName')}"
                fabcli.create_azuredevops_connection(git_settings.get("myGitCredentials").get("connection_name"), repo_url, tenant_id, client_id, client_secret)
                git_connection = fabcli.get_connection(connection_identifier)
            
            if git_connection:
                misc.print_success(" ✔")
            else:
                misc.print_error(f" ✖ Failed to create Git connection!")
                if git_settings.get('gitProviderDetails').get('gitProviderType').lower() == "github":
                    print(f"    [hint] Verify the GIT_PAT secret is set and the PAT has 'repo' scope.")
                    print(f"    [hint] Verify the repo URL is correct: https://github.com/{git_settings.get('gitProviderDetails').get('ownerName')}/{git_settings.get('gitProviderDetails').get('repositoryName')}")
                    print(f"    [hint] Verify the PAT has access to the repository.")
                else:
                    print(f"    [hint] Verify the service principal has access to the Azure DevOps repository.")
                    print(f"    [hint] Verify the repo URL is correct: https://dev.azure.com/{git_settings.get('gitProviderDetails').get('organizationName')}/{git_settings.get('gitProviderDetails').get('projectName')}/_git/{git_settings.get('gitProviderDetails').get('repositoryName')}")

        if connection_permissions and git_connection:
            print(f"  • Assigning connection permissions...", end="")
            for permission, definitions in connection_permissions.items():
                for definition in definitions:
                    role = "Owner" if permission == "Admin" else "User"
                    fabcli.add_connection_roleassignment(
                        git_connection.get("id"),
                        definition.get("id"),
                        definition.get("type"),
                        role
                        )
            misc.print_success(" ✔")

    if env_definition:
        misc.print_header(f"Setting up {environment} environment")
        
        solution_name = env_definition.get("name")
        layers = env_definition.get("layers")
        default_capacity_name = env_definition.get("generic").get("capacity_name")
        
        has_item_connections = False
        for layer, layer_definition in layers.items():
            print("")
            workspace_name = solution_name.format(layer=layer, environment=environment)
            workspace_name_escaped = workspace_name.replace("/", "\\/")
            capacity_name = layer_definition.get("capacity_name", default_capacity_name)
            
            misc.print_info(f"Creating workspace '{workspace_name}'...", bold=True, end="")

            if fabcli.run_command(f"exists '{workspace_name_escaped}.Workspace'").replace("*", "").strip().lower() == "false":
                create_output = fabcli.run_command(f"create '{workspace_name_escaped}.Workspace' -P capacityname={capacity_name}")
                if "unauthorized" in create_output.lower() or "error" in create_output.lower() or "denied" in create_output.lower():
                    misc.print_error(f" ✖ Failed! {create_output.strip()}")
                    print(f"    [hint] Ensure 'Service principals can use Fabric APIs' is enabled in Fabric Admin Portal → Tenant settings.")
                    print(f"    [hint] The security group containing the SPN must be specified in that setting.")
                    continue
                misc.print_success(" ✔", bold=True)
            else:
                misc.print_warning(f" ⚠ Already exists", bold=True)

            workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
            if not workspace_id or "notfound" in workspace_id.lower() or "error" in workspace_id.lower():
                misc.print_error(f"    ✖ Could not retrieve workspace ID. Skipping remaining config for this workspace.")
                continue
                
            # Update layer_definition
            layer_definition["workspace_id"] = workspace_id
            layer_definition["workspace_name"] = workspace_name
            
            permissions = layer_definition.get("permissions") or env_definition.get("generic", {}).get("permissions")

            if permissions:
                for permission, definitions in permissions.items():
                    for definition in definitions:
                        misc.print_info(f"  • Assigning workspace permission for identity {definition.get('id')}...", end="")
                        acl_result = fabcli.run_command(f"acl set '{workspace_name_escaped}.Workspace' -I {definition.get('id')} -R {permission.lower()} -f")
                        if acl_result and ("error" in acl_result.lower() or "notfound" in acl_result.lower() or "unauthorized" in acl_result.lower()):
                            misc.print_error(f" ✖ Failed! {acl_result.strip()}")
                        else:
                            misc.print_success(" ✔")
                
            if (layer_definition.get("create_workspace_identity", False)):
                misc.print_info(f"  • Creating workspace identity...", end="")
                if fabcli.run_command(f"exists '{workspace_name_escaped}.Workspace/.managedidentities/{workspace_name_escaped}.ManagedIdentity'").replace("*", "").strip().lower() == "false":
                    fabcli.run_command(f"create '{workspace_name_escaped}.Workspace/.managedidentities/{workspace_name_escaped}.ManagedIdentity'")
                    misc.print_success(" ✔")
                else:
                    misc.print_warning(f" ⚠ Already exists", bold=True)      

            if layer_definition.get("items"):
                print_item_header = True
                for item_type, items in layer_definition.get("items").items():
                    for item in items:
                        if item.get("connection_name") and item_type in {"Lakehouse", "SQLDatabase", "Warehouse"}:
                            has_item_connections = True

                        if not item.get("skip_item_creation", False):
                            if print_item_header:
                                print(f"  • Creating workspace items:")
                                sys.stdout.flush()
                                print_item_header = False

                            item_folder = f'{item.get("item_folder")}/' if item.get("item_folder") else ""
                            misc.print_info(f"    ◦ {item_type}: {item_folder}{item.get("item_name")}...", end="")
                            sys.stdout.flush()
                            if not fabcli.item_exists(f'{workspace_name_escaped}.Workspace/{item_folder}{item.get("item_name")}.{item_type}', timeout=ITEM_EXISTS_TIMEOUT):
                                fabcli.run_command(f"create '{workspace_name_escaped}.Workspace/{item_folder}{item.get("item_name")}.{item_type}'", timeout=ITEM_CREATE_TIMEOUT)
                                item["item_metadata"] = fabcli.get_item(f"/{workspace_name_escaped}.Workspace/{item_folder}{item.get('item_name')}.{item_type}", retry_count=2, timeout=ITEM_GET_AFTER_CREATE_TIMEOUT)
                                
                                if item_type in {"Lakehouse"}:
                                    # Wait until SQL endpoint provisioning completes (~1 min typical; Learn/docs)
                                    start_time = time.time()
                                    while True:
                                        props = (item.get("item_metadata") or {}).get("properties") or {}
                                        sql_props = props.get("sqlEndpointProperties") or {}
                                        status = sql_props.get("provisioningStatus")
                                        if status and status != "InProgress":
                                            break
                                        if time.time() - start_time > LAKEHOUSE_SQL_ENDPOINT_POLL_TIMEOUT:
                                            misc.print_warning(" ⚠ Timed out waiting for Lakehouse SQL endpoint provisioning")
                                            break
                                        print(".", end="")
                                        time.sleep(2)
                                        item["item_metadata"] = fabcli.get_item(f"/{workspace_name_escaped}.Workspace/{item_folder}{item.get('item_name')}.{item_type}", timeout=ITEM_GET_AFTER_CREATE_TIMEOUT)

                                if item["item_metadata"]:                           
                                    misc.print_success(" ✔")
                                else:
                                    misc.print_error(" ✖ Failed!")
                            else:
                                item["item_metadata"] = fabcli.get_item(f"/{workspace_name_escaped}.Workspace/{item_folder}{item.get('item_name')}.{item_type}")
                                misc.print_warning(f" ⚠ Already exists")
  
            if layer_definition.get("private_endpoints"):
                print("  • Creating private endpoints:")
                for private_endpoint in layer_definition.get("private_endpoints"):
                    resource_type = misc.get_private_endpoint_resource_type(private_endpoint.get("id"))
                    print(f"    ◦ Provisioning {private_endpoint.get('name')}...", end="")

                    if (fabcli.item_exists(f"{workspace_name_escaped}.Workspace/.managedprivateendpoints/{private_endpoint.get('name')}.ManagedPrivateEndpoint")):
                        misc.print_warning(" ⚠ Already exists")
                    else:
                        try:
                            mpe_result = fabcli.run_command(
                                f'create {workspace_name_escaped}.Workspace/.managedprivateendpoints/'
                                f'{private_endpoint.get("name")}.ManagedPrivateEndpoint'
                                f' -P targetPrivateLinkResourceId={private_endpoint.get("id")},targetSubresourceType={resource_type},'
                                f'autoApproveEnabled=true' if private_endpoint.get("auto_approve") else 'autoApproveEnabled=false'
                            )
                            misc.print_success(" ✔")
                        except:
                            misc.print_error("  ✖ Failed!")

            if git_connection and layer_definition.get("git_directoryName"):
                misc.print_info(f"  • Setting up Git integration...", end="")
                ws_git_settings = copy.deepcopy(env_definition.get("generic").get("git_settings"))
                
                if ws_git_settings.get("myGitCredentials", {}).get("connection_name"):
                    ws_git_settings["myGitCredentials"].pop("connection_name", None)
                ws_git_settings["myGitCredentials"]["connectionId"] = git_connection.get("id")
                ws_git_settings["gitProviderDetails"]["directoryName"] = layer_definition.get("git_directoryName")
                
                connect_response = fabcli.connect_workspace_to_git(workspace_id, ws_git_settings)
                if connect_response:                            
                    init_response = fabcli.initialize_git_connection(workspace_id)
                    if init_response is None:
                        misc.print_error(" ✖ Failed!")
                        continue
                    if init_response.get("requiredAction") == "UpdateFromGit" and init_response.get("remoteCommitHash"):
                        fabcli.update_workspace_from_git(workspace_id, init_response.get("remoteCommitHash"), init_response.get("workspaceHead"))
                    elif init_response.get("requiredAction") not in (None, "None"):
                        misc.print_warning(f" ⚠ Initialization required action '{init_response.get('requiredAction')}' is not handled.")

                    misc.print_success(" ✔")
                else:
                    misc.print_error(f" ✖ Failed!")
                    print(f"    [hint] Check Fabric Admin Portal → Tenant settings → 'Users can synchronize workspace items with their Git repositories' is enabled.")
                    print(f"    [hint] Ensure the security group containing the SPN is allowed.")
        
        if has_item_connections:
            misc.print_header(f"Configuring item connections")
            

            for layer, layer_definition in layers.items():
                workspace_name = solution_name.format(layer=layer, environment=environment)
                workspace_name_escaped = workspace_name.replace("/", "\\/")
                
                # Update layer_definition
                layer_definition["workspace_name"] = workspace_name

                if layer_definition.get("items"):
                    for item_type, items in layer_definition.get("items").items():
                        for item in items:

                            if item.get("connection_name") and item_type in {"Lakehouse", "SQLDatabase", "Warehouse"}:
                                connection_name = item.get("connection_name").format(layer=layer, environment=environment)
                                item["item_metadata"] = fabcli.get_item(f"/{workspace_name_escaped}.Workspace/{item.get('item_name')}.{item_type}")
                                
                                misc.print_info(f"\nCreating item connection for {connection_name}...", bold=True, end="")

                                if item["item_metadata"]:
                                    server = (
                                        item.get("item_metadata").get("properties").get("sqlEndpointProperties").get("connectionString") if item_type == "Lakehouse" else
                                        item.get("item_metadata").get("properties").get("serverFqdn") if item_type == "SQLDatabase" else
                                        item.get("item_metadata").get("properties").get("connectionString")  
                                    )

                                    database = (
                                        item.get("item_name") if item_type in ("Lakehouse","Warehouse") else
                                        item.get("item_metadata").get("properties").get("databaseName") 
                                    )

                                    if not fabcli.connection_exists(connection_name):
                                        fabcli.create_sql_connection(connection_name, server, database, tenant_id, client_id, client_secret)
                                        misc.print_success(" ✔")
                                    else:
                                        misc.print_warning(" ⚠ Already exists")


                                    item["connection_metadata"] = fabcli.get_item(f".connections/{connection_name}.Connection")

                                    if permissions and fabcli.connection_exists(connection_name):
                                        print(f"  • Assigning connection permissions...", end="")
                                        for permission, definitions in permissions.items():
                                            for definition in definitions:
                                                role = "Owner" if permission == "Admin" else "User"
                                                fabcli.add_connection_roleassignment(
                                                    item.get("connection_metadata").get("id"), 
                                                    definition.get("id"),
                                                    definition.get("type"),
                                                    role
                                                    )
                                        misc.print_success(" ✔")
                                else:
                                    misc.print_error(" ✖ Failed to retrieve item!")
    else:
        misc.print_warning(f"No environment definition found for {environment}... Skipping setup!")

    print("")

elif action == "delete": 

    misc.print_header(f"Deleting generic solution connections")

    if (env_definition.get("generic").get("fabric_connections") and env_definition.get("generic").get("is_primary")):
        for connection in env_definition.get("generic").get("fabric_connections"):
            try:
                if fabcli.connection_exists(connection.get("name")):
                    misc.print_info(f"Deleting connection '{connection.get('name')}'...", bold=True, end="")
                    fabcli.run_command(f"rm .connections/{connection.get('name')}.Connection -f")
                    misc.print_success(f" ✔")
                else:
                    misc.print_info(f"Connection '{connection.get('name')}'...", bold=True, end="")
                    misc.print_warning(f" ⚠ Does not exist. Skipping.")
            except Exception as e:
                misc.print_error(f" ✖ Error deleting connection '{connection.get('name')}': {e}")

    git_settings = env_definition.get("generic").get("git_settings")
    git_connection = None
        
    if git_settings:
        try:
            connection_identifier = git_settings.get("myGitCredentials").get("connection_name") if git_settings.get("myGitCredentials").get("connection_name") else git_settings.get("myGitCredentials").get("connectionId")
            if fabcli.connection_exists(connection_identifier):
                git_connection = fabcli.get_connection(connection_identifier)
                if git_connection:
                    misc.print_info(f"Deleting connection '{git_connection.get('displayName')}'...", bold=True, end="")
                    fabcli.run_command(f"rm .connections/{git_connection.get('displayName')}.Connection -f")
                    misc.print_success(f" ✔")
                else:
                    misc.print_warning(f"Connection '{connection_identifier}' exists but could not be retrieved. Skipping deletion.")
            else:
                misc.print_info(f"Git connection '{connection_identifier}'...", bold=True, end="")
                misc.print_warning(f" ⚠ Does not exist. Skipping.")
        except Exception as e:
            misc.print_error(f" ✖ Error deleting Git connection: {e}")

    misc.print_header(f"Deleting {environment} environment")
    
    solution_name = env_definition.get("name")
    layers = env_definition.get("layers")
    default_capacityid = env_definition.get("generic").get("capacity_id")

    for layer, layer_definition in layers.items():
        workspace_name = solution_name.format(layer=layer, environment=environment)
        workspace_name_escaped = workspace_name.replace("/", "\\/")
        misc.print_info(f"Deleting workspace '{workspace_name}'...", bold=True, end="")
        try:
            if fabcli.run_command(f"exists '{workspace_name_escaped}.Workspace'").replace("*", "").strip().lower() == "true":

                if layer_definition.get("private_endpoints"):
                    for private_endpoint in layer_definition.get("private_endpoints"):
                        if (fabcli.item_exists(f"{workspace_name_escaped}.Workspace/.managedprivateendpoints/{private_endpoint.get('name')}.ManagedPrivateEndpoint")):
                            fabcli.run_command(f"rm '{workspace_name_escaped}.Workspace/.managedprivateendpoints/{private_endpoint.get('name')}.ManagedPrivateEndpoint' -f")

                fabcli.run_command(f"rm '{workspace_name_escaped}.Workspace' -f")
                misc.print_success(" ✔")
            else:
                misc.print_warning(f" ⚠ Does not exist. Skipping deletion!")
        except Exception as e:
            misc.print_error(f" ✖ Error deleting workspace '{workspace_name}': {e}")

        if layer_definition.get("items"):
            for item_type, items in layer_definition.get("items").items():
                for item in items:    
                    if item.get("connection_name") and item_type in {"Lakehouse", "SQLDatabase", "Warehouse"}:
                        connection_name = item.get("connection_name").format(layer=layer, environment=environment)
                        misc.print_info(f"  • Deleting connection '{connection_name}'... ", bold=False, end="")
                        try:
                            if fabcli.run_command(f"exists .connections/{connection_name}.Connection").replace("*", "").strip().lower() == "true":
                                fabcli.run_command(f"rm .connections/{connection_name}.Connection -f")
                                misc.print_success(" ✔")
                            else:
                                misc.print_warning(f" ⚠ Does not exist. Skipping deletion!")
                        except Exception as e:
                            misc.print_error(f" ✖ Error: {e}")
else:
    misc.print_error(f"Invalid action specified: {action}. Supported values are Create/Delete.")