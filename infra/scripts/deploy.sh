#!/bin/bash
# Installs AppTrace, or updates it: run it again after a change of the code or the settings.
source "$(dirname "$0")/common.sh"
usage() {
  cat <<'TEXT'
Usage: deploy.sh [--preview] [--image TAG] [--yes] [--settings FILE]
  --preview     show what would change, then stop
  --image TAG   use an image that is already in the registry, instead of building this folder
  --yes         don't ask (for pipelines)
TEXT
}
common_args "$@"
PREVIEW='' TAG=''
set -- ${REST[@]+"${REST[@]}"}
while [[ $# -gt 0 ]]; do
  case $1 in
    --preview) PREVIEW=1 ;;
    --image) TAG=${2:-}; [[ $TAG =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || die "--image needs a tag."; shift; BUILT=1 ;;
    *) usage >&2; exit 2 ;;
  esac
  shift
done
"$(dirname "$0")/check.sh" --settings "$SETTINGS"
load_settings
ROOT=$(dirname "$INFRA")

if [[ -z $TAG ]]; then
  if git -C "$ROOT" rev-parse --short HEAD >/dev/null 2>&1; then
    TAG=$(git -C "$ROOT" rev-parse --short HEAD)
    [[ -n $PREVIEW || -z $(git -C "$ROOT" status --porcelain) ]] || die "There are uncommitted changes. Commit them, so the image's tag says what is in it, or use --image."
  else TAG=$(date +%Y%m%d%H%M%S); fi
fi
REGISTRY=$(registry_id)

IPS=()
for range in $ALLOWED_IPS; do
  if [[ $range == me ]]; then
    range=$(curl -sf -4 -m 10 https://api.ipify.org || true)
    [[ $range =~ ^[0-9]+(\.[0-9]+){3}$ ]] || die "Couldn't find your public IP address. Put it in ALLOWED_IPS."
  fi
  [[ $range == */* ]] || range=$range/32
  IPS+=("$range")
done
IDS=()
if [[ -z $REGISTRATION_CLIENT_ID ]]; then
  for person in $PEOPLE; do id=$(person_id "$person"); IDS+=("$id"); done
fi
LABELS=''
for tag in $TAGS; do LABELS="$LABELS,\"${tag%%=*}\":\"${tag#*=}\""; done

# shellcheck disable=SC2086
HOSTS=$(json_list $PRIVATE_HOSTS)
PARAMETERS=(
  name="$NAME" location="$LOCATION" registryId="$REGISTRY" image="apptrace:$TAG" tags="{${LABELS#,}}"
  environmentId="$ENVIRONMENT_ID" storageAccountId="$STORAGE_ACCOUNT_ID" keyVaultId="$KEY_VAULT_ID" registrationClientId="$REGISTRATION_CLIENT_ID"
  people="$(json_list ${IDS[@]+"${IDS[@]}"})" allowedIps="$(json_list ${IPS[@]+"${IPS[@]}"})" subnetId="$SUBNET_ID" logWorkspaceId="$LOG_WORKSPACE_ID"
  approveForEveryone="$APPROVE_FOR_EVERYONE" azureDevOps="$AZURE_DEVOPS" alwaysOn="$ALWAYS_ON" cores="$CORES"
  privateHosts="$HOSTS"
)
EXISTS=$(quiet az group show --subscription "$SUB_ID" -n "$RESOURCE_GROUP" --query id -o tsv)
HAS_REGISTRY=$(quiet az resource show --ids "$REGISTRY" --api-version 2023-07-01 --query id -o tsv)

echo
echo "Subscription   $SUBSCRIPTION"
echo "Resource group $RESOURCE_GROUP ($LOCATION)$([[ -n $EXISTS ]] || echo ', new')"
echo "Image          apptrace:$TAG in $(last "$REGISTRY")$([[ -n $HAS_REGISTRY ]] || echo ', new')"
echo "Can reach it   ${IPS[*]-}${SUBNET_ID:+the network of $(last "$SUBNET_ID")}"
echo "Can sign in    ${PEOPLE:-whoever is assigned to the app registration}"
echo
if [[ -n $EXISTS && -n $HAS_REGISTRY ]]; then
  az deployment group what-if --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$NAME" -f "$INFRA/main.bicep" -p "${PARAMETERS[@]}" \
    --no-pretty-print -o tsv --query "changes[?changeType!='Ignore' && changeType!='NoChange' && changeType!='Unsupported' && resourceId].[changeType, resourceId]" | sed -E 's#/subscriptions/[^/]*/resourceGroups/##; s#/providers/# #' | sort
  echo "Entra changes aren't in this list. \"Modify\" on the app also appears when nothing really changes."
else
  echo "A new installation: everything in infra/main.bicep that isn't already yours is created."
fi
[[ -z $PREVIEW ]] || exit 0
echo
echo "An update restarts AppTrace: everyone is signed out and running audits stop. Reports and settings stay."
confirm deploy

[[ -n $EXISTS ]] || az group create --subscription "$SUB_ID" -n "$RESOURCE_GROUP" -l "$LOCATION" --tags createdBy=apptrace-deploy -o none
[[ -n $HAS_REGISTRY ]] || { echo "Creating the registry..."; az acr create --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$(last "$REGISTRY")" -l "$LOCATION" --sku Basic -o none; }
if [[ -z ${BUILT:-} ]]; then
  LOG=$(mktemp)
  echo "Building the image in Azure (about 2 minutes)..."
  az acr build --subscription "$(sub_of "$REGISTRY")" -g "$(group_of "$REGISTRY")" -r "$(last "$REGISTRY")" -t "apptrace:$TAG" -f "$INFRA/Dockerfile" "$ROOT" > "$LOG" 2>&1 \
    || { tail -20 "$LOG"; die "The image wasn't built (log: $LOG). Free-trial subscriptions can't build in Azure: build it with Docker, push it and use --image."; }
  rm -f "$LOG"
fi
echo "Deploying..."
az deployment group create --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$NAME" -f "$INFRA/main.bicep" -p "${PARAMETERS[@]}" -o none \
  || die "The deployment stopped. Solve what it says and run this again, or undo it with remove.sh."

URL=$(output url)
if [[ -n $REGISTRATION_CLIENT_ID ]]; then
  cat <<TEXT

Your Entra team must do this once for the app registration $REGISTRATION_CLIENT_ID:
  - Redirect address (Web):   $URL/signin/callback
  - Federated credential:     issuer    https://login.microsoftonline.com/$(az account show --subscription "$SUB_ID" --query tenantId -o tsv)/v2.0
                              subject   $(output principalId)
                              audience  api://AzureADTokenExchange
  - Give people the app role  AppTrace.User
TEXT
fi
echo
if [[ -n $SUBNET_ID ]]; then echo "Deployed: $URL (only from its network)"
elif curl -sf -m 90 --retry 5 --retry-delay 5 --retry-all-errors -o /dev/null "$URL/healthz"; then echo "Ready: $URL"
else echo "Deployed, but this computer got no answer from $URL. See: infra/scripts/status.sh"; fi
