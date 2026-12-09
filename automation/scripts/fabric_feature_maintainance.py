import os, argparse, json, copy
import modules.fabric_cli_functions as fabcli
import modules.misc_functions as misc

default_branch_name = os.environ.get('GITHUB_REF_NAME') if os.environ.get('GITHUB_REF_NAME') else os.environ.get('BUILD_SOURCEBRANCH').removeprefix("refs/heads/") if os.environ.get('BUILD_SOURCEBRANCH') else None

# Get arguments 
parser = argparse.ArgumentParser(description="Fabric feature maintainance arguments")
parser.add_argument("--tenant_id", required=False, default=os.environ.get('FAB_TENANT_ID'), help="Azure Active Directory (Microsoft Entra ID) tenant ID used for authenticating with Fabric APIs. Defaults to the TENANT_ID environment variable.")
parser.add_argument("--client_id", required=False, default=os.environ.get('FAB_SPN_CLIENT_ID'), help="Client ID of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_ID environment variable.")
parser.add_argument("--client_secret", required=False, default=os.environ.get('FAB_SPN_CLIENT_SECRET'), help="Client secret of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_SECRET environment variable.")
parser.add_argument("--branch_name", required=False, default=default_branch_name, help="The name of the Git feature branch to operate on. Used for workspace setup, automation, and CI/CD logic. Defaults to a predefined variable `branch_name`.")
parser.add_argument("--action", required=False, default="create", help="Action to perform: `create`, `update`, `disconnect`, `reconnect`, `grant_access`, or `delete`. Default is `create`.")
parser.add_argument("--layers", required=False, default="all", help="Comma-separated feature layers to target (e.g. ingestion,reporting), or `all`. Defaults to all layers in feature.json.")
parser.add_argument("--principal_ids", required=False, default="", help="For grant_access: comma-separated Entra object IDs (users or groups). Use `feature_json` to re-apply permissions from feature.json.")
parser.add_argument("--role", required=False, default="contributor", help="For grant_access with explicit principal_ids: workspace role (admin, member, contributor, viewer). Ignored when principal_ids=feature_json.")
parser.add_argument("--git_init_strategy", required=False, default="PreferRemote", help="For reconnect: Fabric initializeConnection strategy (`PreferRemote` or `PreferWorkspace`). Default PreferRemote.")

args = parser.parse_args()
tenant_id = args.tenant_id
client_id = args.client_id
client_secret = args.client_secret
branch_name = args.branch_name
action = args.action
layers_arg = (args.layers or "all").strip()
principal_ids_arg = (args.principal_ids or "").strip()
role_arg = (args.role or "contributor").strip().lower()
git_init_strategy = (args.git_init_strategy or "PreferRemote").strip()

feature_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/feature.json'))
layers = feature_json.get("layers")
permissions = feature_json.get("permissions")
capacity_name = feature_json.get("capacity_name")
feature_name = feature_json.get("feature_name")
git_settings = feature_json.get("git_settings")
branch_name_trimmed = branch_name.replace("feature/", "").replace("/feature", "")


def selected_layers(all_layers: dict, layers_input: str) -> dict:
    """Filter feature.json layers by a comma-separated list (case-insensitive)."""
    if not layers_input or layers_input.lower() == "all":
        return all_layers

    requested = [part.strip() for part in layers_input.split(",") if part.strip()]
    if not requested:
        return all_layers

    layer_lookup = {name.lower(): name for name in all_layers}
    selected = {}
    unknown = []
    for name in requested:
        canonical = layer_lookup.get(name.lower())
        if canonical:
            selected[canonical] = all_layers[canonical]
        else:
            unknown.append(name)

    if unknown:
        allowed = ", ".join(all_layers.keys())
        misc.print_error(f"Unknown layer(s): {', '.join(unknown)}. Allowed: {allowed}")
        exit(1)

    return selected


def parse_principal_ids(raw: str) -> list:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def grant_workspace_access(workspace_name_escaped: str, role: str, identity_id: str) -> None:
    fabcli.run_command(
        f"acl set '{workspace_name_escaped}.Workspace' -I {identity_id} -R {role.lower()} -f"
    )


ALLOWED_ROLES = {"admin", "member", "contributor", "viewer"}
ALLOWED_GIT_INIT_STRATEGIES = {"PreferRemote", "PreferWorkspace"}


def resolve_git_connection_id(settings: dict):
    """Resolve Fabric Git credentials connection id from feature.json git_settings."""
    credentials = settings.get("myGitCredentials") or {}
    connection_id = None

    if credentials.get("connectionId"):
        if fabcli.connection_exists(credentials.get("connectionId")):
            connection_id = credentials.get("connectionId")

    if credentials.get("connection_name"):
        if settings.get("gitProviderDetails", {}).get("gitProviderType", "").lower() == "github":
            identity_username = os.environ.get("GITHUB_ACTOR")
            identity_id = os.environ.get("GITHUB_ACTOR_ID")
        else:
            identity_username = os.getenv("BUILD_REQUESTEDFOREMAIL").split("@")[0].upper() if os.getenv("BUILD_REQUESTEDFOREMAIL") else None
            identity_id = os.getenv("BUILD_REQUESTEDFORID")

        connection_name = credentials.get("connection_name").format(
            identity_id=identity_id, identity_username=identity_username
        )
        if fabcli.connection_exists(connection_name):
            connection_id = fabcli.run_command(f"get .connections/{connection_name}.Connection -q id").strip()

    return connection_id


def build_git_connect_payload(branch: str, directory_name: str, connection_id: str) -> dict:
    payload = copy.deepcopy(git_settings)
    payload["gitProviderDetails"]["branchName"] = branch
    payload["gitProviderDetails"]["directoryName"] = directory_name
    payload["myGitCredentials"] = {
        "source": "ConfiguredConnection",
        "connectionId": connection_id,
    }
    return payload


def connect_and_initialize_workspace(workspace_id: str, layer_definition: dict, branch: str, init_strategy: str = "PreferRemote") -> bool:
    """Connect workspace to Git and initialize. Returns True on success."""
    if not git_settings:
        misc.print_error("No git_settings in feature.json.")
        return False

    connection_id = resolve_git_connection_id(git_settings)
    if not connection_id:
        misc.print_error("Git connection not found (check FabricGitConnection-Actions).")
        return False

    # One-shot status check (avoid get_git_connection retries on NotConnected).
    status_raw = fabcli.run_command(f"api -X get workspaces/{workspace_id}/git/connection", silent=True)
    try:
        status_parsed = json.loads(status_raw) if status_raw else {}
        status_text = status_parsed.get("text") or {}
        state = status_text.get("gitConnectionState") if isinstance(status_text, dict) else None
    except (json.JSONDecodeError, AttributeError):
        state = None

    if state and state != "NotConnected":
        misc.print_warning(f" ⚠ Already connected ({state}). Skipping connect.")
        return True

    connect_payload = build_git_connect_payload(
        branch, layer_definition.get("git_directoryName"), connection_id
    )
    connect_response = fabcli.connect_workspace_to_git(workspace_id, connect_payload)
    if not connect_response:
        misc.print_error("Connect failed. Verify connection and tenant Git settings.")
        return False

    init_response = fabcli.initialize_git_connection(workspace_id, initialization_strategy=init_strategy)
    if init_response is None:
        misc.print_error("Initialize connection failed.")
        return False

    required = init_response.get("requiredAction")
    if required == "UpdateFromGit" and init_response.get("remoteCommitHash"):
        fabcli.update_workspace_from_git(
            workspace_id,
            init_response.get("remoteCommitHash"),
            init_response.get("workspaceHead"),
        )
    elif required not in (None, "None"):
        misc.print_warning(f" ⚠ Initialization required action '{required}' is not handled automatically.")

    return True


fabcli.run_command("config set encryption_fallback_enabled true")
fabcli.run_command(f"auth login -u {client_id} -p {client_secret} --tenant {tenant_id}")

if action == "create":
    misc.print_header(f"Setting up feature development workspaces")
    for layer, layer_definition in layers.items():
            workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
            workspace_name_escaped = workspace_name.replace("/", "\\/")

            if fabcli.run_command(f"exists {workspace_name_escaped}.Workspace").replace("*", "").strip().lower() == "false":
                misc.print_info(f"Creating workspace '{workspace_name}'...", bold=True, end="")
                fabcli.run_command(f"create '{workspace_name_escaped}.Workspace' -P capacityname={capacity_name}")
                workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
                misc.print_success(" ✔", bold=True)

                if permissions:
                    misc.print_info(f"  • Assigning workspace permissions...", end="")
                    for permission, definitions in permissions.items():
                        for definition in definitions:
                            fabcli.run_command(f"acl set '{workspace_name_escaped}.Workspace' -I {definition.get("id")} -R {permission.lower()} -f")
                    misc.print_success(" ✔")

                if layer_definition.get("spark_settings"):
                    misc.print_info(f"  • Set workspace spark settings... ", end="")
                    spark_settings = misc.flatten_dict(layer_definition.get("spark_settings"))
                    for key, value in spark_settings:
                        fabcli.run_command(f"set '{workspace_name_escaped}.Workspace' -q sparkSettings.{key} -i {value} -f")
                    misc.print_success(" ✔")

                if git_settings:
                    connection_id = None
                    misc.print_info(f"  • Setting up Git integration ({git_settings.get('gitProviderDetails').get('gitProviderType')})...", end="")
                    
                    if git_settings.get("myGitCredentials").get("connectionId"):
                        if fabcli.connection_exists(git_settings.get("myGitCredentials").get("connectionId")):
                            connection_id = git_settings.get("myGitCredentials").get("connectionId")

                    if git_settings.get("myGitCredentials").get("connection_name"):
                        if git_settings.get('gitProviderDetails').get('gitProviderType').lower() == "github":
                            identity_username = os.environ.get('GITHUB_ACTOR')
                            identity_id =  os.environ.get("GITHUB_ACTOR_ID")
                        else:
                            identity_username = os.getenv("BUILD_REQUESTEDFOREMAIL").split("@")[0].upper() if os.getenv("BUILD_REQUESTEDFOREMAIL") else None
                            identity_id = os.getenv("BUILD_REQUESTEDFORID")

                        connection_name = git_settings.get("myGitCredentials").get("connection_name").format(identity_id=identity_id, identity_username=identity_username)
                        
                        if fabcli.connection_exists(connection_name):
                            connection_id = fabcli.run_command(f"get .connections/{connection_name}.Connection -q id")
                            git_settings["myGitCredentials"].pop("connection_name", None) # Remove connection name
                            git_settings["myGitCredentials"]["connectionId"] = connection_id # Add connection id required by Fabric REST API
                        
                    if connection_id:
                        git_settings["gitProviderDetails"]["branchName"] = branch_name
                        git_settings["gitProviderDetails"]["directoryName"] = layer_definition.get("git_directoryName")
                        
                        connect_response = fabcli.connect_workspace_to_git(workspace_id, git_settings)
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
                            misc.print_error(f" ✖ Failed! Please verify connection and tenant settings.")
                    else:
                        misc.print_error(f"Connection not found. Skipping Git integration setup.")
                        
            else: # Support workspace synchronization on commit for existing workspaces in Azure DevOps scenario
                misc.print_info(f"{workspace_name} already exist. Feature workspace creation skipped!", bold=True)
                if layer_definition.get("git_synchronize_on_commit", False):
                    misc.print_info(f"  • Synchronizing workspace {workspace_name_escaped} with latest changes from Git...", end="")
                    workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
                    
                    git_status = fabcli.get_git_status(workspace_id)

                    if git_status and git_status.get("workspaceHead") == git_status.get("remoteCommitHash"):
                        misc.print_warning(" ⚠ Already up to date.")
                        continue
                    else:
                        try:
                            fabcli.update_workspace_from_git(workspace_id, git_status.get("remoteCommitHash"), git_status.get("workspaceHead"))
                            misc.print_success(" ✔")
                        except:
                            misc.print_error(" ✖ Failed!")
            print ("")
    misc.print_success(f"Feature development workspace setup completed!",bold = True)
elif action == "update": # Support workspace synchronization on commit for existing workspaces in GitHub scenario
    misc.print_header(f"Synchronizing feature development workspaces")
    for layer, layer_definition in layers.items():
            workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
            workspace_name_escaped = workspace_name.replace("/", "\\/")
            if layer_definition.get("git_synchronize_on_commit", False):
                misc.print_info(f"Synchronizing workspace {workspace_name_escaped} with latest changes from Git repo...", bold=True, end="")
                workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()

                git_status = fabcli.get_git_status(workspace_id)
                if git_status and git_status.get("workspaceHead") == git_status.get("remoteCommitHash"):
                    misc.print_warning(" ⚠ Already up to date.")
                    continue
                else:
                    fabcli.update_workspace_from_git(workspace_id, git_status.get("remoteCommitHash"), git_status.get("workspaceHead"))
                    misc.print_success(" ✔")

            print ("")
    misc.print_success(f"Feature development workspace setup completed!",bold = True)
elif action == "disconnect":
    misc.print_header(f"Disconnect feature development workspaces from Git")

    branch_name_trimmed = branch_name.removeprefix("refs/heads/feature/").removeprefix("feature/")
    target_layers = selected_layers(layers, layers_arg)
    misc.print_info(f"Target layers: {', '.join(target_layers.keys())}", bold=True)

    for layer, layer_definition in target_layers.items():
        workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
        workspace_name_escaped = workspace_name.replace("/", "\\/")
        misc.print_info(f"Disconnecting workspace '{workspace_name}' from Git... ", bold=True, end="")
        if fabcli.run_command(f"exists {workspace_name_escaped}.Workspace").replace("*", "").strip().lower() != "true":
            misc.print_warning(" ⚠ Workspace does not exist. Skipping!")
            continue

        workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
        if not workspace_id:
            misc.print_error(" ✖ Could not resolve workspace id!")
            exit(1)
        if fabcli.disconnect_workspace_from_git(workspace_id):
            misc.print_success(" ✔")
        else:
            misc.print_error(" ✖ Failed!")
            exit(1)

    misc.print_success(f"Git disconnect completed! Workspace items were kept.", bold=True)
elif action == "reconnect":
    misc.print_header(f"Reconnect feature development workspaces to Git")

    if git_init_strategy not in ALLOWED_GIT_INIT_STRATEGIES:
        misc.print_error(
            f"Invalid git_init_strategy '{git_init_strategy}'. Allowed: {', '.join(sorted(ALLOWED_GIT_INIT_STRATEGIES))}"
        )
        exit(1)

    branch_name_trimmed = branch_name.removeprefix("refs/heads/feature/").removeprefix("feature/")
    # Keep refs/heads/ stripped for Fabric branch name, but use original branch for Git provider.
    git_branch = branch_name.removeprefix("refs/heads/")
    target_layers = selected_layers(layers, layers_arg)
    misc.print_info(f"Target layers: {', '.join(target_layers.keys())}", bold=True)
    misc.print_info(f"Branch: {git_branch}; init strategy: {git_init_strategy}", bold=True)

    for layer, layer_definition in target_layers.items():
        workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
        workspace_name_escaped = workspace_name.replace("/", "\\/")
        misc.print_info(f"Reconnecting workspace '{workspace_name}' to Git... ", bold=True, end="")
        if fabcli.run_command(f"exists {workspace_name_escaped}.Workspace").replace("*", "").strip().lower() != "true":
            misc.print_warning(" ⚠ Workspace does not exist. Skipping!")
            continue

        workspace_id = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
        if not workspace_id:
            misc.print_error(" ✖ Could not resolve workspace id!")
            exit(1)

        if connect_and_initialize_workspace(workspace_id, layer_definition, git_branch, git_init_strategy):
            misc.print_success(" ✔")
        else:
            misc.print_error(" ✖ Failed!")
            exit(1)

    misc.print_success(f"Git reconnect completed!", bold=True)
elif action == "grant_access":
    misc.print_header(f"Grant access on feature development workspaces")

    branch_name_trimmed = branch_name.removeprefix("refs/heads/feature/").removeprefix("feature/")
    target_layers = selected_layers(layers, layers_arg)
    misc.print_info(f"Target layers: {', '.join(target_layers.keys())}", bold=True)

    use_feature_json = principal_ids_arg.lower() in ("", "feature_json", "default")
    assignments = []  # list of (role, principal_id)

    if use_feature_json:
        if not permissions:
            misc.print_error("No permissions defined in feature.json and no --principal_ids provided.")
            exit(1)
        for permission, definitions in permissions.items():
            for definition in definitions:
                principal_id = definition.get("id")
                if principal_id:
                    assignments.append((permission.lower(), principal_id))
        misc.print_info("Using principals/roles from feature.json", bold=True)
    else:
        if role_arg not in ALLOWED_ROLES:
            misc.print_error(f"Invalid role '{role_arg}'. Allowed: {', '.join(sorted(ALLOWED_ROLES))}")
            exit(1)
        principal_ids = parse_principal_ids(principal_ids_arg)
        if not principal_ids:
            misc.print_error("Provide --principal_ids (Entra object IDs) or set principal_ids=feature_json.")
            exit(1)
        for principal_id in principal_ids:
            assignments.append((role_arg, principal_id))
        misc.print_info(f"Role: {role_arg}; principals: {', '.join(principal_ids)}", bold=True)

    for layer, layer_definition in target_layers.items():
        workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
        workspace_name_escaped = workspace_name.replace("/", "\\/")
        misc.print_info(f"Granting access on '{workspace_name}'... ", bold=True, end="")
        if fabcli.run_command(f"exists {workspace_name_escaped}.Workspace").replace("*", "").strip().lower() != "true":
            misc.print_warning(" ⚠ Workspace does not exist. Skipping!")
            continue

        for role_name, principal_id in assignments:
            grant_workspace_access(workspace_name_escaped, role_name, principal_id)
        misc.print_success(" ✔")

    misc.print_success(f"Workspace access grant completed!", bold=True)
elif action == "delete":
    misc.print_header(f"Remove feature development workspaces")
    
    branch_name_trimmed = branch_name.removeprefix("refs/heads/feature/").removeprefix("feature/")
    target_layers = selected_layers(layers, layers_arg)
    misc.print_info(f"Target layers: {', '.join(target_layers.keys())}", bold=True)
    
    for layer, layer_definition in target_layers.items():
        workspace_name = feature_name.format(feature_name=branch_name_trimmed, layer_name=layer)
        workspace_name_escaped = workspace_name.replace("/", "\\/")
        misc.print_info(f"Deleting workspace '{workspace_name}'... ", bold=True, end="")
        if fabcli.run_command(f"exists {workspace_name_escaped}.Workspace").replace("*", "").strip().lower() == "true":
            fabcli.run_command(f"rm '{workspace_name_escaped}.Workspace' -f")
            misc.print_success(" ✔")
        else:
            misc.print_warning(f" ⚠ Workspace does not exist. Skipping deletion!")

    misc.print_success(f"Removal of feature development workspaces completed!",bold = True)
else:
    misc.print_error(f"Unknown action '{action}'. Please use 'create', 'update', 'disconnect', 'reconnect', 'grant_access', or 'delete'.")
    exit(1)