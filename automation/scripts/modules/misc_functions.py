import json, os, uuid
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

yaml = YAML()
yaml.indent(mapping=4, sequence=4, offset=2)
yaml.width = 4096


def as_yaml_string(value):
    if isinstance(value, str):
        return DoubleQuotedScalarString(value)
    return value

# Color codes
cdefault = '\033[0m'
cdefault_bold = '\033[1m'
cred = '\033[91m'
cred_bold = '\033[1;91m'
cyellow = '\033[33m'
cyellow_bold = '\033[1;33m'
cgreen = '\033[32m'
cgreen_bold = '\033[1;32m'
cblue_bold = '\033[1;34m'


def print_error(value, bold:bool = False):
    if bold:
        print(f"{cred_bold}{value}{cdefault}")
    else:
        print(f"{cred}{value}{cdefault}")


def print_warning(value, bold:bool = False):
    if bold:
        print(f"{cyellow_bold}{value}{cdefault}")
    else:
        print(f"{cyellow}{value}{cdefault}")


def print_success(value, bold:bool = False):
    if bold:
        print(f"{cgreen_bold}{value}{cdefault}")
    else:
        print(f"{cgreen}{value}{cdefault}")

def print_info(value:str = "", bold:bool = False, end:str = "\n"):
    if bold:
        print(f"{cdefault_bold}{value}{cdefault}", end=end)
    else:
        print(f"{value}", end=end)
        
def print_header(value):
    print("")
    print(f"{cblue_bold}#################################################################################################################################{cdefault}")
    print(f"{cblue_bold}# {value.center(125)} #{cdefault}")
    print(f"{cblue_bold}#################################################################################################################################{cdefault}")
    

def print_subheader(value):
    print("")
    print(f"{cyellow_bold}##################################################################################################################{cdefault}")
    print(f"{cyellow_bold}# {value.center(110)} #{cdefault}")
    print(f"{cyellow_bold}##################################################################################################################{cdefault}")
    

def flatten_dict(d, parent_key=''):
    items = []
    for k, v in d.items():
        full_key = f"{parent_key}.{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, full_key))
        else:
            items.append((full_key, v))
    return items

def load_json(file_path):
    if os.path.exists(file_path):
        with open(file_path, 'r') as file:
            return json.load(file)
    else:
        print(f"Json file not found: {file_path}")

def is_guid(value: str) -> bool:
    try:
        uuid_obj = uuid.UUID(value)
        return str(uuid_obj) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False

def get_private_endpoint_resource_type(private_link_resource_id):
    """
    Determines the resource type associated with a given private link resource ID.

    Args:
        private_link_resource_id (str): The Azure Resource ID for the private link resource.

    Returns:
        str or None: The resource type associated with the private link resource ID. Possible values include:
            - "vault" for Key Vault
            - "sqlServer" for SQL Server
            - "blob" for Blob storage
            - "databricks_ui_api" for Databricks
            - "SQL" for DocumentDB
            - "cluster" for Kusto clusters
            - "Sql" for Synapse workspaces
            - "sites" for Web Apps
            - "namespace" for Event Hubs
            - "iotHub" for IoT Hubs
            - "account" for Purview accounts
            - "amlworkspace" for Machine Learning workspaces
            - None if the resource type cannot be determined.
    """
    match private_link_resource_id:
        case _ if "Microsoft.KeyVault" in private_link_resource_id:
            return "vault"
        case _ if "Microsoft.Sql" in private_link_resource_id:
            return "sqlServer"
        case _ if "Microsoft.Storage/storageAccounts" in private_link_resource_id:
            return "blob"
        case _ if "Microsoft.Databricks" in private_link_resource_id:
            return "databricks_ui_api"
        case _ if "Microsoft.DocumentDB" in private_link_resource_id:
            return "SQL"
        case _ if "Microsoft.Kusto/clusters" in private_link_resource_id:
            return "cluster"
        case _ if "Microsoft.Synapse/workspaces" in private_link_resource_id:
            return "Sql"
        case _ if "Microsoft.Web/sites" in private_link_resource_id:
            return "sites"
        case _ if "Microsoft.EventHub/namespaces" in private_link_resource_id:
            return "namespace"
        case _ if "Microsoft.Devices/IotHubs" in private_link_resource_id:
            return "iotHub"
        case _ if "Microsoft.Purview/accounts" in private_link_resource_id:
            return "account"
        case _ if "Microsoft.MachineLearningServices/workspaces" in private_link_resource_id:
            return "amlworkspace"
        case _:
            return None

def merge_json(parent, child, inherited_merge_type=1):
    """Recursively merge child JSON into parent, respecting 'merge_type' at all levels."""

    if not isinstance(parent, dict) or not isinstance(child, dict):
        return parent if inherited_merge_type == 0 else child  # Respect override type 0

    merged = parent.copy()  # Start with parent values

    # Get the merge type for this level, inherited if not set
    current_merge_type = child.get("merge_type", inherited_merge_type)

    for key, child_value in child.items():
        if key == "merge_type":
            continue  # Skip processing merge_type itself as an attribute

        parent_value = parent.get(key)

        if isinstance(parent_value, dict) and isinstance(child_value, dict):
            # Recursively merge dictionaries, ensuring the correct merge_type is used at all levels
            merged[key] = merge_json(parent_value, child_value, current_merge_type)

        elif isinstance(parent_value, list) and isinstance(child_value, list):
            if current_merge_type == 0:
                merged[key] = parent_value  # Keep parent list (No Override)
            elif current_merge_type == 2:
                # Ensure uniqueness in the list (works for objects, strings, numbers, etc.)
                merged[key] = list({json.dumps(item, sort_keys=True): item for item in parent_value + child_value}.values())
            else:
                merged[key] = child_value  # Replace list if merge_type is not 2

        else:
            # Apply merge rules for simple values
            if current_merge_type == 0:
                merged[key] = parent_value  # Keep parent value (No Override)
            else:
                merged[key] = child_value  # Replace with child

    return merged


def load_parameter_yaml(yml_path: str):
    if not os.path.isfile(yml_path):
        with open(yml_path, "w") as f:
            f.write("find_replace:\n")

    with open(yml_path, "r") as f:
        data = yaml.load(f) or CommentedMap()

    if not isinstance(data, dict):
        data = CommentedMap()

    return data


def save_parameter_yaml(yml_path: str, data):
    with open(yml_path, "w") as f:
        yaml.dump(data, f)


def ensure_parameter_entries(data, section_name: str):
    if section_name not in data or not isinstance(data[section_name], list):
        data[section_name] = CommentedSeq()

    entries: CommentedSeq = data[section_name]
    entries[:] = [entry for entry in entries if entry is not None]
    return entries


def remove_empty_replacements(yml_path: str):
    data = load_parameter_yaml(yml_path)

    for section_name in ("find_replace", "key_value_replace"):
        entries: CommentedSeq = ensure_parameter_entries(data, section_name)
        cleaned = []
        for entry in entries:
            if not entry:
                continue
            replace_value = entry.get("replace_value")
            if not replace_value or len(replace_value) == 0:
                continue
            # fabric-cicd rejects find_replace rows with a missing/blank find_value
            # (can happen when Metadata SQL connectionString lookup times out).
            if section_name == "find_replace":
                find_value = entry.get("find_value")
                if find_value is None or (
                    isinstance(find_value, str) and not str(find_value).strip()
                ):
                    print(
                        "⚠️ Dropping find_replace entry with empty find_value "
                        f"(comment/keys={list(replace_value.keys())})"
                    )
                    continue
            cleaned.append(entry)
        entries[:] = cleaned

    save_parameter_yaml(yml_path, data)

def manage_find_replace(
    yml_path: str,
    action: str,
    find_value: str,
    replace_value: dict = None,
    comment: str = None,
    print_operations: bool = False
):
    data = load_parameter_yaml(yml_path)
    entries: CommentedSeq = ensure_parameter_entries(data, "find_replace")

    def find_index(value):
        for idx, entry in enumerate(entries):
            if entry and entry.get('find_value') == value:
                return idx
        return None

    idx = find_index(find_value)

    if action == 'delete':
        if idx is not None:
            del entries[idx]
            print(f"✅ Deleted entry with find_value: {find_value}") if print_operations is True else None
        else:
            print(f"⚠️ No entry found to delete for find_value: {find_value}") if print_operations is True else None
    elif action == 'upsert':
        new_entry = CommentedMap()
        new_entry['find_value'] = find_value
        if comment:
            new_entry.yaml_add_eol_comment(comment, key='find_value')
        rv_map = CommentedMap()
        if replace_value:
            for k, v in replace_value.items():
                rv_map[k] = v
        new_entry['replace_value'] = rv_map

        if idx is not None:
            entries[idx] = new_entry
            print(f"🔁 Updated existing entry for find_value: {find_value}") if print_operations is True else None
        else:
            entries.append(new_entry)
            print(f"➕ Added new entry for find_value: {find_value}") if print_operations is True else None
    else:
        raise ValueError("Action must be 'upsert' or 'delete'")

    save_parameter_yaml(yml_path, data)


def manage_key_value_replace(
    yml_path: str,
    action: str,
    find_key: str,
    replace_value: dict = None,
    item_type: str = None,
    item_name=None,
    file_path: str = None,
    comment: str = None,
    print_operations: bool = False
):
    data = load_parameter_yaml(yml_path)
    entries: CommentedSeq = ensure_parameter_entries(data, "key_value_replace")

    def find_index():
        for idx, entry in enumerate(entries):
            if not entry:
                continue
            if entry.get("find_key") != find_key:
                continue
            if entry.get("item_type") != item_type:
                continue
            if entry.get("item_name") != item_name:
                continue
            if entry.get("file_path") != file_path:
                continue
            return idx
        return None

    idx = find_index()

    if action == "delete":
        if idx is not None:
            del entries[idx]
            print(f"✅ Deleted key_value_replace entry with find_key: {find_key}") if print_operations is True else None
        else:
            print(f"⚠️ No key_value_replace entry found to delete for find_key: {find_key}") if print_operations is True else None
    elif action == "upsert":
        new_entry = CommentedMap()
        new_entry["find_key"] = as_yaml_string(find_key)
        if comment:
            new_entry.yaml_add_eol_comment(comment, key="find_key")

        rv_map = CommentedMap()
        if replace_value:
            for k, v in replace_value.items():
                rv_map[k] = as_yaml_string(v)
        new_entry["replace_value"] = rv_map

        if item_type:
            new_entry["item_type"] = item_type
        if item_name is not None:
            new_entry["item_name"] = item_name
        if file_path:
            new_entry["file_path"] = file_path

        if idx is not None:
            entries[idx] = new_entry
            print(f"🔁 Updated existing key_value_replace entry for find_key: {find_key}") if print_operations is True else None
        else:
            entries.append(new_entry)
            print(f"➕ Added new key_value_replace entry for find_key: {find_key}") if print_operations is True else None
    else:
        raise ValueError("Action must be 'upsert' or 'delete'")

    save_parameter_yaml(yml_path, data)

def find_item(data, layer_name, unique_name, aliases=None):
    # Find the layer object in the layers list where name matches layer_name.
    # Optional aliases remap source unique_name → target unique_name when an
    # environment uses different display names (without changing DEV source).
    layers = data["layers"]
    layer = next((l for l in layers if l.get("name") == layer_name), None)
    if not layer:
        return None

    lookup_name = unique_name
    if aliases:
        lookup_name = aliases.get(unique_name, unique_name)

    for item in layer.get("items", []):
        if item.get("unique_name") == lookup_name:
            return item

    return None  # Not found


def find_layer(all_environments, environment_name, layer_name):
    environment = next((env for env in all_environments.get("environments", []) if env.get("name") == environment_name), None)
    if not environment:
        return None

    return next((layer for layer in environment.get("layers", []) if layer.get("name") == layer_name), None)


def resolve_workspace_name(all_environments, environment_name, reference):
    workspace_name_overrides = reference.get("target_workspace_name_overrides") or {}
    if workspace_name_overrides.get(environment_name):
        return workspace_name_overrides.get(environment_name)

    target_layer = reference.get("target_layer")
    if not target_layer:
        return None

    target_layer_definition = find_layer(all_environments, environment_name, target_layer)
    if not target_layer_definition:
        return None

    return target_layer_definition.get("workspace_name")


def add_cross_workspace_key_value_rules(yaml_file, all_environments, cross_workspace_references):
    if not cross_workspace_references:
        return

    for reference in cross_workspace_references:
        source_item_type = reference.get("source_item_type", "DataPipeline")
        source_item_name = reference.get("source_item_name")
        activity_name = reference.get("activity_name")
        target_item_type = reference.get("target_item_type", "Notebook")
        target_item_name = reference.get("target_item_name")
        source_workspace_key = reference.get("source_workspace_key", "workspaceId")
        source_item_id_key = reference.get("source_item_id_key", "notebookId")

        if not source_item_name or not activity_name or not target_item_name:
            print_warning(f"Skipping invalid cross-workspace reference entry: {reference}")
            continue

        workspace_replace_value = {}
        item_replace_value = {}

        for environment in all_environments.get("environments", []):
            environment_name = environment.get("name")
            workspace_name = resolve_workspace_name(all_environments, environment_name, reference)

            if not workspace_name:
                print_warning(
                    f"Skipping {source_item_name}.{activity_name} for {environment_name}: "
                    f"unable to resolve target workspace name."
                )
                continue

            workspace_replace_value[environment_name] = f"$workspace.{workspace_name}"
            item_replace_value[environment_name] = (
                f"$workspace.{workspace_name}.$items.{target_item_type}.{target_item_name}.$id"
            )

        workspace_find_key = f'$.properties.activities[?(@.name=="{activity_name}")].typeProperties.{source_workspace_key}'
        item_find_key = f'$.properties.activities[?(@.name=="{activity_name}")].typeProperties.{source_item_id_key}'

        if workspace_replace_value:
            manage_key_value_replace(
                yml_path=yaml_file,
                action="upsert",
                find_key=workspace_find_key,
                replace_value=workspace_replace_value,
                item_type=source_item_type,
                item_name=source_item_name,
                comment=f"Cross-workspace reference - {source_item_name}.{activity_name} workspace",
            )
            print(f"Added key replacement for {source_item_name}.{activity_name} workspace")

        if item_replace_value:
            manage_key_value_replace(
                yml_path=yaml_file,
                action="upsert",
                find_key=item_find_key,
                replace_value=item_replace_value,
                item_type=source_item_type,
                item_name=source_item_name,
                comment=f"Cross-workspace reference - {source_item_name}.{activity_name} item",
            )
            print(f"Added key replacement for {source_item_name}.{activity_name} item")

def build_parameter_yml(yaml_file, all_environments, cross_workspace_references=None):
    """
    Creates and returns a dictionary structure for a YAML file.

    Args:
        all_environments (dict): Dict of all environments and their properties to be used for deriving the parameter yml file.

    Returns:
        dict: The parameter dictionary with predefined sections ('find_replace' and 'spark_pool') and their mapped items
    """
    
    # Use dev as primary
    primary_env = "dev"

    item_props_in_scope = {
        "id": {"comment": "Item Guids"},
        "connectionId": {"comment": "Connection Guids"},
        "sqlEndpointId": {"comment": "SQL Endpoint Guids"},
        "serverFqdn": {"comment": "Fabric SQL Database addresses"},
        "databaseName": {"comment": "Fabric SQL Database names"},
        "connectionString": {"comment": "Fabric SQL Endpoint connection strings"},    
    }

    # Find the environment dict where name == primary_env
    primary_env_obj = next(env for env in all_environments["environments"] if env["name"] == primary_env)
    primary_layers = primary_env_obj["layers"]
 
    for layer in primary_layers: 
        primary_id = layer.get("workspace_id")
        layer_name = layer.get("name")

        # Map workspaces across environments
        replace_value = {}
        for env in all_environments.get("environments"):
            if env.get("name") == primary_env:
                continue  # Skip primary environment

            # Find the layer object where name == layer_name
            env_layer = next((l for l in env.get("layers", []) if l.get("name") == layer_name), None)

            if env_layer:
                replace_value[env.get("name")] = env_layer["workspace_id"]
                
        if replace_value:
            manage_find_replace(
                yml_path = yaml_file,
                action = "upsert",
                find_value = primary_id,
                replace_value = replace_value,
                comment = f"Workspace - {layer_name}"
            )

            print(f"Added replacement value for Workspace - {layer_name}")
    
        if layer.get("items"):
            for item in layer.get("items"):
                unique_name = item.get("unique_name")

                for item_prop_name, item_props in item_props_in_scope.items():
                    replace_value = {}
                    item.get(item_prop_name)
                    for env in all_environments.get("environments"):
                        if env.get("name") == primary_env:
                            continue # Skip primary environment
                        
                        env_item = find_item(
                            env,
                            layer_name,
                            unique_name,
                            aliases=env.get("item_name_aliases"),
                        )
                        
                        if (env_item):
                            if env_item.get(item_prop_name):
                                replace_value[env.get("name")] = env_item.get(item_prop_name)
                                alias = (env.get("item_name_aliases") or {}).get(unique_name)
                                if alias and alias != unique_name:
                                    print(
                                        f"  alias {env.get('name')}: {unique_name} → {alias}"
                                    )

                    primary_find_value = item.get(item_prop_name)
                    if replace_value and primary_find_value:
                        item_comment = f"{item.get('type')}: {unique_name} - {item_props.get('comment')}"
                        manage_find_replace(
                            yml_path = yaml_file,
                            action = "upsert",
                            find_value = primary_find_value,
                            replace_value = replace_value,
                            comment = item_comment
                        )

                        print(f"Added replacement value for {item_comment}")
                    elif replace_value and not primary_find_value:
                        print(
                            f"⚠️ Skipping {item.get('type')}: {unique_name} - "
                            f"{item_props.get('comment')} (empty primary {item_prop_name})"
                        )

    add_cross_workspace_key_value_rules(yaml_file, all_environments, cross_workspace_references)

    print(f"Parameter file succesfully created in path {yaml_file}")


def save_json_to_file(data, filepath):
    """
    Save JSON data to a file with indentation and sorted keys.
    
    Args:
        data (dict): The JSON data to write.
        filepath (str): The path to the output file.
    """
    with open(filepath, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4, sort_keys=True, ensure_ascii=False)


def read_json_from_file(filepath):
    """
    Read JSON data from a file.
    
    Args:
        filepath (str): The path to the JSON file to read.
        
    Returns:
        dict: The parsed JSON data.
    """
    with open(filepath, 'r', encoding='utf-8') as f:
        return json.load(f)
    

def load_environments_as_dict(env_file_map):
    """
    Load multiple JSON files into a dictionary keyed by environment name.
    
    Args:
        env_file_map (dict): A mapping of environment name to file path.
    
    Returns:
        dict: A dictionary where each key is the environment name and value is its JSON data.
    """
    all_environments = {}

    for env_name, file_path in env_file_map.items():
        with open(file_path, 'r', encoding='utf-8') as f:
            all_environments[env_name] = json.load(f)

    return all_environments