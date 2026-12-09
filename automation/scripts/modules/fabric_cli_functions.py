import subprocess, json, time, uuid
from typing import Optional

EXIT_ON_ERROR = False

def is_guid(value: str) -> bool:
    try:
        uuid_obj = uuid.UUID(value)
        return str(uuid_obj) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False

def run_command(command: str, silent: bool = False, timeout: Optional[int] = None) -> str:
    try:
        result = subprocess.run(
            ["fab", "-c", command],
            capture_output=True,
            text=True,
            check=EXIT_ON_ERROR,
            timeout=timeout
        )
        output = result.stdout.strip()

        if result.returncode != 0 and not silent:
            print(f"\n    [CLI warning] Command returned exit code {result.returncode}: fab -c {command}")
            if result.stderr.strip():
                print(f"    [CLI stderr] {result.stderr.strip()}")
            if output:
                print(f"    [CLI stdout] {output[:500]}")

        # Remove lines starting with ! (debug etc.)
        filtered_lines = [line for line in output.splitlines() if not line.strip().startswith("&#x27") and not line.strip().startswith("!")]
        clean_result = "\n".join(filtered_lines)
        return clean_result
    except subprocess.TimeoutExpired as e:
        print(f"\n    [CLI error] Command timed out after {timeout}s: fab -c {command}")
        # Show any CLI output captured before timeout (helps diagnose what Fabric was doing)
        _out = getattr(e, "stdout", None) or getattr(e, "output", None)
        _err = getattr(e, "stderr", None)
        if _out is not None:
            _out = _out.decode("utf-8", errors="replace") if isinstance(_out, bytes) else _out
            if _out.strip():
                print(f"    [CLI stdout before timeout] {_out.strip()[:800]}")
        if _err is not None:
            _err = _err.decode("utf-8", errors="replace") if isinstance(_err, bytes) else _err
            if _err.strip():
                print(f"    [CLI stderr before timeout] {_err.strip()[:800]}")
        print("    [hint] To see the actual operation status: Fabric Admin Portal → Audit logs (Purview), or Capacity metrics app. See docs/SETUP_GUIDE_GITHUB.md § Troubleshooting.")
        raise
    except subprocess.CalledProcessError as e:
        print(f"\n    [CLI error] Command failed: fab -c {command}")
        if e.stderr.strip():
            print(f"    [CLI stderr] {e.stderr.strip()}")
        if e.stdout and e.stdout.strip():
            print(f"    [CLI stdout] {e.stdout.strip()[:500]}")
        if EXIT_ON_ERROR:
            raise
        return e.stderr.strip()


def get_item(item_path: str, retry_count: int = 0, timeout: Optional[int] = 60):
    for attempt in range(retry_count + 1):
        try:
            return json.loads(run_command(f"get {item_path} -q . -f", timeout=timeout))
        except Exception as e:
            if attempt < retry_count:
                time.sleep(2)
            else:
                return None


def get_connection(connection_identifier):
    try:
        if is_guid(connection_identifier):
            connection_url = f"connections/{connection_identifier}"
            response = run_command(f"api -X get {connection_url} ")
            parsed = json.loads(response)
            # fab api wraps payloads as {status_code, text}
            if isinstance(parsed, dict) and "status_code" in parsed:
                if parsed.get("status_code") != 200:
                    print(
                        f"\n    [debug] get_connection('{connection_identifier}'): "
                        f"API status {parsed.get('status_code')}: {parsed.get('text')}"
                    )
                    return None
                text = parsed.get("text")
                if isinstance(text, str):
                    return json.loads(text)
                return text
            return parsed
        else:
            result = run_command(f"get .connections/{connection_identifier}.Connection -q .")
            if not result or not result.strip():
                print(f"\n    [debug] get_connection('{connection_identifier}'): Fabric CLI returned empty response. Connection may not exist.")
                return None
            return json.loads(result)
    except json.JSONDecodeError as e:
        print(f"\n    [debug] get_connection('{connection_identifier}'): Invalid JSON response from Fabric CLI: {e}")
        return None
    except Exception as e:
        print(f"\n    [debug] get_connection('{connection_identifier}'): Unexpected error: {e}")
        return None


def connection_exists(connection_identifier):
    if is_guid(connection_identifier): 
        connection_url = f"connections/{connection_identifier}"
        response = run_command(f"api -X get {connection_url}", silent=True)
        try:
            return json.loads(response).get("status_code", 404) == 200
        except (json.JSONDecodeError, AttributeError):
            return False
    else:
        return run_command(f"exists .connections/{connection_identifier}.Connection", silent=True).replace("*", "").strip().lower() == "true"


def item_exists(item_path, timeout: int = 30):
    path = item_path if item_path.startswith("'") else f"'{item_path}'"
    return True if run_command(f"exists {path}", timeout=timeout).replace("*", "").strip().lower() == "true" else False


def get_git_connection(workspace_id):
    git_url = f"workspaces/{workspace_id}/git/connection"
    
    retry_count = 0
    max_retries = 5
    while retry_count < max_retries:
        response = run_command(f"api -X get {git_url}", silent=True)
        try:
            parsed = json.loads(response)
            text = parsed.get("text") or {}
            git_connectionstate = text.get("gitConnectionState") if isinstance(text, dict) else None

            if git_connectionstate is None:
                print(f"\n    [debug] get_git_connection: Unexpected response structure: {response[:300]}")
                return None
            if git_connectionstate == "NotConnected":
                time.sleep(2)
                retry_count += 1
            else:
                return text
        except (json.JSONDecodeError, AttributeError):
            print(f"\n    [debug] get_git_connection: Invalid response from API: {response[:300] if response else '(empty)'}")
            return None
    
    print(f"\n    [debug] get_git_connection: Workspace {workspace_id} still 'NotConnected' after {max_retries} retries. The connect call may have been rejected by Fabric.")
    print(f"    [hint] Check Fabric Admin Portal → Tenant settings → 'Users can synchronize workspace items with their Git repositories' is enabled.")
    return None


def connect_workspace_to_git(workspace_id, git_settings):
    connect_url = f"workspaces/{workspace_id}/git/connect"
    connect_response = run_command(f"api -X post {connect_url} -i {json.dumps(git_settings)}")
    if connect_response and ("error" in connect_response.lower() or "unauthorized" in connect_response.lower() or "failed" in connect_response.lower()):
        print(f"\n    [debug] connect_workspace_to_git: API response: {connect_response[:400]}")
    git_connection = get_git_connection(workspace_id)
    return git_connection


def disconnect_workspace_from_git(workspace_id):
    """Disconnect a Fabric workspace from Git. Items remain in the workspace.

    Uses POST /workspaces/{id}/git/disconnect (not DELETE on /git/connection).
    """
    disconnect_url = f"workspaces/{workspace_id}/git/disconnect"
    response = run_command(f"api -X post {disconnect_url}")
    try:
        parsed = json.loads(response) if response else {}
    except (json.JSONDecodeError, AttributeError):
        print(f"\n    [debug] disconnect_workspace_from_git: Invalid response: {response[:300] if response else '(empty)'}")
        return False

    status = parsed.get("status_code")
    text = parsed.get("text") or {}
    error_code = text.get("errorCode") if isinstance(text, dict) else None

    # Already disconnected is success for idempotent cleanup flows.
    if error_code == "WorkspaceNotConnectedToGit":
        return True

    if status != 200:
        print(f"\n    [debug] disconnect_workspace_from_git: Unexpected response: {response[:400] if response else '(empty)'}")
        return False

    # Confirm the workspace is actually unlinked (avoids false positives).
    git_url = f"workspaces/{workspace_id}/git/connection"
    verify_raw = run_command(f"api -X get {git_url}", silent=True)
    try:
        verify = json.loads(verify_raw) if verify_raw else {}
        verify_text = verify.get("text") or {}
        state = verify_text.get("gitConnectionState") if isinstance(verify_text, dict) else None
        if state in (None, "NotConnected"):
            return True
        print(f"\n    [debug] disconnect_workspace_from_git: Still connected after disconnect (state={state})")
        return False
    except (json.JSONDecodeError, AttributeError):
        # 200 from disconnect is enough if verify payload is unreadable.
        return True


def initialize_git_connection(workspace_id, initialization_strategy="PreferRemote"):
    initialize_url = f"workspaces/{workspace_id}/git/initializeConnection"
    payload = {"initializationStrategy": initialization_strategy}
    response = run_command(f"api -X post {initialize_url} -i {json.dumps(payload)}")
    try:
        parsed = json.loads(response)
        status = parsed.get("status_code")
        if status == 200:
            return parsed.get("text")
        elif status == 202:
            headers = parsed.get("headers") or {}
            operation_id = headers.get("x-ms-operation-id")
            if operation_id:
                poll_operation_status(operation_id)
            return {}
        elif status == 409:
            error_code = (parsed.get("text") or {}).get("errorCode", "")
            if error_code == "WorkspaceGitConnectionAlreadyInitialized":
                return {"requiredAction": "None"}
            print(f"\n    [debug] initialize_git_connection: 409 conflict: {error_code}")
        else:
            print(f"\n    [debug] initialize_git_connection: Unexpected response: {response[:300]}")
    except (json.JSONDecodeError, AttributeError):
        print(f"\n    [debug] initialize_git_connection: Invalid response: {response[:300] if response else '(empty)'}")
    return None


def get_git_status(workspace_id):
    status_url = f"workspaces/{workspace_id}/git/status"
    response = run_command(f"api -X get {status_url}")
    try:
        parsed = json.loads(response)
        if parsed.get("status_code") == 200:
            return parsed.get("text")
    except (json.JSONDecodeError, AttributeError):
        print(f"\n    [debug] get_git_status: Invalid response: {response[:300] if response else '(empty)'}")
    return None
    

def create_sql_connection(connection_name, server, database, tenant_id, client_id, client_secret):
    run_command(
        f"create .connections/{connection_name}.Connection -P "
        f"privacyLevel=Organizational,connectionDetails.type=SQL,connectionDetails.creationMethod=SQL,"
        f"credentialDetails.connectionEncryption=Encrypted,credentialDetails.type=ServicePrincipal,"
        f"connectionDetails.parameters.server={server},"
        f"connectionDetails.parameters.database={database},"
        f"credentialDetails.tenantId={tenant_id},"
        f"credentialDetails.servicePrincipalClientId={client_id},"
        f"credentialDetails.servicePrincipalSecret={client_secret}")


def create_azuredevops_connection(connection_name, repo_url, tenant_id, client_id, client_secret):
    run_command(
        f"create .connections/{connection_name}.Connection -P "
        f"privacyLevel=Organizational,connectionDetails.type=AzureDevOpsSourceControl,connectionDetails.creationMethod=AzureDevOpsSourceControl.Contents,"
        f"credentialDetails.connectionEncryption=NotEncrypted,credentialDetails.type=ServicePrincipal,"
        f"connectionDetails.parameters.url={repo_url},"
        f"credentialDetails.tenantId={tenant_id},"
        f"credentialDetails.servicePrincipalClientId={client_id},"
        f"credentialDetails.servicePrincipalSecret={client_secret}")
    

def create_github_connection(connection_name, repo_url, github_pat):
    if not github_pat:
        print(f"\n    [error] Cannot create GitHub connection '{connection_name}': GITHUB_PAT / GIT_PAT is not set.")
        print(f"    [hint] Add a GIT_PAT secret in GitHub Actions with a PAT that has 'repo' scope.")
        return
    command = (f"create .connections/{connection_name}.Connection -P "
        f"privacyLevel=Organizational,connectionDetails.type=GitHubSourceControl,connectionDetails.creationMethod=GitHubSourceControl.Contents,"
        f"credentialDetails.connectionEncryption=Encrypted,credentialDetails.type=Key,"
        f"connectionDetails.parameters.url={repo_url},"
        f"credentialDetails.key={github_pat}")
    print(f"\n    [debug] Creating GitHub connection: name='{connection_name}', repo='{repo_url}'")
    result = run_command(command)
    if result:
        print(f"    [debug] Fabric CLI response: {result[:300]}")


def create_fabric_connection(connection_name, connection_type, tenant_id, client_id, client_secret):
    creation_method = None
    
    match connection_type:
        case "FabricSql":
            creation_method = "FabricSql.Contents"
        case "FabricDataPipelines":
            creation_method = "FabricDataPipelines.Actions"
        case "Warehouse":
            creation_method = "Fabric.Warehouse" 

    timestamp_str = str(int(time.time()))
    if creation_method:
        max_retries = 3
        last_error = None
        for attempt in range(1, max_retries + 1):
            try:
                create_result = run_command(
                    f"create .connections/{connection_name}.Connection -P "
                    f"privacyLevel=Organizational,connectionDetails.type={connection_type},connectionDetails.creationMethod={creation_method},"
                    f"connectionDetails.parameters.options={timestamp_str},"
                    f"credentialDetails.connectionEncryption=NotEncrypted,credentialDetails.type=ServicePrincipal,"
                    f"credentialDetails.tenantId={tenant_id},"
                    f"credentialDetails.servicePrincipalClientId={client_id},"
                    f"credentialDetails.servicePrincipalSecret={client_secret}")

                if create_result and ("error" in create_result.lower() or "failed" in create_result.lower() or "denied" in create_result.lower()):
                    raise Exception(f"CLI reported error: {create_result[:300]}")

                fabric_connection = get_connection(connection_name)

                if not fabric_connection:
                    raise Exception("Connection was not found after creation. The Fabric CLI may have rejected the request silently.")

                return fabric_connection

            except Exception as e:
                last_error = e
                if attempt < max_retries:
                    print(f".", end="")
                    time.sleep(5)

        print(f"\n    [error] Failed to create Fabric connection '{connection_name}' (type: {connection_type}) after {max_retries} attempts.")
        print(f"    [error] Last error: {last_error}")
        print(f"    [hint] Verify the service principal has permissions to create connections in Fabric.")
        print(f"    [hint] On trial capacities, some connection types may not be supported.")
        print(f"    [hint] This connection is optional for initial setup. Workspace creation will continue.")
        return None
    else:
        print(f"\n    [error] Connection type '{connection_type}' is not supported. Supported types: FabricSql, FabricDataPipelines, Warehouse.")
        return None


def add_connection_roleassignment(connection_id, identity_id, identity_type, role):
    body = {
        "principal": {
            "id": identity_id,
            "type": identity_type
        },
        "role": role
    }

    response = run_command(f"api -X post connections/{connection_id}/roleAssignments -i {json.dumps(body)}", silent=True)
    try:
        return json.loads(response)
    except (json.JSONDecodeError, AttributeError):
        print(f"\n    [debug] add_connection_roleassignment: Invalid response: {response[:300] if response else '(empty)'}")
        return None


def list_all_workspace_items(workspace_id):
    all_items = []
    continuation_token = None

    if is_guid(workspace_id):
        while True:
            command = f"workspaces/{workspace_id}/items"
            if continuation_token:
                command += f"?continuationToken={continuation_token}"

            response = run_command(f"api -X get {command}")
            try:
                data = json.loads(response)
                text = data.get("text") or {}
                all_items.extend(text.get("value", []))
                continuation_token = data.get("continuationToken")
            except (json.JSONDecodeError, AttributeError):
                print(f"\n    [debug] list_all_workspace_items: Invalid response: {response[:300] if response else '(empty)'}")
                break
            if not continuation_token:
                break

    return all_items


def update_workspace_from_git(workspace_id, remote_commit_hash, workspace_head=None):
    update_url = f"workspaces/{workspace_id}/git/updateFromGit"

    post_data = {
        "remoteCommitHash": remote_commit_hash,
        "conflictResolution": {
            "conflictResolutionType": "Workspace",
            "conflictResolutionPolicy": "PreferRemote"
        },
        "options": {
            "allowOverrideItems": True
        }
    }
    if workspace_head:
        post_data["workspaceHead"] = workspace_head

    raw = run_command(f"api -X post {update_url} -i {json.dumps(post_data)} --show_headers")
    try:
        response = json.loads(raw)
    except (json.JSONDecodeError, AttributeError):
        print(f"\n    [debug] update_workspace_from_git: Invalid response: {raw[:300] if raw else '(empty)'}")
        return None

    if response.get("status_code") == 202:
        headers = response.get("headers") or {}
        operation_id = headers.get("x-ms-operation-id")
        if operation_id:
            poll_operation_status(operation_id)
    else:
        return response.get("text")


def poll_operation_status(operation_id):
    retry_count = 0
    max_retries = 5
    while retry_count < max_retries:
        operation_url = f"operations/{operation_id}"
        raw = run_command(f"api -X get {operation_url}", silent=True)
        try:
            operation_state = json.loads(raw)
            text = operation_state.get("text") or {}
            state_status = text.get("status") if isinstance(text, dict) else None
        except (json.JSONDecodeError, AttributeError):
            print(f"\n    [debug] poll_operation_status: Invalid response: {raw[:300] if raw else '(empty)'}")
            return None

        if state_status in ["NotStarted", "Running"]:
            time.sleep(2)
            retry_count += 1
        elif state_status == "Succeeded":
            return text
        else:
            return None
    
    return None

def generate_connection_string(workspace_name, item_type, database, client_id, client_secret):
    print(f"Generating connection string for {item_type} '{database}' in workspace '{workspace_name}'...")
    workspace_name_escaped = workspace_name.replace("/", "\\/")
    sqldb_item = get_item(f"/{workspace_name_escaped}.Workspace/{database}.{item_type}")
    print(sqldb_item)
    if item_type == "SQLDatabase":
        server = sqldb_item.get('properties').get('serverFqdn')
        database = sqldb_item.get("properties").get("databaseName")
    elif item_type == "Lakehouse":
        server = sqldb_item.get("properties").get('sqlEndpointProperties').get('connectionString')  
    else:
        server = sqldb_item.get('properties').get('connectionString')

    connection_string = (
        f"Server={server};"
        f"Database={database};"
        f"Authentication=Active Directory Service Principal;"
        f"User Id={client_id};"
        f"Password={client_secret};"
        f"Encrypt=True;"
        f"Connection Timeout=60;"
    )

    return connection_string