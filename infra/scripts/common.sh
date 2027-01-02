# shellcheck shell=bash disable=SC2034
# Shared by the scripts in this folder: reads and checks the settings, and asks before changes. Works with macOS's bash 3.2.
set -euo pipefail
INFRA=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SETTINGS=$INFRA/settings.env
YES=
export AZURE_CORE_ONLY_SHOW_ERRORS=true

GUID='^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$'

die() { echo "$*" >&2; exit 1; }
quiet() { "$@" 2>/dev/null || true; } # for lookups where "not there" is an answer
last() { echo "${1##*/}"; }
sub_of() { echo "$1" | cut -d/ -f3; }
group_of() { echo "$1" | cut -d/ -f5; }

# Takes --settings FILE and --yes out of the arguments. What is left is in REST.
common_args() {
  REST=()
  while [[ $# -gt 0 ]]; do
    case $1 in
      --settings) [[ -n ${2:-} ]] || die "--settings needs a file"; SETTINGS=$2; shift ;;
      --yes) YES=1 ;;
      -h | --help) usage; exit 0 ;;
      *) REST+=("$1") ;;
    esac
    shift
  done
}

confirm() { # confirm WORD: nothing happens unless that word is typed
  [[ -n $YES ]] && return
  local answer=
  read -r -p "Type \"$1\" to go ahead: " answer || true
  [[ $answer == "$1" ]] || { echo "Nothing was changed."; exit 0; }
}

resource_id() { # resource_id SETTING TYPE
  local value=${!1}
  [[ -z $value ]] && return
  local id="^/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[A-Za-z0-9._()-]+/providers/$2/[A-Za-z0-9._/-]+$"
  shopt -s nocasematch
  [[ $value =~ $id ]] || die "$1 must be a resource ID with $2 in it, or empty."
  shopt -u nocasematch
}

yes_no() { [[ ${!1} == true || ${!1} == false ]] || die "$1 must be true or false."; }

load_settings() {
  [[ -f $SETTINGS ]] || die "No settings file at $SETTINGS. Run infra/scripts/configure.sh first."
  SUBSCRIPTION='' RESOURCE_GROUP='' LOCATION='' NAME=apptrace REGISTRY_ID='' ENVIRONMENT_ID='' STORAGE_ACCOUNT_ID='' KEY_VAULT_ID=''
  LOG_WORKSPACE_ID='' REGISTRATION_CLIENT_ID='' PEOPLE='' ALLOWED_IPS='' SUBNET_ID='' APPROVE_FOR_EVERYONE=false ALWAYS_ON=false
  CORES=0.25 AZURE_DEVOPS=false PRIVATE_HOSTS='' TAGS=''
  # shellcheck source=/dev/null
  source "$SETTINGS"

  [[ -n $SUBSCRIPTION && -n $RESOURCE_GROUP && -n $LOCATION ]] || die "SUBSCRIPTION, RESOURCE_GROUP and LOCATION are needed in $SETTINGS."
  [[ $NAME =~ ^[a-z][a-z0-9-]{1,18}[a-z0-9]$ && $NAME != *--* ]] || die "NAME: 3 to 20 lower-case letters, digits and single dashes."
  LOCATION=$(echo "$LOCATION" | tr -d ' ' | tr '[:upper:]' '[:lower:]')
  resource_id REGISTRY_ID Microsoft.ContainerRegistry/registries
  resource_id ENVIRONMENT_ID Microsoft.App/managedEnvironments
  resource_id STORAGE_ACCOUNT_ID Microsoft.Storage/storageAccounts
  resource_id KEY_VAULT_ID Microsoft.KeyVault/vaults
  resource_id LOG_WORKSPACE_ID Microsoft.OperationalInsights/workspaces
  resource_id SUBNET_ID Microsoft.Network/virtualNetworks
  [[ -z $REGISTRATION_CLIENT_ID || $REGISTRATION_CLIENT_ID =~ $GUID ]] || die "REGISTRATION_CLIENT_ID must be an application (client) ID."
  yes_no APPROVE_FOR_EVERYONE; yes_no ALWAYS_ON; yes_no AZURE_DEVOPS
  [[ $CORES == 0.25 || $CORES == 0.5 || $CORES == 1.0 ]] || die "CORES must be 0.25, 0.5 or 1.0."
  [[ -z $ENVIRONMENT_ID || -z $SUBNET_ID ]] || die "SUBNET_ID is for a new environment. Leave it or ENVIRONMENT_ID empty."
  [[ -n $ALLOWED_IPS || -n $SUBNET_ID ]] || die "Give ALLOWED_IPS, or SUBNET_ID for a private address. AppTrace is never open to everyone."
  [[ -n $PEOPLE || -n $REGISTRATION_CLIENT_ID ]] || die "Give PEOPLE: who can sign in."
  local item
  for item in $ALLOWED_IPS; do
    [[ $item == me || $item =~ ^[0-9]+(\.[0-9]+){3}(/[0-9]+)?$ ]] || die "ALLOWED_IPS: $item isn't an IPv4 range."
    [[ $item != */0 ]] || die "ALLOWED_IPS: $item would open AppTrace to everyone."
  done
  for item in $PRIVATE_HOSTS; do [[ $item =~ ^[A-Za-z0-9.-]+$ ]] || die "PRIVATE_HOSTS: $item isn't a host name."; done
  for item in $TAGS; do [[ $item =~ ^[A-Za-z0-9_.-]+=[A-Za-z0-9_.@:-]*$ ]] || die "TAGS: $item isn't name=value."; done
  for item in $PEOPLE; do [[ $item =~ ^[A-Za-z0-9_.@#+-]+$ ]] || die "PEOPLE: $item isn't an email or object ID."; done

  az account show -o none 2>/dev/null || die "Sign in first: az login"
  SUB_ID=$(az account show --subscription "$SUBSCRIPTION" --query id -o tsv 2>/dev/null) || die "Your account can't see the subscription $SUBSCRIPTION."
}

app() { # app "show" ..., app "logs show" ...
  local words; read -r -a words <<< "$1"
  az containerapp "${words[@]}" --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$NAME" "${@:2}"
}
output() { quiet az deployment group show --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$NAME" --query "properties.outputs.$1.value" -o tsv; }
need_app() { app show -o none 2>/dev/null || die "There is no container app $NAME in $RESOURCE_GROUP."; }
client_id() { quiet app show --query "properties.template.containers[0].env[?name=='APPTRACE_CLIENT_ID'].value | [0]" -o tsv; }

# The registry to use. A new one has a name made from the subscription, group and app, so each run finds the same one.
registry_id() {
  [[ -n $REGISTRY_ID ]] && { echo "$REGISTRY_ID"; return; }
  local hash; hash=$(printf '%s' "$SUB_ID/$RESOURCE_GROUP/$NAME" | tr '[:upper:]' '[:lower:]' | cksum | cut -d' ' -f1)
  echo "/subscriptions/$SUB_ID/resourceGroups/$RESOURCE_GROUP/providers/Microsoft.ContainerRegistry/registries/cr${NAME//-/}$hash"
}

person_id() { # an email or ID -> object ID
  local id=$1
  if [[ ! $id =~ $GUID ]]; then
    id=$(az ad user show --id "$1" --query id -o tsv 2>/dev/null) || die "Entra doesn't know $1. For a guest or a group, use the object ID."
  fi
  echo "$id"
}

json_list() { # words -> ["a","b"]
  local out='' item
  for item in "$@"; do out="$out,\"$item\""; done
  echo "[${out#,}]"
}
