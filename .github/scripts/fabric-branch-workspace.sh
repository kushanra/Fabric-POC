#!/usr/bin/env bash
# Create, update, or delete the isolated Fabric workspaces for one feature branch.
# feature/<initials>-<issueKey>-<slug> creates data-stores, ingestion, and orchestration.
# feature/reporting/<initials>-<issueKey>-<slug> creates reporting only.
# Shared dev-*, tst-*, and prd-* workspaces are never modified.
# Notebook activities in orchestration pipelines are rewritten before the
# orchestration workspace updates from Git. When the notebook exists in
# dev-ingestion, Git keeps that id so the next feature branch can still sync.
# The branch orchestration workspace is then pointed at the copy in this
# branch's ingestion workspace.
set -euo pipefail

MODE="${1:-}"
BRANCH_NAME="${BRANCH_NAME:-}"
GIT_SHA="${GIT_SHA:-}"
GIT_OWNER="${GIT_OWNER:-}"
GIT_REPO="${GIT_REPO:-}"

for required in FABRIC_TENANT_ID FABRIC_CLIENT_ID FABRIC_CLIENT_SECRET FABRIC_GIT_CONNECTION_ID; do
  if [ -z "${!required:-}" ]; then
    echo "Missing GitHub secret: ${required}" >&2
    exit 1
  fi
done

CAPACITY_ID="$(jq -r '.capacity_id // empty' automation/resources/environments/feature.json)"
if [[ ! "$CAPACITY_ID" =~ ^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$ ]]; then
  echo "automation/resources/environments/feature.json capacity_id must be the capacity GUID." >&2
  exit 1
fi

if [ -z "$BRANCH_NAME" ]; then
  echo "BRANCH_NAME is empty." >&2
  exit 1
fi

if [[ "$BRANCH_NAME" =~ ^feature/reporting/([A-Za-z0-9]+)-([A-Za-z][A-Za-z0-9]*-[0-9]+)-([A-Za-z0-9_]+)$ ]]; then
  ISSUE_KEY="${BASH_REMATCH[2]}"
  mapfile -t LAYERS < <(jq -r '.reporting_branch_layers[]?' automation/resources/environments/feature.json)
elif [[ "$BRANCH_NAME" =~ ^feature/([A-Za-z0-9]+)-([A-Za-z][A-Za-z0-9]*-[0-9]+)-([A-Za-z0-9_]+)$ ]]; then
  ISSUE_KEY="${BASH_REMATCH[2]}"
  mapfile -t LAYERS < <(jq -r '.branch_layers[]?' automation/resources/environments/feature.json)
else
  echo "Branch '${BRANCH_NAME}' does not match feature/<initials>-<issueKey>-<slug> or feature/reporting/<initials>-<issueKey>-<slug>." >&2
  exit 1
fi

if [ "${#LAYERS[@]}" -eq 0 ]; then
  echo "No feature layers configured for ${BRANCH_NAME}." >&2
  exit 1
fi

token_response="$(curl -sS -X POST \
  "https://login.microsoftonline.com/${FABRIC_TENANT_ID}/oauth2/v2.0/token" \
  -H "Content-Type: application/x-www-form-urlencoded" \
  --data-urlencode "client_id=${FABRIC_CLIENT_ID}" \
  --data-urlencode "client_secret=${FABRIC_CLIENT_SECRET}" \
  --data-urlencode "scope=https://api.fabric.microsoft.com/.default" \
  --data-urlencode "grant_type=client_credentials")"
TOKEN="$(echo "$token_response" | jq -r '.access_token // empty')"
if [ -z "$TOKEN" ]; then
  echo "Fabric login failed. Check FABRIC_TENANT_ID, FABRIC_CLIENT_ID, and FABRIC_CLIENT_SECRET." >&2
  echo "$token_response" | jq -r '.error_description // .error // "no error text"' >&2
  exit 1
fi

auth_header=("Authorization: Bearer ${TOKEN}")

caller_oid() {
  local payload pad
  payload="$(printf '%s' "$TOKEN" | cut -d. -f2 | tr '_-' '/+')"
  pad=$(( (4 - ${#payload} % 4) % 4 ))
  if [ "$pad" -gt 0 ]; then
    payload="${payload}$(printf '%*s' "$pad" '' | tr ' ' '=')"
  fi
  printf '%s' "$payload" | base64 -d 2>/dev/null | jq -r '.oid // empty'
}

SP_OID="$(caller_oid)"

find_workspace_id() {
  local url="https://api.fabric.microsoft.com/v1/workspaces"
  local seen=0
  VISIBLE_BRANCHES=""
  while [ -n "$url" ]; do
    local body code id continuation page
    body="$(mktemp)"
    code="$(curl -sS -o "$body" -w "%{http_code}" -H "${auth_header[0]}" "$url")"
    if [ "$code" != "200" ]; then
      echo "Listing workspaces failed with HTTP ${code}." >&2
      cat "$body" >&2
      rm -f "$body"
      return 2
    fi
    page="$(jq -r '.value | length' "$body")"
    seen=$((seen + page))
    VISIBLE_BRANCHES="${VISIBLE_BRANCHES}"$'\n'"$(jq -r '.value[]? | .displayName | select(startswith("branch-"))' "$body")"
    id="$(jq -r --arg name "$DISPLAY_NAME" '[.value[]? | select(.displayName == $name) | .id][0] // empty' "$body")"
    continuation="$(jq -r '.continuationToken // empty' "$body")"
    rm -f "$body"
    if [ -n "$id" ]; then
      echo "$id"
      return 0
    fi
    if [ -z "$continuation" ]; then
      echo "Workspace list returned ${seen} workspaces and did not include ${DISPLAY_NAME}." >&2
      return 1
    fi
    url="https://api.fabric.microsoft.com/v1/workspaces?continuationToken=$(jq -nr --arg c "$continuation" '$c|@uri')"
  done
  return 1
}

wait_for_operation() {
  local status_url="$1"
  local attempt
  for attempt in $(seq 1 30); do
    local op
    op="$(curl -sS -D /tmp/fabric-op-headers -H "${auth_header[0]}" "$status_url")"
    local state
    state="$(echo "$op" | jq -r '.status // empty')"
    case "$state" in
      Succeeded) return 0 ;;
      Failed)
        echo "$op" | jq -r '.error // .' >&2
        return 1
        ;;
    esac
    sleep 5
  done
  echo "Fabric operation did not finish: ${status_url}" >&2
  return 1
}

fabric_post() {
  local url="$1"
  local body="$2"
  local response_file="/tmp/fabric-body.json"
  local http_code
  http_code="$(curl -sS -D /tmp/fabric-headers -o "$response_file" -w "%{http_code}" \
    -X POST "$url" \
    -H "${auth_header[0]}" \
    -H "Content-Type: application/json" \
    -d "$body")"
  if [ "$http_code" = "202" ]; then
    local location
    location="$(grep -i '^location:' /tmp/fabric-headers | awk '{print $2}' | tr -d '\r')"
    wait_for_operation "$location"
    return
  fi
  if [ "$http_code" -ge 200 ] && [ "$http_code" -lt 300 ]; then
    return 0
  fi
  echo "POST ${url} failed with HTTP ${http_code}" >&2
  cat "$response_file" >&2
  return 1
}

prepare_layer() {
  local layer="$1"
  DISPLAY_NAME="branch-${layer}-${ISSUE_KEY}"
  DIRECTORY="$(jq -r --arg layer "$layer" '.layers[$layer].git_directoryName // empty' automation/resources/environments/feature.json)"
  case "$DISPLAY_NAME" in
    branch-ingestion-*|branch-data-stores-*|branch-orchestration-*|branch-reporting-*) ;;
    *)
      echo "Refusing to touch workspace '${DISPLAY_NAME}'." >&2
      exit 1
      ;;
  esac
  if [ -z "$DIRECTORY" ]; then
    echo "feature.json has no git directory for layer ${layer}." >&2
    exit 1
  fi
}

grant_admin() {
  local principal_id="$1"
  local principal_type="$2"
  local role_code
  role_code="$(curl -sS -o /tmp/fabric-body.json -w "%{http_code}" \
    -X POST "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/roleAssignments" \
    -H "${auth_header[0]}" \
    -H "Content-Type: application/json" \
    -d "$(jq -nc --arg id "$principal_id" --arg type "$principal_type" '{principal:{id:$id,type:$type},role:"Admin"}')")"
  if [ "$role_code" -ge 300 ] && [ "$role_code" != "409" ]; then
    echo "Admin role assignment for ${principal_type} ${principal_id} returned HTTP ${role_code}." >&2
    cat /tmp/fabric-body.json >&2
    exit 1
  fi
}

delete_layer() {
  prepare_layer "$1"
  local found status
  set +e
  found="$(find_workspace_id)"
  status=$?
  set -e
  if [ "$status" -eq 2 ]; then
    exit 1
  fi
  if [ "$status" -ne 0 ]; then
    echo "Cannot delete ${DISPLAY_NAME}. The service principal cannot see it, so the previous run reported success without deleting it." >&2
    if [ -n "${VISIBLE_BRANCHES:-}" ]; then
      echo "Feature workspaces visible to the service principal:" >&2
      printf '%s\n' "$VISIBLE_BRANCHES" | sed '/^$/d' | sort -u >&2
    fi
    return 1
  fi
  WORKSPACE_ID="$found"
  local http_code
  http_code="$(curl -sS -D /tmp/fabric-headers -o /tmp/fabric-body.json -w "%{http_code}" \
    -X DELETE "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}" \
    -H "${auth_header[0]}")"
  if [ "$http_code" = "202" ]; then
    local location
    location="$(grep -i '^location:' /tmp/fabric-headers | awk '{print $2}' | tr -d '\r' || true)"
    if [ -n "${location:-}" ]; then
      wait_for_operation "$location"
    fi
    echo "Deleted ${DISPLAY_NAME} (${WORKSPACE_ID})."
    return 0
  fi
  if [ "$http_code" != "200" ] && [ "$http_code" != "204" ]; then
    echo "Delete of ${DISPLAY_NAME} failed with HTTP ${http_code}" >&2
    cat /tmp/fabric-body.json >&2
    exit 1
  fi
  echo "Deleted ${DISPLAY_NAME} (${WORKSPACE_ID})."
}

sync_layer() {
  prepare_layer "$1"
  if ! WORKSPACE_ID="$(find_workspace_id)"; then
    fabric_post "https://api.fabric.microsoft.com/v1/workspaces" \
      "$(jq -nc --arg name "$DISPLAY_NAME" '{displayName:$name}')"
    WORKSPACE_ID="$(find_workspace_id)"
    if [ -z "${WORKSPACE_ID:-}" ]; then
      echo "Created the workspace call but could not find ${DISPLAY_NAME}." >&2
      exit 1
    fi
    echo "Created ${DISPLAY_NAME} (${WORKSPACE_ID})."
  else
    echo "Reusing ${DISPLAY_NAME} (${WORKSPACE_ID})."
  fi

  local admin_id admin_type assign_code status_code connect_body workspace_head
  admin_id="$(jq -r '.generic.permissions.Admin[0].id // empty' automation/resources/environments/feature.json)"
  admin_type="$(jq -r '.generic.permissions.Admin[0].type // "User"' automation/resources/environments/feature.json)"
  if [ -n "$admin_id" ]; then
    grant_admin "$admin_id" "$admin_type"
  fi
  if [ -n "${SP_OID:-}" ]; then
    grant_admin "$SP_OID" "ServicePrincipal"
  fi

  assign_code="$(curl -sS -o /tmp/fabric-body.json -w "%{http_code}" \
    -X POST "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/assignToCapacity" \
    -H "${auth_header[0]}" \
    -H "Content-Type: application/json" \
    -d "$(jq -nc --arg id "$CAPACITY_ID" '{capacityId:$id}')")"
  if [ "$assign_code" -ge 300 ] && [ "$assign_code" != "409" ]; then
    echo "Capacity assignment returned HTTP ${assign_code}. Continuing if the workspace already has a capacity." >&2
    cat /tmp/fabric-body.json >&2
  fi

  status_code="$(curl -sS -o /tmp/fabric-git-status.json -w "%{http_code}" \
    -H "${auth_header[0]}" \
    "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/git/status")"

  if [ "$status_code" != "200" ]; then
    connect_body="$(jq -nc \
      --arg owner "$GIT_OWNER" \
      --arg repo "$GIT_REPO" \
      --arg branch "$BRANCH_NAME" \
      --arg directory "$DIRECTORY" \
      --arg connection "$FABRIC_GIT_CONNECTION_ID" \
      '{
        gitProviderDetails: {
          gitProviderType: "GitHub",
          ownerName: $owner,
          repositoryName: $repo,
          branchName: $branch,
          directoryName: $directory
        },
        myGitCredentials: {
          source: "ConfiguredConnection",
          connectionId: $connection
        }
      }')"
    fabric_post "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/git/connect" "$connect_body"
    fabric_post "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/git/initializeConnection" \
      '{"initializationStrategy":"PreferRemote"}'
    echo "Connected ${DISPLAY_NAME} to ${GIT_OWNER}/${GIT_REPO}@${BRANCH_NAME} (${DIRECTORY})."
    return 0
  fi

  workspace_head="$(jq -r '.workspaceHead // empty' /tmp/fabric-git-status.json)"

  fabric_post "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/git/updateFromGit" \
    "$(jq -nc --arg head "$workspace_head" --arg remote "$GIT_SHA" '{
      workspaceHead: (if $head == "" then null else $head end),
      remoteCommitHash: $remote,
      conflictResolution: {
        conflictResolutionType: "Workspace",
        conflictResolutionPolicy: "PreferRemote"
      },
      options: { allowOverrideItems: true }
    }')"
  echo "Updated ${DISPLAY_NAME} from ${GIT_SHA}."
}

lookup_workspace_id() {
  local saved_name="$DISPLAY_NAME"
  local quiet="${2:-}"
  local id status
  DISPLAY_NAME="$1"
  set +e
  if [ "$quiet" = "quiet" ]; then
    id="$(find_workspace_id 2>/dev/null)"
  else
    id="$(find_workspace_id)"
  fi
  status=$?
  set -e
  DISPLAY_NAME="$saved_name"
  if [ "$status" -ne 0 ]; then
    return "$status"
  fi
  printf '%s\n' "$id"
}

has_layer() {
  local want="$1"
  local layer
  for layer in "${LAYERS[@]}"; do
    if [ "$layer" = "$want" ]; then
      return 0
    fi
  done
  return 1
}

list_item_map() {
  local ws="$1"
  local item_type="$2"
  local url="https://api.fabric.microsoft.com/v1/workspaces/${ws}/items?type=${item_type}"
  local items='[]'
  while [ -n "$url" ]; do
    local body code continuation
    body="$(mktemp)"
    code="$(curl -sS -o "$body" -w "%{http_code}" -H "${auth_header[0]}" "$url")"
    if [ "$code" != "200" ]; then
      echo "Listing ${item_type} items in ${ws} failed with HTTP ${code}." >&2
      cat "$body" >&2
      rm -f "$body"
      return 1
    fi
    items="$(jq -s '.[0] + .[1].value' <(printf '%s' "$items") "$body")"
    continuation="$(jq -r '.continuationToken // empty' "$body")"
    rm -f "$body"
    if [ -z "$continuation" ]; then
      break
    fi
    url="https://api.fabric.microsoft.com/v1/workspaces/${ws}/items?type=${item_type}&continuationToken=$(jq -nr --arg c "$continuation" '$c|@uri')"
  done
  jq -c 'map({key: .displayName, value: .id}) | from_entries' <<<"$items"
}

# Git keeps a resolvable notebook id. Prefer dev-ingestion so a later feature
# branch can update after this branch's workspaces are deleted. A notebook that
# exists only in this branch keeps the branch ingestion id.
rebind_pipeline_document() {
  local mode="$1"
  jq \
    --arg mode "$mode" \
    --arg branch_ws "$BRANCH_INGESTION_ID" \
    --arg dev_ws "${DEV_INGESTION_ID:-}" \
    --argjson branch_nbs "$BRANCH_NOTEBOOKS" \
    --argjson dev_nbs "${DEV_NOTEBOOKS:-{}}" \
    '
    def bind:
      if .type != "TridentNotebook" then .
      elif $mode == "workspace" and ($branch_nbs[.name] != null) then
        .typeProperties.notebookId = $branch_nbs[.name]
        | .typeProperties.workspaceId = $branch_ws
      elif $mode == "git" and ($dev_ws != "") and ($dev_nbs[.name] != null) then
        .typeProperties.notebookId = $dev_nbs[.name]
        | .typeProperties.workspaceId = $dev_ws
      elif $mode == "git" and ($branch_nbs[.name] != null) then
        .typeProperties.notebookId = $branch_nbs[.name]
        | .typeProperties.workspaceId = $branch_ws
      else . end;
    .properties.activities |= map(bind)
    '
}

load_notebook_maps() {
  BRANCH_INGESTION_ID="$(lookup_workspace_id "branch-ingestion-${ISSUE_KEY}")"
  BRANCH_NOTEBOOKS="$(list_item_map "$BRANCH_INGESTION_ID" "Notebook")"
  DEV_INGESTION_ID=""
  DEV_NOTEBOOKS="{}"
  local dev_status
  set +e
  DEV_INGESTION_ID="$(lookup_workspace_id "dev-ingestion" quiet)"
  dev_status=$?
  set -e
  if [ "$dev_status" -eq 2 ]; then
    exit 1
  fi
  if [ -n "$DEV_INGESTION_ID" ]; then
    DEV_NOTEBOOKS="$(list_item_map "$DEV_INGESTION_ID" "Notebook")"
    echo "dev-ingestion notebooks are available for stable Git ids (${DEV_INGESTION_ID})."
  else
    echo "dev-ingestion is not visible. Git will store this branch's notebook ids."
  fi
}

publish_pipeline_bindings() {
  load_notebook_maps
  local orch_dir changed=0 file before after
  orch_dir="$(jq -r '.layers.orchestration.git_directoryName // empty' automation/resources/environments/feature.json)"
  if [ -z "$orch_dir" ] || [ ! -d "$orch_dir" ]; then
    echo "No orchestration directory to rebind." >&2
    exit 1
  fi
  while IFS= read -r -d '' file; do
    before="$(jq -S -c '.' "$file")"
    after="$(rebind_pipeline_document git <"$file" | jq -S -c '.')"
    if [ "$before" != "$after" ]; then
      rebind_pipeline_document git <"$file" | jq --indent 2 '.' > "${file}.tmp"
      mv "${file}.tmp" "$file"
      echo "Rewrote ${file} so the orchestration workspace can update from Git."
      changed=1
    fi
  done < <(find "$orch_dir" -name pipeline-content.json -print0)

  if [ "$changed" -eq 0 ]; then
    echo "Pipeline notebook ids in Git already resolve."
    return 0
  fi
  if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
    echo "Pipeline files were rewritten. Commit and push them, then run sync again." >&2
    exit 1
  fi
  git add -- "$orch_dir"
  git -c user.name="github-actions[bot]" \
    -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
    commit -m "Retarget pipeline notebooks so the feature workspace can update from Git."
  git push origin "HEAD:${BRANCH_NAME}"
  GIT_SHA="$(git rev-parse HEAD)"
  echo "Pushed notebook binding commit ${GIT_SHA}."
}

patch_orchestration_pipelines() {
  load_notebook_maps
  local orch_id pipelines name item_id definition_url body code payload rewritten updated_body before after
  orch_id="$(lookup_workspace_id "branch-orchestration-${ISSUE_KEY}")"
  pipelines="$(list_item_map "$orch_id" "DataPipeline")"
  while IFS=$'\t' read -r name item_id; do
    [ -n "$item_id" ] || continue
    definition_url="https://api.fabric.microsoft.com/v1/workspaces/${orch_id}/items/${item_id}"
    body="$(mktemp)"
    code="$(curl -sS -o "$body" -w "%{http_code}" \
      -X POST "${definition_url}/getDefinition" \
      -H "${auth_header[0]}" \
      -H "Content-Type: application/json" \
      -d '{}')"
    if [ "$code" != "200" ]; then
      echo "Reading ${name} failed with HTTP ${code}." >&2
      cat "$body" >&2
      rm -f "$body"
      exit 1
    fi
    payload="$(jq -r '.definition.parts[] | select(.path == "pipeline-content.json") | .payload' "$body")"
    if [ -z "$payload" ]; then
      echo "${name} has no pipeline-content.json part." >&2
      rm -f "$body"
      exit 1
    fi
    printf '%s' "$payload" | base64 -d > /tmp/pipeline-binding.json
    before="$(jq -S -c '.' /tmp/pipeline-binding.json)"
    after="$(rebind_pipeline_document workspace < /tmp/pipeline-binding.json | jq -S -c '.')"
    if [ "$before" = "$after" ]; then
      rm -f "$body"
      continue
    fi
    rebind_pipeline_document workspace < /tmp/pipeline-binding.json | jq --indent 2 '.' > /tmp/pipeline-binding-new.json
    rewritten="$(base64 -w0 /tmp/pipeline-binding-new.json)"
    updated_body="$(jq --arg payload "$rewritten" '{definition: .definition | .parts |= map(if .path == "pipeline-content.json" then .payload = $payload else . end)}' "$body")"
    fabric_post "${definition_url}/updateDefinition" "$updated_body"
    echo "Bound ${name} in branch-orchestration-${ISSUE_KEY} to branch-ingestion-${ISSUE_KEY}."
    rm -f "$body"
  done < <(jq -r 'to_entries[] | "\(.key)\t\(.value)"' <<<"$pipelines")
}

if [ "$MODE" = "delete" ]; then
  missing=0
  for layer in "${LAYERS[@]}"; do
    delete_layer "$layer" || missing=1
  done
  exit "$missing"
fi

if [ "$MODE" != "sync" ]; then
  echo "Usage: fabric-branch-workspace.sh sync|delete" >&2
  exit 1
fi

if [ -z "$GIT_SHA" ] || [ -z "$GIT_OWNER" ] || [ -z "$GIT_REPO" ]; then
  echo "GIT_SHA, GIT_OWNER, and GIT_REPO are required for sync." >&2
  exit 1
fi

for layer in "${LAYERS[@]}"; do
  if [ "$layer" = "orchestration" ]; then
    continue
  fi
  sync_layer "$layer"
done

sha_before_binding="$GIT_SHA"
if has_layer orchestration && has_layer ingestion; then
  publish_pipeline_bindings
fi
if [ "$GIT_SHA" != "$sha_before_binding" ]; then
  for layer in "${LAYERS[@]}"; do
    if [ "$layer" = "orchestration" ]; then
      continue
    fi
    sync_layer "$layer"
  done
fi
if has_layer orchestration; then
  sync_layer orchestration
  if has_layer ingestion; then
    patch_orchestration_pipelines
  fi
fi
