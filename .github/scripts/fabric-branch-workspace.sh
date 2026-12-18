#!/usr/bin/env bash
# Create, update, or delete the isolated Fabric workspaces for one feature branch.
# feature/<initials>-<issueKey>-<slug> uses branch_layers from feature.json.
# feature/reporting/<initials>-<issueKey>-<slug> uses reporting_branch_layers.
# Shared environment workspaces from infrastructure.json are never modified.
# Git keeps the primary environment's item ids so a merge to main does not point
# that environment at a feature workspace. After each feature workspace updates
# from Git, its items are rebound to the feature workspace named by the binding.
# Those ids are not committed.
# Workspace names come from feature.json and infrastructure.json. Which layer
# references which other layer comes from feature.json bindings. A pipeline
# activity name is not the notebook name: notebookId is mapped by pairing items
# that share a display name.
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

ENV_DIR="automation/resources/environments"
FEATURE_CONFIG="${ENV_DIR}/feature.json"
INFRA_CONFIG="${ENV_DIR}/infrastructure.json"
FEATURE_TEMPLATE="$(jq -r '.feature_name // empty' "$FEATURE_CONFIG")"
SOLUTION_TEMPLATE="$(jq -r '.name // empty' "$INFRA_CONFIG")"
PRIMARY_ENV=""
for env_file in "$ENV_DIR"/infrastructure.*.json; do
  [ -f "$env_file" ] || continue
  if [ "$(jq -r '.generic.is_primary // false' "$env_file")" = "true" ]; then
    PRIMARY_ENV="$(jq -r '.generic.environment_name // empty' "$env_file")"
  fi
done
if [ -z "$FEATURE_TEMPLATE" ] || [ -z "$SOLUTION_TEMPLATE" ] || [ -z "$PRIMARY_ENV" ]; then
  echo "Workspace names need feature.json feature_name, infrastructure.json name, and one infrastructure file with generic.is_primary." >&2
  exit 1
fi
if [ "$(jq -r '.bindings | type' "$FEATURE_CONFIG")" != "array" ]; then
  echo "${FEATURE_CONFIG} must define bindings as an array." >&2
  exit 1
fi
while IFS= read -r configured_layer; do
  [ -n "$configured_layer" ] || continue
  if [ "$(jq -r --arg layer "$configured_layer" '.layers[$layer].git_directoryName // empty' "$FEATURE_CONFIG")" = "" ]; then
    echo "Binding layer '${configured_layer}' has no git directory in feature.json." >&2
    exit 1
  fi
done < <(jq -r '.bindings[] | .from_layer, .to_layer' "$FEATURE_CONFIG")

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
    VISIBLE_BRANCHES="${VISIBLE_BRANCHES}"$'\n'"$(jq -r --argjson names "$FEATURE_WORKSPACE_NAMES" '.value[]? | .displayName | select(. as $name | $names | index($name))' "$body")"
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

render_template() {
  local template="$1"
  local layer="$2"
  local feature="$3"
  local environment="$4"
  local rendered="$template"
  rendered="${rendered//\{layer_name\}/$layer}"
  rendered="${rendered//\{layer\}/$layer}"
  rendered="${rendered//\{feature_name\}/$feature}"
  rendered="${rendered//\{issue_key\}/$feature}"
  rendered="${rendered//\{environment\}/$environment}"
  rendered="${rendered//\{environment_name\}/$environment}"
  if [[ "$rendered" == *"{"* ]]; then
    echo "Workspace name template '${template}' left unresolved placeholders in '${rendered}'." >&2
    exit 1
  fi
  printf '%s' "$rendered"
}

feature_workspace_name() {
  render_template "$FEATURE_TEMPLATE" "$1" "$ISSUE_KEY" ""
}

shared_workspace_name() {
  local layer="$1"
  local environment="${2:-$PRIMARY_ENV}"
  render_template "$SOLUTION_TEMPLATE" "$layer" "" "$environment"
}

prepare_layer() {
  local layer="$1"
  local env_file env_name shared_name
  DISPLAY_NAME="$(feature_workspace_name "$layer")"
  DIRECTORY="$(jq -r --arg layer "$layer" '.layers[$layer].git_directoryName // empty' "$FEATURE_CONFIG")"
  for env_file in "$ENV_DIR"/infrastructure.*.json; do
    [ -f "$env_file" ] || continue
    env_name="$(jq -r '.generic.environment_name // empty' "$env_file")"
    [ -n "$env_name" ] || continue
    shared_name="$(shared_workspace_name "$layer" "$env_name")"
    if [ "$DISPLAY_NAME" = "$shared_name" ]; then
      echo "Refusing to touch shared workspace '${DISPLAY_NAME}'." >&2
      exit 1
    fi
  done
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
    status_code="$(curl -sS -o /tmp/fabric-git-status.json -w "%{http_code}" \
      -H "${auth_header[0]}" \
      "https://api.fabric.microsoft.com/v1/workspaces/${WORKSPACE_ID}/git/status")"
    if [ "$status_code" != "200" ]; then
      echo "Git status for ${DISPLAY_NAME} failed with HTTP ${status_code} after connect." >&2
      cat /tmp/fabric-git-status.json >&2
      exit 1
    fi
  fi

  workspace_head="$(jq -r '.workspaceHead // empty' /tmp/fabric-git-status.json)"
  remote_changes="$(jq '[.changes[]? | select(.remoteChange != null and .remoteChange != "None")] | length' /tmp/fabric-git-status.json)"
  if [ -n "$workspace_head" ] && [ "$remote_changes" = "0" ]; then
    echo "${DISPLAY_NAME} is already at ${workspace_head}."
    return 0
  fi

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

commit_binding_changes() {
  local message="$1"
  shift
  if [ "$#" -eq 0 ]; then
    return 0
  fi
  if git diff --quiet -- "$@"; then
    echo "Git already references the ${PRIMARY_ENV} workspaces."
    return 0
  fi
  if [ "${GITHUB_ACTIONS:-}" != "true" ]; then
    echo "Git files were pointed at the ${PRIMARY_ENV} workspaces. Commit and push them, then run sync again." >&2
    exit 1
  fi
  git add -- "$@"
  git -c user.name="github-actions[bot]" \
    -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
    commit -m "$message"
  git push origin "HEAD:${BRANCH_NAME}"
  GIT_SHA="$(git rev-parse HEAD)"
  echo "Pushed ${GIT_SHA}."
}

wait_for_items() {
  local ws="$1"
  local item_type="$2"
  local label="$3"
  local map="{}"
  local attempt
  for attempt in 1 2 3 4 5 6; do
    map="$(list_item_map "$ws" "$item_type")"
    if [ "$map" != "{}" ]; then
      printf '%s' "$map"
      return 0
    fi
    echo "Waiting for ${label}."
    sleep 5
  done
  echo "${label} did not appear." >&2
  return 1
}

# getDefinition is often a long-running call. 202 means the definition is
# available from the operation result after it succeeds.
get_item_definition() {
  local ws="$1"
  local item_id="$2"
  local dest="$3"
  local headers body code location result_url
  headers="$(mktemp)"
  body="$(mktemp)"
  code="$(curl -sS -D "$headers" -o "$body" -w "%{http_code}" \
    -X POST "https://api.fabric.microsoft.com/v1/workspaces/${ws}/items/${item_id}/getDefinition" \
    -H "${auth_header[0]}" \
    -H "Content-Type: application/json" \
    -d '{}')"
  if [ "$code" = "202" ]; then
    location="$(grep -i '^location:' "$headers" | awk '{print $2}' | tr -d '\r')"
    case "$location" in
      http*) ;;
      /*) location="https://api.fabric.microsoft.com${location}" ;;
    esac
    wait_for_operation "$location"
    result_url="${location%/}/result"
    code="$(curl -sS -o "$dest" -w "%{http_code}" -H "${auth_header[0]}" "$result_url")"
    rm -f "$headers" "$body"
    if [ "$code" != "200" ]; then
      echo "Definition result failed with HTTP ${code}." >&2
      cat "$dest" >&2
      return 1
    fi
    return 0
  fi
  if [ "$code" = "200" ]; then
    mv "$body" "$dest"
    rm -f "$headers"
    return 0
  fi
  echo "Reading definition failed with HTTP ${code}." >&2
  cat "$body" >&2
  rm -f "$headers" "$body"
  return 1
}

# Rebind items that already exist in a feature workspace. Git is not changed.
patch_workspace_items() {
  local ws="$1"
  local item_type="$2"
  local kind="$3"
  local part_path="$4"
  local target_ws="$5"
  local items_json="$6"
  local id_names="${7:-{\}}"
  local item_map name item_id body code payload rewritten updated_body before after work
  item_map="$(list_item_map "$ws" "$item_type")"
  while IFS=$'\t' read -r name item_id; do
    [ -n "$item_id" ] || continue
    body="$(mktemp)"
    if ! get_item_definition "$ws" "$item_id" "$body"; then
      echo "Reading ${name} failed." >&2
      rm -f "$body"
      exit 1
    fi
    payload="$(jq -r --arg path "$part_path" '.definition.parts[] | select(.path == $path) | .payload' "$body")"
    if [ -z "$payload" ] || [ "$payload" = "null" ]; then
      rm -f "$body"
      continue
    fi
    work="$(mktemp -d)"
    printf '%s' "$payload" | base64 -d > "${work}/${part_path}"
    before="$(cat "${work}/${part_path}")"
    python3 .github/scripts/rebind_feature_bindings.py "$kind" \
      --workspace-id "$target_ws" \
      --items "$items_json" \
      --id-names "$id_names" \
      --root "$work"
    after="$(cat "${work}/${part_path}")"
    if [ "$before" = "$after" ]; then
      rm -rf "$work"
      rm -f "$body"
      continue
    fi
    rewritten="$(base64 -w0 "${work}/${part_path}")"
    updated_body="$(jq --arg path "$part_path" --arg payload "$rewritten" \
      '{definition: .definition | .parts |= map(if .path == $path then .payload = $payload else . end)}' "$body")"
    fabric_post "https://api.fabric.microsoft.com/v1/workspaces/${ws}/items/${item_id}/updateDefinition" "$updated_body"
    echo "Rebound ${name} in workspace ${ws} to ${target_ws}."
    rm -rf "$work"
    rm -f "$body"
  done < <(jq -r 'to_entries[] | "\(.key)\t\(.value)"' <<<"$item_map")
}

FEATURE_WORKSPACE_NAMES="$(
  feature_names=()
  while IFS= read -r feature_layer; do
    [ -n "$feature_layer" ] || continue
    feature_names+=("$(feature_workspace_name "$feature_layer")")
  done < <(jq -r '.layers | keys[]' "$FEATURE_CONFIG")
  jq -nc --args '$ARGS.positional' "${feature_names[@]}"
)"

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

is_binding_source() {
  local layer="$1"
  jq -e --arg layer "$layer" 'any(.bindings[]?; .from_layer == $layer)' "$FEATURE_CONFIG" >/dev/null
}

binding_field() {
  jq -r --argjson index "$1" --arg field "$2" '.bindings[$index][$field] // empty' "$FEATURE_CONFIG"
}

git_directory() {
  jq -r --arg layer "$1" '.layers[$layer].git_directoryName // empty' "$FEATURE_CONFIG"
}

require_binding_field() {
  local value="$1"
  local field="$2"
  if [ -z "$value" ]; then
    echo "feature.json binding is missing ${field}." >&2
    exit 1
  fi
}

sync_layers_without_bindings() {
  local layer
  for layer in "${LAYERS[@]}"; do
    if is_binding_source "$layer"; then
      continue
    fi
    sync_layer "$layer"
  done
}

# Point Git files at the primary environment. Pipeline notebook ids committed
# from a feature workspace are translated by display name, not activity name.
rewrite_binding() {
  local index="$1"
  local from_layer to_layer kind item_type root shared_name shared_id shared_items
  local feature_name feature_id lookup_status feature_items item_map
  from_layer="$(binding_field "$index" from_layer)"
  to_layer="$(binding_field "$index" to_layer)"
  kind="$(binding_field "$index" kind)"
  item_type="$(binding_field "$index" to_item_type)"
  require_binding_field "$from_layer" "from_layer"
  require_binding_field "$to_layer" "to_layer"
  require_binding_field "$kind" "kind"
  require_binding_field "$item_type" "to_item_type"
  if ! has_layer "$from_layer"; then
    return 0
  fi
  root="$(git_directory "$from_layer")"
  shared_name="$(shared_workspace_name "$to_layer")"
  shared_id="$(lookup_workspace_id "$shared_name")"
  shared_items="$(wait_for_items "$shared_id" "$item_type" "${item_type} items in ${shared_name}")"
  if [ "$kind" = "notebooks" ]; then
    python3 .github/scripts/rebind_feature_bindings.py notebooks \
      --workspace-id "$shared_id" \
      --items "$shared_items" \
      --root "$root"
    return 0
  fi
  if [ "$kind" != "pipelines" ]; then
    echo "feature.json binding kind '${kind}' is not supported." >&2
    exit 1
  fi
  feature_items='{}'
  feature_name="$(feature_workspace_name "$to_layer")"
  set +e
  feature_id="$(lookup_workspace_id "$feature_name" quiet)"
  lookup_status=$?
  set -e
  if [ "$lookup_status" -eq 2 ]; then
    exit 2
  fi
  if [ "$lookup_status" -eq 0 ] && [ -n "$feature_id" ]; then
    feature_items="$(list_item_map "$feature_id" "$item_type")"
  fi
  item_map="$(python3 .github/scripts/rebind_feature_bindings.py map \
    --source "$feature_items" \
    --target "$shared_items")"
  python3 .github/scripts/rebind_feature_bindings.py pipelines \
    --workspace-id "$shared_id" \
    --items "$(jq -c '.ids' <<<"$item_map")" \
    --id-names "$(jq -c '.names' <<<"$item_map")" \
    --root "$root"
}

# Rebind the feature workspace to its own items. Git is not changed.
patch_binding() {
  local index="$1"
  local from_layer to_layer kind from_item_type to_item_type part_path
  local feature_from_name feature_to_name shared_name
  local feature_from_id feature_to_id shared_id shared_items feature_items item_map
  from_layer="$(binding_field "$index" from_layer)"
  to_layer="$(binding_field "$index" to_layer)"
  kind="$(binding_field "$index" kind)"
  from_item_type="$(binding_field "$index" from_item_type)"
  to_item_type="$(binding_field "$index" to_item_type)"
  part_path="$(binding_field "$index" part_path)"
  require_binding_field "$from_item_type" "from_item_type"
  require_binding_field "$part_path" "part_path"
  if ! has_layer "$from_layer" || ! has_layer "$to_layer"; then
    return 0
  fi
  feature_from_name="$(feature_workspace_name "$from_layer")"
  feature_to_name="$(feature_workspace_name "$to_layer")"
  feature_from_id="$(lookup_workspace_id "$feature_from_name")"
  feature_to_id="$(lookup_workspace_id "$feature_to_name")"
  feature_items="$(wait_for_items "$feature_to_id" "$to_item_type" "${to_item_type} items in ${feature_to_name}")"
  if [ "$kind" = "notebooks" ]; then
    patch_workspace_items "$feature_from_id" "$from_item_type" "$kind" "$part_path" \
      "$feature_to_id" "$feature_items"
    return 0
  fi
  if [ "$kind" != "pipelines" ]; then
    echo "feature.json binding kind '${kind}' is not supported." >&2
    exit 1
  fi
  shared_name="$(shared_workspace_name "$to_layer")"
  shared_id="$(lookup_workspace_id "$shared_name")"
  shared_items="$(wait_for_items "$shared_id" "$to_item_type" "${to_item_type} items in ${shared_name}")"
  item_map="$(python3 .github/scripts/rebind_feature_bindings.py map \
    --source "$shared_items" \
    --target "$feature_items")"
  patch_workspace_items "$feature_from_id" "$from_item_type" "$kind" "$part_path" \
    "$feature_to_id" "$(jq -c '.ids' <<<"$item_map")" "$(jq -c '.names' <<<"$item_map")"
}

sync_layers_without_bindings

sha_before_git_ids="$GIT_SHA"
binding_total="$(jq -r '.bindings | length' "$FEATURE_CONFIG")"
git_roots=()
if [ "$binding_total" -gt 0 ]; then
  for binding_index in $(seq 0 $((binding_total - 1))); do
    binding_from="$(binding_field "$binding_index" from_layer)"
    if ! has_layer "$binding_from"; then
      continue
    fi
    rewrite_binding "$binding_index"
    git_roots+=("$(git_directory "$binding_from")")
  done
fi
if [ "${#git_roots[@]}" -gt 0 ]; then
  commit_binding_changes "Keep Git item ids on the ${PRIMARY_ENV} workspaces." "${git_roots[@]}"
fi
if [ "$GIT_SHA" != "$sha_before_git_ids" ]; then
  sync_layers_without_bindings
fi
for layer in "${LAYERS[@]}"; do
  if is_binding_source "$layer"; then
    sync_layer "$layer"
  fi
done
if [ "$binding_total" -gt 0 ]; then
  for binding_index in $(seq 0 $((binding_total - 1))); do
    patch_binding "$binding_index"
  done
fi
