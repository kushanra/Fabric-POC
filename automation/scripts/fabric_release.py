#---------------------------------------------------------
# Default values
#---------------------------------------------------------
default_solution_path = ""
# Ship notebooks/pipelines/models/reports/envs by default.
# Do NOT default-include Dataflow/CopyJob — fabric-cicd overwrite breaks Gen2 SPN/pipeline refresh
# (SPNBasedRefreshNotAllowed). Deploy those intentionally and re-validate refresh afterwards.
default_item_types_in_scope = "Notebook,DataPipeline,Lakehouse,SQLDatabase,SemanticModel,Report,Environment"
default_stages_in_scope = "data-stores,ingestion,orchestration,reporting"
default_environment = "tst"
# Environment where "auto" turns on the running-pipeline guard and the post-deploy checks.
guarded_environment = "prd"

#---------------------------------------------------------
# Main script
#
# Two ways to release:
#   full       every item of --item_types in --layers (the original behaviour)
#   selective  only the items named by --bundles / --items; layers follow from the
#              items, and nothing is ever unpublished
#
# Safety steps, in order. Nothing is published until 1-4 pass.
#   1. Resolve the item list; unknown names and Dataflow/CopyJob (without
#      --allow_dataflows) stop the release.
#   2. Selective only: every item the release references must already be in the
#      target environment or be part of the release.
#   3. Stop if a pipeline is running in the target environment (prd by default).
#   4. Record how each semantic model in the release is bound and whether it
#      answers a query today.
#   5. Publish layer by layer; re-apply model connection bindings.
#   6. Refresh and query each published model (prd by default). The release
#      fails if a model that worked before no longer does.
#---------------------------------------------------------
import os, sys, argparse, json
from pathlib import Path
from fabric_cicd import FabricWorkspace, publish_all_items, unpublish_all_orphan_items, change_log_level, append_feature_flag
import modules.fabric_cli_functions as fabcli
import modules.fabric_directlake_binding as directlake_binding
import modules.fabric_release_checks as release_checks
import modules.misc_functions as misc
import modules.release_selection as release_selection
from azure.identity import ClientSecretCredential

# Uncomment to enable debug logging
#change_log_level("DEBUG")

script_dir = os.path.dirname(os.path.abspath(__file__))

# Get arguments 
parser = argparse.ArgumentParser(description="Fabric release arguments")
parser.add_argument("--environment", required=True, default=default_environment, help="Name of environment to release.")
parser.add_argument("--layers", required=False, default=default_stages_in_scope, help="Comma seperated list of layers to deploy. Can also be single layer. Ignored in a selective release (layers follow from the items).")
parser.add_argument("--item_types", required=False, default=default_item_types_in_scope, help="Comma seperated list of item types in scope. Must match Fabric ItemTypes exactly.")
parser.add_argument("--repo_path", required=False, default=default_solution_path, help="Path the the solution repository where items are stored.")
parser.add_argument("--unpublish_items", required=False, default=True, help="Whether to unpublish orphan items that are no longer in the repository. Default is True. Always off in a selective release.")
# --items / --bundles default to environment variables so workflows do not have to pass names with
# spaces, '&' or '*' ("P&L .Report", "nb_poc_gold_ice_*.Notebook") on the command line.
parser.add_argument("--items", required=False, default=os.environ.get("RELEASE_ITEMS", ""), help="Selective release: comma separated item selectors, e.g. 'sm-poc-sample.SemanticModel,nb_poc_gold_*.Notebook,orchestration/*.DataPipeline'. Defaults to the RELEASE_ITEMS environment variable.")
parser.add_argument("--bundles", required=False, default=os.environ.get("RELEASE_BUNDLES", ""), help="Selective release: comma separated bundle names from automation/resources/release/bundles.yml. Defaults to the RELEASE_BUNDLES environment variable.")
parser.add_argument("--release_mode", required=False, default="auto", help="auto (selective when --items/--bundles are given, otherwise full), selective or full.")
parser.add_argument("--allow_dataflows", required=False, default="false", help="Allow Dataflow/CopyJob items to be published. Redeploying them breaks SPN/pipeline refresh; re-validate refresh afterwards.")
parser.add_argument("--post_deploy_checks", required=False, default="auto", help=f"Refresh and query published semantic models after the release: fail, warn, off or auto (fail on {guarded_environment}, off elsewhere).")
parser.add_argument("--block_if_running", required=False, default="auto", help=f"Stop before publishing when a pipeline is running in the target environment: true, false or auto (true on {guarded_environment}).")
parser.add_argument("--bundles_file", required=False, default=os.path.join(script_dir, "../resources/release/bundles.yml"), help="Bundle definitions.")
parser.add_argument("--inventory", required=False, default=os.path.join(script_dir, "../resources/parameters/environment_items.json"), help="Environment inventory written by utils_build_parameter_file.py.")
parser.add_argument("--credentials", required=False, help="Path to a JSON credentials file (e.g. automation/credentials/credentials.json). Overrides env vars for tenant_id, client_id, and client_secret.")
parser.add_argument("--tenant_id", required=False, default=os.environ.get('FAB_TENANT_ID'), help="Azure Active Directory (Microsoft Entra ID) tenant ID used for authenticating with Fabric APIs. Defaults to the TENANT_ID environment variable.")
parser.add_argument("--client_id", required=False, default=os.environ.get('FAB_SPN_CLIENT_ID'), help="Client ID of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_ID environment variable.")
parser.add_argument("--client_secret", required=False, default=os.environ.get('FAB_SPN_CLIENT_SECRET'), help="Client secret of the Azure AD application registered for accessing Fabric APIs. Defaults to the CLIENT_SECRET environment variable.")

args = parser.parse_args()
tenant_id = args.tenant_id
client_id = args.client_id
client_secret = args.client_secret
environment = args.environment
layers_to_deploy = [layers.strip().lower() for layers in args.layers.split(",")]
item_type_list = [item_type.strip() for item_type in args.item_types.split(",") if item_type.strip()]
repo_path = args.repo_path
# --unpublish_items accepts real booleans and CLI/YAML strings ("false", "0", "no").
unpublish_items = str(args.unpublish_items).strip().lower() not in {"false", "0", "no", "n", ""}


def is_true(value) -> bool:
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


summary_lines = []


def write_summary():
    """Append the release summary to the GitHub job summary (when running in Actions)."""
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file and summary_lines:
        with open(summary_file, "a", encoding="utf-8") as handle:
            handle.write("\n".join(summary_lines) + "\n")


def rewrite_notebook_lakehouses(repo_path: str, lakehouses: dict) -> int:
    """Point a notebook's default lakehouse at the target environment lakehouse of the same name."""
    if not repo_path or not lakehouses:
        return 0
    rewritten = 0
    for notebook_file in Path(repo_path).rglob("notebook-content.py"):
        text = notebook_file.read_text(encoding="utf-8")
        marker = "# META "
        lines = text.splitlines()
        start = next((i for i, line in enumerate(lines) if line.startswith(marker + "{")), None)
        if start is None:
            continue
        end = next((i for i in range(start, len(lines)) if lines[i].startswith(marker + "}")), None)
        if end is None:
            continue
        payload = json.loads("\n".join(line[len(marker):] for line in lines[start:end + 1]))
        lakehouse = ((payload.get("dependencies") or {}).get("lakehouse") or {})
        target = lakehouses.get(lakehouse.get("default_lakehouse_name"))
        if not target:
            continue
        if (
            lakehouse.get("default_lakehouse") == target["guid"]
            and lakehouse.get("default_lakehouse_workspace_id") == target["workspace_id"]
        ):
            continue
        old_id = lakehouse.get("default_lakehouse")
        lakehouse["default_lakehouse"] = target["guid"]
        lakehouse["default_lakehouse_workspace_id"] = target["workspace_id"]
        known = lakehouse.get("known_lakehouses") or []
        if not known:
            lakehouse["known_lakehouses"] = [{"id": target["guid"]}]
        else:
            for entry in known:
                if not old_id or entry.get("id") == old_id:
                    entry["id"] = target["guid"]
        rendered = json.dumps(payload, indent=2).splitlines()
        lines[start:end + 1] = [marker + line for line in rendered]
        notebook_file.write_text("\n".join(lines) + ("\n" if text.endswith("\n") else ""), encoding="utf-8")
        rewritten += 1
    return rewritten


def rewrite_cross_workspace_activities(repo_path: str, item_targets: dict) -> int:
    """Set notebook and pipeline activity ids to the target environment item of the same name."""
    if not repo_path or not item_targets:
        return 0
    rewritten = 0
    for pipeline_file in Path(repo_path).rglob("pipeline-content.json"):
        with open(pipeline_file, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
        changed = False
        for activity in (payload.get("properties") or {}).get("activities") or []:
            target = item_targets.get(activity.get("name"))
            activity_type = activity.get("type")
            if not target:
                continue
            if target["id_field"] == "notebookId" and activity_type != "TridentNotebook":
                continue
            if target["id_field"] == "pipelineId" and activity_type != "InvokePipeline":
                continue
            props = activity.setdefault("typeProperties", {})
            if props.get(target["id_field"]) == target["guid"] and props.get("workspaceId") == target["workspace_id"]:
                continue
            props[target["id_field"]] = target["guid"]
            props["workspaceId"] = target["workspace_id"]
            changed = True
            rewritten += 1
        if changed:
            with open(pipeline_file, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, indent=2)
                handle.write("\n")
    return rewritten


def stop_release(message, problems=None):
    """Stop before anything is published."""
    misc.print_error(message, True)
    summary_lines.append(f"## Release to {environment}: stopped, nothing published")
    summary_lines.append("")
    summary_lines.append(message)
    for problem in problems or []:
        misc.print_error(f"  - {problem}")
        summary_lines.append(f"- {problem}")
    write_summary()
    sys.exit(1)


allow_dataflows = is_true(args.allow_dataflows)

checks_mode = str(args.post_deploy_checks).strip().lower()
if checks_mode == "auto":
    checks_mode = "fail" if environment == guarded_environment else "off"
if checks_mode not in {"fail", "warn", "off"}:
    stop_release(f"Unknown --post_deploy_checks value '{args.post_deploy_checks}'. Use auto, fail, warn or off.")

block_if_running = str(args.block_if_running).strip().lower()
block_if_running = (environment == guarded_environment) if block_if_running == "auto" else is_true(block_if_running)

#---------------------------------------------------------
# 1 + 2. What will be released, and is it safe? (no Fabric calls yet)
#---------------------------------------------------------
repo_inventory = release_selection.scan_repository(repo_path or ".")
bundles = release_selection.load_bundles(args.bundles_file)
try:
    release_mode, selection = release_selection.build_selection(
        repo_inventory,
        bundles,
        args.release_mode,
        release_selection.split_tokens(args.bundles),
        release_selection.split_tokens(args.items),
        layers_to_deploy,
        item_type_list,
    )
except ValueError as error:
    stop_release(str(error))
selective = release_mode == "selective"

env_inventory = release_selection.EnvironmentInventory.load(args.inventory)
preflight = release_selection.run_preflight(selection, repo_inventory, environment, env_inventory, allow_guarded=allow_dataflows)

if selective:
    print(release_selection.render_plan(
        environment=environment,
        mode=release_mode,
        selection=selection,
        preflight=preflight,
        membership=release_selection.bundle_membership(repo_inventory, bundles),
        changes=None,
        inventory=repo_inventory,
    ))
    blocking_problems = selection.errors + preflight.errors
else:
    # A full release publishes everything in scope, as it always has. Only the
    # Dataflow/CopyJob guard blocks it; reference problems are reported as warnings.
    blocking_problems = selection.errors + preflight.guarded_errors
    for problem in preflight.errors:
        if problem not in preflight.guarded_errors:
            misc.print_warning(problem)
for warning in preflight.warnings:
    misc.print_warning(warning)

if blocking_problems:
    stop_release(f"The release to {environment} has {len(blocking_problems)} blocking problem(s).", blocking_problems)

if selective:
    layers_to_deploy = selection.layers()
    if unpublish_items:
        misc.print_info("Selective release: orphan unpublish is always off.")
    unpublish_items = False
    # items_to_include is an opt-in feature of fabric-cicd.
    append_feature_flag("enable_experimental_features")
    append_feature_flag("enable_items_to_include")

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

token_credential = ClientSecretCredential(client_id=client_id, client_secret=client_secret, tenant_id=tenant_id)
checks_client = release_checks.ReleaseChecksClient(token_credential)

# Load JSON environment files (main and environment specific) and merge
main_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.json'))
env_json = misc.load_json(os.path.join(os.path.dirname(__file__), f'../resources/environments/infrastructure.{environment}.json'))
env_definition = misc.merge_json(main_json, env_json)

if env_definition:
    misc.print_header(f"Releasing - {environment} ({release_mode})")
    
    solution_name = env_definition.get("name")
    layers = env_definition.get("layers")
    ordered_layers = []

    for layer_name in layers_to_deploy:
        matching_layer_name = next((configured_layer for configured_layer in layers if configured_layer.lower() == layer_name), None)
        if matching_layer_name:
            ordered_layers.append((matching_layer_name, layers[matching_layer_name]))
        elif selective:
            stop_release(f"Layer '{layer_name}' has items in this release but is not configured for {environment}.")

    workspace_ids = {}

    def get_workspace(layer):
        """(workspace name, workspace id) for a configured layer name."""
        workspace_name = solution_name.format(layer=layer, environment=environment)
        if layer not in workspace_ids:
            workspace_name_escaped = workspace_name.replace("/", "\\/")
            workspace_ids[layer] = fabcli.run_command(f"get '{workspace_name_escaped}.Workspace' -q id").strip()
        return workspace_name, workspace_ids[layer]

    #---------------------------------------------------------
    # 3. Is a pipeline running in the target environment?
    #---------------------------------------------------------
    if block_if_running:
        misc.print_subheader(f"Checking for running pipelines in {environment}")
        pipeline_workspaces = {}
        for configured_layer in layers:
            if configured_layer.lower() in {"ingestion", "orchestration"}:
                _name, pipeline_workspace_id = get_workspace(configured_layer)
                if misc.is_guid(pipeline_workspace_id):
                    pipeline_workspaces[configured_layer] = pipeline_workspace_id
        running, unchecked = release_checks.find_running_pipelines(checks_client, pipeline_workspaces)
        for entry in unchecked:
            misc.print_warning(f"Could not check for running jobs: {entry}")
        if running:
            stop_release(
                f"A pipeline is running in {environment}. Releasing now would change code under it and compete for "
                "capacity. Wait for it to finish and run the release again, or override with the workflow input "
                "'ignore_running_pipelines' (--block_if_running false).",
                running,
            )
        if unchecked:
            summary_lines.append(f"- Could not check {len(unchecked)} pipeline(s)/workspace(s) for running jobs; released anyway.")
        else:
            misc.print_success("No pipeline is running.")

    #---------------------------------------------------------
    # 4. State of the semantic models before the release
    #---------------------------------------------------------
    models_in_release = [item for item in selection.items if item.layer == "reporting" and item.type == "SemanticModel"]
    model_layer = next(((name, definition) for name, definition in ordered_layers if name.lower() == "reporting"), None)
    model_states = {}
    model_workspace_id = None
    config_bound_models = set()

    if model_layer and models_in_release:
        _name, model_workspace_id = get_workspace(model_layer[0])
        config_bound_models = {
            binding.get("semantic_model_name") for binding in (model_layer[1].get("directlake_bindings") or [])
        }
        existing_models = {
            item.get("displayName"): item.get("id")
            for item in fabcli.list_all_workspace_items(model_workspace_id)
            if item.get("type") == "SemanticModel"
        }
        misc.print_subheader("Semantic models before the release")
        for model in models_in_release:
            state = {
                "id": existing_models.get(model.name),
                "tables": release_checks.model_tables(model.path),
                "connections": [],
                "probe": None,
            }
            if state["id"]:
                if model.name not in config_bound_models:
                    state["connections"] = directlake_binding.list_semantic_model_connections(model_workspace_id, state["id"])
                if checks_mode != "off":
                    state["probe"] = release_checks.probe_model(checks_client, model_workspace_id, state["id"], state["tables"])
                    if state["probe"].ok:
                        misc.print_info(f"  {model.name}: answers queries")
                    elif state["probe"].checked:
                        misc.print_warning(f"  {model.name}: already failing before this release ({state['probe'].detail})")
                    else:
                        misc.print_warning(f"  {model.name}: could not be queried ({state['probe'].detail})")
            else:
                misc.print_info(f"  {model.name}: not in {environment} yet")
            model_states[model.name] = state

        cannot_check = [
            f"{name}: {state['probe'].detail}" for name, state in model_states.items()
            if state["probe"] is not None and not state["probe"].checked
        ]
        if cannot_check and checks_mode == "fail":
            stop_release(
                "The post-deploy checks cannot run: the release service principal could not query the semantic "
                "model(s) below. Give it access (workspace role on the reporting workspace and the tenant setting "
                "'Dataset Execute Queries REST API'), or run the release with post-deploy checks set to 'warn' "
                "and verify the models by hand.",
                cannot_check,
            )

    #---------------------------------------------------------
    # 5. Publish
    #---------------------------------------------------------
    environment_parameters = {}
    published_layers = []
    remapped_new_items = []
    binding_problems = []
    restored_bindings = 0
    # Cross-workspace notebook and pipeline activities are stored as the object ids of
    # whichever workspace last committed them (often a feature workspace). Git update
    # cannot rebind those. Point each activity at the item of the same name in this
    # environment before the next layer is published.
    item_targets = env_inventory.notebook_and_pipeline_targets(environment) if env_inventory else {}
    lakehouse_targets = env_inventory.lakehouse_targets(environment) if env_inventory else {}

    try:
        for layer, layer_definition in ordered_layers:
            rewritten = rewrite_cross_workspace_activities(repo_path, item_targets)
            if rewritten:
                misc.print_info(
                    f"Pointed {rewritten} pipeline activity reference(s) at {environment} items."
                )
            rebound = rewrite_notebook_lakehouses(repo_path, lakehouse_targets)
            if rebound:
                misc.print_info(
                    f"Pointed {rebound} notebook lakehouse binding(s) at {environment} lakehouses."
                )
            workspace_name, workspace_id = get_workspace(layer)
            layer_items = selection.for_layer(layer)

            misc.print_subheader(f"Running release to workspace {workspace_name}!")

            # Selective: keep every item type in scope so references to items that are
            # already deployed still resolve; items_to_include decides what is published.
            if selective:
                layer_item_types = sorted(set(item_type_list) | {item.type for item in layer_items})
                if not allow_dataflows:
                    layer_item_types = [t for t in layer_item_types if t not in release_selection.GUARDED_ITEM_TYPES]
            else:
                layer_item_types = item_type_list

            target_workspace = FabricWorkspace(
                workspace_id=workspace_id,
                environment=environment,
                repository_directory=os.path.join(repo_path, layer.lower()),
                item_type_in_scope=layer_item_types,
                token_credential=token_credential,
            )

            environment_parameters = {**target_workspace.environment_parameter, **environment_parameters}
            target_workspace.environment_parameter = environment_parameters

            if selective:
                publish_all_items(target_workspace, items_to_include=[item.unique_name for item in layer_items])
            else:
                publish_all_items(target_workspace)
            published_layers.append((layer, workspace_name, [item.unique_name for item in layer_items]))

            # Use `layer` from this loop — `layer_name` is left at the last entry of
            # layers_to_deploy and would skip Direct Lake bind when model is not last.
            if layer.lower() == "reporting":
                published_model_names = {model.name for model in models_in_release}
                configured_bindings = [
                    binding for binding in (layer_definition.get("directlake_bindings") or [])
                    if not selective or binding.get("semantic_model_name") in published_model_names
                ]
                if configured_bindings:
                    directlake_binding.bind_directlake_models_for_workspace(workspace_id, environment, configured_bindings)

                # Models without a configured binding: put back the connection they had before.
                deployed_models = target_workspace.repository_items.get("SemanticModel", {})
                for model_name, state in model_states.items():
                    deployed = deployed_models.get(model_name)
                    state["id"] = (deployed.guid if deployed else None) or state["id"]
                    if model_name in config_bound_models or not state["connections"] or not state["id"]:
                        continue
                    restored, problems = directlake_binding.restore_model_connections(
                        workspace_id, model_name, state["id"], state["connections"]
                    )
                    restored_bindings += restored
                    binding_problems.extend(problems)
                    for problem in problems:
                        misc.print_warning(problem)

            # Support deployment to multiple layers in the same environment by adding the guid mappings
            # to the environment parameter dictionary in deployment order.
            if environment_parameters:
                find_replace = environment_parameters.setdefault("find_replace", [])
                for item_type, items_of_type in target_workspace.repository_items.items():
                    for item_name, item_details in items_of_type.items():
                        if not item_details.guid:
                            continue  # not deployed (selective release): nothing to map to
                        id_field = {"Notebook": "notebookId", "DataPipeline": "pipelineId"}.get(item_type)
                        if id_field:
                            item_targets[item_name] = {
                                "guid": item_details.guid,
                                "workspace_id": workspace_id,
                                "id_field": id_field,
                            }
                        find_replace.append({
                            "find_value": item_details.logical_id,
                            "replace_value": {environment: item_details.guid}
                        })

                        # An item created by this release had no id in the target when parameter.yml was
                        # built, so references to its dev id (reports → model, pipelines → notebooks in
                        # another workspace) have no mapping yet. Add it for the layers that follow.
                        unique_name = f"{item_name}.{item_type}"
                        if (
                            env_inventory
                            and environment != release_selection.SOURCE_ENVIRONMENT
                            and env_inventory.has_environment(environment)
                            and not env_inventory.has_item(environment, layer, unique_name)
                        ):
                            source_id = env_inventory.item_id(release_selection.SOURCE_ENVIRONMENT, layer, unique_name)
                            if source_id and source_id != item_details.guid:
                                find_replace.append({
                                    "find_value": source_id,
                                    "replace_value": {environment: item_details.guid}
                                })
                                remapped_new_items.append(f"{unique_name} ({layer})")

            if unpublish_items:
                unpublish_all_orphan_items(target_workspace)
            else:
                misc.print_subheader(
                    f"Skipping orphan unpublish for {workspace_name} (--unpublish_items=false)"
                )
    except BaseException:
        # Say how far the release got before the error is raised.
        done = ", ".join(layer for layer, _workspace, _items in published_layers) or "none"
        summary_lines.append(f"## Release to {environment}: FAILED while publishing")
        summary_lines.append("")
        summary_lines.append(f"Layers published before the failure: **{done}**. The failing layer may be partly published.")
        write_summary()
        raise

    #---------------------------------------------------------
    # 6. Do the published models still work?
    #---------------------------------------------------------
    check_rows = []
    check_failures = []
    check_warnings = []

    if checks_mode != "off" and model_states and model_workspace_id:
        misc.print_subheader("Checking semantic models after the release")
        for model_name, state in model_states.items():
            if not state["id"]:
                check_warnings.append(f"{model_name}: no item id after publish; not checked.")
                check_rows.append((model_name, "not checked", "no item id after publish"))
                continue
            misc.print_info(f"  {model_name}: refreshing...")
            refresh = release_checks.refresh_model(checks_client, model_workspace_id, state["id"])
            probe = release_checks.probe_model(checks_client, model_workspace_id, state["id"], state["tables"])
            was_failing = state["probe"] is not None and state["probe"].checked and not state["probe"].ok

            details = [f"refresh: {refresh.status}" + (f" ({refresh.detail})" if refresh.detail and not refresh.ok else "")]
            if probe.ok:
                details.append(f"query: ok ({len(state['tables'])} tables)")
            elif probe.checked:
                tables = f"; failing tables: {', '.join(probe.failing_tables)}" if probe.failing_tables else ""
                details.append(f"query: failed ({probe.detail}{tables})")
            else:
                details.append(f"query: could not run ({probe.detail})")
            detail_text = "; ".join(details)

            broken = refresh.failed or (probe.checked and not probe.ok)
            if broken and was_failing:
                result = "failing (was already failing before this release)"
                check_warnings.append(f"{model_name}: {detail_text}. It was already failing before this release.")
                misc.print_warning(f"  {model_name}: still failing. {detail_text}")
            elif broken:
                result = "FAILED"
                check_failures.append(f"{model_name}: {detail_text}")
                misc.print_error(f"  {model_name}: FAILED. {detail_text}")
            elif not probe.checked:
                result = "not verified"
                check_failures.append(f"{model_name}: could not be verified. {detail_text}")
                misc.print_warning(f"  {model_name}: not verified. {detail_text}")
            else:
                result = "ok"
                if not refresh.ok:
                    check_warnings.append(f"{model_name}: answers queries, but {details[0]}.")
                misc.print_success(f"  {model_name}: ok. {detail_text}")
            check_rows.append((model_name, result, detail_text))

    #---------------------------------------------------------
    # Summary
    #---------------------------------------------------------
    release_failed = bool(check_failures) and checks_mode == "fail"
    summary_lines.append(f"## Release to {environment}: {'FAILED post-deploy checks' if release_failed else 'published'}")
    summary_lines.append("")
    summary_lines.append(f"- Mode: **{release_mode}**")
    for layer, workspace_name, unique_names in published_layers:
        if selective:
            summary_lines.append(f"- {workspace_name}: " + ", ".join(f"`{name}`" for name in unique_names))
        else:
            summary_lines.append(f"- {workspace_name}: all {len(unique_names)} items of the types in scope")
    if remapped_new_items:
        summary_lines.append(f"- New in {environment} (references remapped for later layers): " + ", ".join(f"`{name}`" for name in remapped_new_items))
    if restored_bindings:
        summary_lines.append(f"- Connection bindings restored after publish: {restored_bindings}")
    for problem in binding_problems:
        summary_lines.append(f"- Binding problem: {problem}")
    if check_rows:
        summary_lines.extend(["", "### Semantic model checks", "", "| Model | Result | Detail |", "|---|---|---|"])
        for model_name, result, detail_text in check_rows:
            summary_lines.append(f"| `{model_name}` | {result} | {detail_text.replace('|', '/')} |")
    elif model_states and checks_mode == "off":
        summary_lines.extend(["", "Semantic models were published but not checked (post-deploy checks are off)."])
    for warning in check_warnings:
        summary_lines.append(f"- Warning: {warning}")
    if check_failures and not release_failed:
        summary_lines.extend(["", "Model check failures (not failing the release because checks are set to 'warn'):"])
        summary_lines.extend(f"- {failure}" for failure in check_failures)
    if release_failed:
        summary_lines.extend([
            "",
            f"**The items above are already published to {environment}.** The release is marked failed because "
            "these models do not work or could not be verified:",
        ])
        summary_lines.extend(f"- {failure}" for failure in check_failures)
    write_summary()

    for warning in check_warnings + binding_problems:
        misc.print_warning(warning)
    if release_failed:
        misc.print_error(
            f"Release to {environment} published, but {len(check_failures)} semantic model(s) do not work or could "
            "not be verified. See the messages above.",
            True,
        )
        sys.exit(1)
else:
    misc.print_error(f"No environment definition found for environment {environment}! Release of {environment} has been skipped.", True)
