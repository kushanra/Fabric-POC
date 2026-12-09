"""
Bind Direct Lake semantic models to fixed-identity cloud connections (SSO off).

Uses Fabric REST (bindConnection) as fabric-poc-spn so app-only consumers
do not need Curated / semantic model OneLake permissions.
"""

from __future__ import annotations

import json
from typing import Any

import modules.fabric_cli_functions as fabcli
import modules.misc_functions as misc


def _parse_api_json(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        misc.print_error(f"Invalid Fabric API JSON: {raw[:400]}")
        return None
    if parsed.get("status_code") and parsed.get("status_code") != 200:
        misc.print_error(
            f"Fabric API error {parsed.get('status_code')}: {parsed.get('text') or parsed}"
        )
        return None
    text = parsed.get("text")
    if isinstance(text, dict):
        return text
    if isinstance(text, str):
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None
    return parsed if isinstance(parsed, dict) else None


def list_semantic_model_connections(workspace_id: str, semantic_model_id: str) -> list[dict[str, Any]]:
    """
    List data-source references for a semantic model.
    Correct Fabric API: GET .../items/{itemId}/connections (not .../semanticModels/.../connections).
    """
    # Primary: List Item Connections (Core API)
    url = f"workspaces/{workspace_id}/items/{semantic_model_id}/connections"
    raw = fabcli.run_command(f"api -X get {url}")
    body = _parse_api_json(raw)
    if body and body.get("value"):
        return body["value"]

    # Fallback: Power BI datasets datasources (older path some tenants still expose)
    pbi_url = f"groups/{workspace_id}/datasets/{semantic_model_id}/datasources"
    raw_pbi = fabcli.run_command(f"api -A powerbi -X get {pbi_url}")
    body_pbi = _parse_api_json(raw_pbi)
    if not body_pbi:
        return []
    refs = []
    for ds in body_pbi.get("value") or []:
        details = ds.get("connectionDetails") or {}
        # Normalize to Fabric List Item Connections shape
        path = details.get("path") or details.get("server") or details.get("url")
        if details.get("database") and path and ";" not in str(path):
            path = f"{path};{details.get('database')}"
        refs.append(
            {
                "connectivityType": "Automatic",
                "connectionDetails": {
                    "type": ds.get("datasourceType") or details.get("kind") or "AzureDataLakeStorage",
                    "path": path,
                },
            }
        )
    return refs


def _api_call_ok(raw: str | None) -> bool:
    """True when Fabric/Power BI CLI JSON indicates success (incl. empty 200 bodies)."""
    if not raw:
        return False
    if "error" in raw.lower() and "errorCode" in raw:
        return False
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return "error" not in raw.lower()
    status = parsed.get("status_code")
    if status is not None and status not in (200, 201, 202, 204):
        return False
    text = parsed.get("text")
    if isinstance(text, dict) and text.get("errorCode"):
        return False
    if isinstance(text, str) and "errorCode" in text:
        return False
    return True


def take_over_semantic_model(workspace_id: str, semantic_model_id: str, model_name: str = "") -> bool:
    """
    Make the authenticated principal (SPN) the semantic model owner.

    bindConnection requires model ownership. Humans who Take over in the UI steal
    ownership from the SPN; call this before bind so automation can rebind.
    """
    label = model_name or semantic_model_id
    url = f"groups/{workspace_id}/datasets/{semantic_model_id}/Default.TakeOver"
    raw = fabcli.run_command(f"api -A powerbi -X post {url}")
    if _api_call_ok(raw):
        misc.print_success(f"Take over succeeded for {label} (owner is now the calling SPN).")
        return True
    misc.print_error(f"Take over failed for {label}: {raw[:500] if raw else '(empty)'}")
    return False


def bind_semantic_model_connection(
    workspace_id: str,
    semantic_model_id: str,
    connection_id: str,
    connectivity_type: str,
    connection_details: dict[str, Any],
) -> bool:
    payload = {
        "connectionBinding": {
            "id": connection_id,
            "connectivityType": connectivity_type,
            "connectionDetails": connection_details,
        }
    }
    url = f"workspaces/{workspace_id}/semanticModels/{semantic_model_id}/bindConnection"
    raw = fabcli.run_command(f"api -X post {url} -i {json.dumps(payload)}")
    body = _parse_api_json(raw)
    if body is None and raw and "error" not in raw.lower():
        misc.print_success("bindConnection request submitted.")
        return True
    if body is not None:
        misc.print_success("bindConnection succeeded.")
        return True
    misc.print_error(f"bindConnection failed: {raw[:500] if raw else '(empty)'}")
    return False


def resolve_connection_id(connection_name: str, connection_id: str | None = None) -> str | None:
    # Prefer explicit GUID (SPN often cannot list user-created connections by name).
    if connection_id and fabcli.is_guid(connection_id):
        conn = fabcli.get_connection(connection_id)
        if conn and (conn.get("id") or connection_id):
            return conn.get("id") or connection_id
        misc.print_error(
            f"Connection GUID '{connection_id}' not visible to the SPN. "
            "Open the connection → Manage users → add fabric-poc-spn (User), then retry."
        )
        return None

    if connection_name and fabcli.is_guid(connection_name):
        return resolve_connection_id("", connection_name)

    if connection_name:
        conn = fabcli.get_connection(connection_name)
        if conn and conn.get("id"):
            return conn["id"]

    misc.print_error(
        f"Cloud connection '{connection_name or connection_id}' not found for the SPN. "
        "Share the connection with fabric-poc-spn, or pass --connection_id <guid>."
    )
    return None


def bind_directlake_models_for_workspace(
    workspace_id: str,
    environment: str,
    bindings: list[dict[str, Any]],
    *,
    take_over: bool = True,
) -> tuple[int, int, int]:
    """
    Bind configured semantic models to their fixed-identity cloud connections.

    Returns (succeeded, failed, skipped). Models still on OneLake
    (AzureDataLakeStorage) are skipped when the target connection is SQL.
    """
    succeeded = 0
    failed = 0
    skipped = 0
    if not bindings:
        return succeeded, failed, skipped

    items = fabcli.list_all_workspace_items(workspace_id)
    for binding in bindings:
        model_name = binding.get("semantic_model_name")
        if not model_name:
            continue

        connection_name = (binding.get("connection_name") or "").format(environment=environment)
        if not connection_name:
            misc.print_warning(f"Skipping Direct Lake bind for {model_name}: no connection_name.")
            continue

        model_item = next(
            (i for i in items if i.get("displayName") == model_name and i.get("type") == "SemanticModel"),
            None,
        )
        if not model_item:
            misc.print_warning(f"Semantic model '{model_name}' not found in workspace {workspace_id}.")
            failed += 1
            continue

        connection_id = resolve_connection_id(connection_name, binding.get("connection_id"))
        if not connection_id:
            failed += 1
            continue

        misc.print_subheader(f"Direct Lake bind: {model_name} → {connection_name or connection_id}")
        misc.print_info(f"  Semantic model id: {model_item['id']}")

        if take_over and not take_over_semantic_model(workspace_id, model_item["id"], model_name):
            misc.print_error(
                f"Cannot bind {model_name}: SPN must own the model (Take over failed). "
                "Ensure fabric-poc-spn is Admin/Member on the Model workspace."
            )
            failed += 1
            continue

        datasource_refs = list_semantic_model_connections(workspace_id, model_item["id"])
        if not datasource_refs:
            misc.print_error(
                f"No data source references returned for {model_name}. "
                "Open the model → Settings → Gateway and cloud connections and confirm a data source is listed."
            )
            failed += 1
            continue

        sql_refs = [
            ref
            for ref in datasource_refs
            if ((ref.get("connectionDetails") or {}).get("type") or "").lower() in ("sql", "sqlserver")
        ]
        adls_refs = [
            ref
            for ref in datasource_refs
            if "datalake" in ((ref.get("connectionDetails") or {}).get("type") or "").lower()
        ]
        if adls_refs and not sql_refs:
            misc.print_warning(
                f"Skipping {model_name}: still Direct Lake on OneLake (AzureDataLakeStorage). "
                "Redeploy the SQL Direct Lake model definition before binding SQL-SERVER-PRD / sm-*-sql-fixed."
            )
            skipped += 1
            continue

        refs_to_bind = sql_refs or datasource_refs
        for ref in refs_to_bind:
            details = ref.get("connectionDetails") or {}
            # Keep type/path EXACTLY as returned by List Item Connections.
            conn_type = "ShareableCloud"
            path = details.get("path") or "(unknown path)"
            misc.print_info(
                f"  Binding data source: type={details.get('type')} "
                f"path={path} (was connectivityType={ref.get('connectivityType')})"
            )
            if not details.get("type") or not details.get("path"):
                misc.print_error(f"  Incomplete connectionDetails on reference: {ref}")
                failed += 1
                continue
            ok = bind_semantic_model_connection(
                workspace_id,
                model_item["id"],
                connection_id,
                conn_type,
                {"type": details["type"], "path": details["path"]},
            )
            if ok:
                succeeded += 1
            else:
                failed += 1
                misc.print_error(f"Failed to bind {model_name} for path {path}.")
                misc.print_warning(
                    "If bind fails with path mismatch: recreate the cloud connection using the "
                    "exact Server + Database GUID from the model Gateway and cloud connections page "
                    "(Database must be the SQL endpoint GUID, not the lakehouse display name)."
                )

    return succeeded, failed, skipped


def bind_from_layer_definition(
    workspace_id: str,
    environment: str,
    layer_definition: dict[str, Any],
    *,
    take_over: bool = True,
) -> tuple[int, int, int]:
    bindings = layer_definition.get("directlake_bindings") or []
    return bind_directlake_models_for_workspace(
        workspace_id, environment, bindings, take_over=take_over
    )


def snapshot_model_connections(workspace_id: str, model_ids: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
    """
    Record each model's data-source bindings before it is republished.

    Republishing a semantic model definition can leave it on a different
    connection than before (seen in the prd releases of 9-10 Nov 2026, when
    sm-icev2 lost its fixed-identity binding). Models without an entry in
    ``directlake_bindings`` have nothing to put the binding back, so we
    remember it here and re-apply it with ``restore_model_connections``.
    """
    snapshot: dict[str, list[dict[str, Any]]] = {}
    for model_name, model_id in model_ids.items():
        if model_id:
            snapshot[model_name] = list_semantic_model_connections(workspace_id, model_id)
    return snapshot


def restore_model_connections(
    workspace_id: str,
    model_name: str,
    model_id: str,
    before: list[dict[str, Any]],
) -> tuple[int, list[str]]:
    """
    Re-apply the connection bindings a model had before it was republished.

    Returns (number of bindings restored, problems). A binding is only restored
    when it pointed at a specific connection before and no longer does.
    """
    problems: list[str] = []
    pinned = [ref for ref in before if ref.get("id") and ref.get("connectivityType") != "Automatic"]
    if not pinned:
        return 0, problems

    after = list_semantic_model_connections(workspace_id, model_id)
    if not after:
        return 0, [f"{model_name}: no data sources listed after publish; could not restore {len(pinned)} connection binding(s)."]

    def details_key(ref: dict[str, Any]) -> tuple[Any, Any]:
        details = ref.get("connectionDetails") or {}
        return (details.get("type"), details.get("path"))

    restored = 0
    for old in pinned:
        current = next((ref for ref in after if details_key(ref) == details_key(old)), None)
        if current is None and len(after) == 1 and len(pinned) == 1:
            current = after[0]  # the path changed (e.g. remapped lakehouse) but there is only one data source
        if current is None:
            problems.append(
                f"{model_name}: data source {details_key(old)[1]} was bound to connection {old.get('id')} before the "
                "release and is no longer listed; rebind it manually."
            )
            continue
        if current.get("id") == old.get("id") and current.get("connectivityType") == old.get("connectivityType"):
            continue  # binding survived the publish

        details = current.get("connectionDetails") or {}
        if not details.get("type") or not details.get("path"):
            problems.append(f"{model_name}: incomplete data source details after publish: {current}")
            continue
        misc.print_info(
            f"  Restoring binding for {model_name}: {details.get('path')} → connection {old.get('id')} "
            f"({old.get('connectivityType')})"
        )
        if not take_over_semantic_model(workspace_id, model_id, model_name):
            problems.append(f"{model_name}: Take over failed; could not restore connection {old.get('id')}.")
            continue
        if bind_semantic_model_connection(
            workspace_id,
            model_id,
            old["id"],
            old.get("connectivityType") or "ShareableCloud",
            {"type": details["type"], "path": details["path"]},
        ):
            restored += 1
        else:
            problems.append(f"{model_name}: failed to rebind {details.get('path')} to connection {old.get('id')}.")
    return restored, problems
