#!/bin/bash
# shellcheck disable=SC2034
# Asks a few questions and writes the settings file. Changes nothing in Azure.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: configure.sh [--settings FILE]   Writes the settings for the other scripts. Changes nothing in Azure."; }
common_args "$@"

ask() { # ask VARIABLE QUESTION DEFAULT
  local answer=; read -r -p "$2${3:+ [$3]}: " answer || die "Stopped. Nothing was written."
  answer=${answer:-$3}
  [[ $answer != *[\"\$\`\\]* ]] || die "Quotes, \$ and \\ can't be used here."
  printf -v "$1" '%s' "$answer"
}

pick() { # pick VARIABLE "what" TYPE [REGION]: choose one you have, or a new one
  local ids='' count=0 line number=
  echo; echo "$2:"
  echo "  0) Create a new one"
  while IFS=$'\t' read -r id group region; do
    [[ -z $id || ( -n ${4:-} && $region != "$4" ) ]] && continue
    count=$((count + 1)); ids="$ids$id"$'\n'
    printf '  %s) %s (%s, %s)\n' "$count" "$(last "$id")" "$group" "$region"
  done < <(quiet az resource list --subscription "$SUB_ID" --resource-type "$3" --query "[].[id,resourceGroup,location]" -o tsv)
  read -r -p "Number [0]: " number || die "Stopped. Nothing was written."
  number=${number:-0}
  [[ $number =~ ^[0-9]+$ && $number -le $count ]] || die "There is no number $number."
  line=''; [[ $number -gt 0 ]] && line=$(echo "$ids" | sed -n "${number}p")
  printf -v "$1" '%s' "$line"
}

[[ ! -e $SETTINGS ]] || die "$SETTINGS already exists. Edit it, or use another file: configure.sh --settings infra/other.env"
az account show -o none 2>/dev/null || die "Sign in first: az login"
REGISTRY_ID='' ENVIRONMENT_ID='' STORAGE_ACCOUNT_ID='' KEY_VAULT_ID=''

ask SUBSCRIPTION "Subscription (name or ID)" "$(az account show --query name -o tsv)"
SUB_ID=$(az account show --subscription "$SUBSCRIPTION" --query id -o tsv 2>/dev/null) || die "Your account can't see that subscription."
ask MODE "Create everything new, or use things you already have? (new/existing)" new
[[ $MODE == new || $MODE == existing ]] || die "Answer new or existing."
ask RESOURCE_GROUP "Resource group (created if it doesn't exist)" rg-apptrace
region=$(quiet az group show --subscription "$SUB_ID" -n "$RESOURCE_GROUP" --query location -o tsv)
ask LOCATION "Region" "${region:-eastus}"
ask NAME "Name of the app" apptrace

if [[ $MODE == existing ]]; then
  pick ENVIRONMENT_ID "Container Apps environment in $LOCATION" Microsoft.App/managedEnvironments "$LOCATION"
  pick REGISTRY_ID "Container registry" Microsoft.ContainerRegistry/registries
  pick STORAGE_ACCOUNT_ID "Storage account (AppTrace adds a container of its own)" Microsoft.Storage/storageAccounts
  pick KEY_VAULT_ID "Key vault (AppTrace could read every secret in it, so a new one is safer, and free)" Microsoft.KeyVault/vaults
  echo
fi
ask REGISTRATION_CLIENT_ID "Entra app registration you already have, client ID (empty: create one)" ""
ask PEOPLE "Who can sign in: emails or object IDs, separated by spaces" "$(quiet az ad signed-in-user show --query userPrincipalName -o tsv)"
ask ALLOWED_IPS "IP ranges that can reach it, separated by spaces (me: your address at each deployment)" me

{
  echo "# Written by configure.sh. What each setting means, and more of them: infra/settings.example.env"
  for key in SUBSCRIPTION RESOURCE_GROUP LOCATION NAME REGISTRY_ID ENVIRONMENT_ID STORAGE_ACCOUNT_ID KEY_VAULT_ID REGISTRATION_CLIENT_ID PEOPLE ALLOWED_IPS; do
    echo "$key=\"${!key}\""
  done
} > "$SETTINGS"
echo; echo "Saved in $SETTINGS. Next: infra/scripts/deploy.sh --preview"
