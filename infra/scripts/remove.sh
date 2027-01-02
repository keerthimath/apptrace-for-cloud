#!/bin/bash
# Removes what deploy.sh created. Things you already had (their IDs are in the settings file) stay.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: remove.sh [--yes] [--settings FILE]   Removes what deploy.sh created, with all reports. What you already had stays."; }
common_args "$@"
load_settings
GROUP_ID=/subscriptions/$SUB_ID/resourceGroups/$RESOURCE_GROUP
# Only what the deployment itself reported, or names only this installation has: nothing is found by guessing.
there() { [[ -z $1 ]] || quiet az resource show --ids "$1" --query id -o tsv; }
PRINCIPAL=$(quiet az identity show --ids "$GROUP_ID/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-$NAME" --query principalId -o tsv)
REGISTRY=$(there "$(registry_id)")
STORAGE=$(there "$(output storageId)")
VAULT=$(there "$(output vaultId)")
CLIENT=$(client_id)
REMOVE=()
add() { local id; id=$(there "$1"); [[ -z $id ]] || REMOVE+=("$id"); }
add "$GROUP_ID/providers/Microsoft.App/containerApps/$NAME"
[[ -n $ENVIRONMENT_ID ]] || add "$GROUP_ID/providers/Microsoft.App/managedEnvironments/cae-$NAME"
if [[ -n $STORAGE && -z $STORAGE_ACCOUNT_ID ]]; then REMOVE+=("$STORAGE"); fi
if [[ -n $VAULT && -z $KEY_VAULT_ID ]]; then REMOVE+=("$VAULT"); fi
if [[ -n $REGISTRY && -z $REGISTRY_ID ]]; then REMOVE+=("$REGISTRY"); fi
add "$GROUP_ID/providers/Microsoft.ManagedIdentity/userAssignedIdentities/id-$NAME"
[[ -z $REGISTRATION_CLIENT_ID ]] || CLIENT=

[[ ${#REMOVE[@]} -gt 0 || -n $CLIENT ]] || { echo "Nothing of AppTrace ($NAME) was found in $RESOURCE_GROUP."; exit 0; }
echo "This removes, with all reports, settings and saved tokens:"
for id in ${REMOVE[@]+"${REMOVE[@]}"}; do echo "  ${id#*/providers/}"; done
[[ -z $CLIENT ]] || echo "  Entra app registration $CLIENT ($(quiet az ad app show --id "$CLIENT" --query displayName -o tsv))"
[[ -z $PRINCIPAL ]] || echo "  The roles of id-$NAME on the registry, storage account and key vault"
echo "These stay:"
[[ -z $REGISTRY_ID ]] || echo "  Registry $(last "$REGISTRY_ID"), with the apptrace images"
[[ -z $ENVIRONMENT_ID ]] || echo "  Environment $(last "$ENVIRONMENT_ID")"
[[ -z $STORAGE_ACCOUNT_ID ]] || echo "  Storage account $(last "$STORAGE_ACCOUNT_ID"), with the reports in its container $NAME: delete that container yourself"
[[ -z $KEY_VAULT_ID ]] || echo "  Key vault $(last "$KEY_VAULT_ID"), with saved tokens in the secrets apptrace-...: delete those yourself"
[[ -z $REGISTRATION_CLIENT_ID ]] || echo "  App registration $REGISTRATION_CLIENT_ID"
echo "  Everything else in $RESOURCE_GROUP"
confirm remove

if [[ -n $PRINCIPAL ]]; then
  for scope in "$REGISTRY" "$STORAGE" "$STORAGE/blobServices/default/containers/$NAME" "$VAULT"; do
    [[ $scope == /subscriptions/* ]] || continue
    while read -r role; do
      [[ -z $role ]] || az role assignment delete --ids "$role" -o none
    done < <(quiet az role assignment list --subscription "$(sub_of "$scope")" --scope "$scope" --query "[?principalId=='$PRINCIPAL'].id" -o tsv)
  done
fi
[[ -z $CLIENT ]] || az ad app delete --id "$CLIENT" # Entra keeps it in the recycle bin for 30 days
for id in ${REMOVE[@]+"${REMOVE[@]}"}; do
  echo "Removing $(last "$id")..."
  az resource delete --ids "$id" -o none
done
if [[ $(quiet az group show --subscription "$SUB_ID" -n "$RESOURCE_GROUP" --query 'tags.createdBy' -o tsv) == apptrace-deploy &&
  $(az resource list --subscription "$SUB_ID" -g "$RESOURCE_GROUP" --query 'length(@)' -o tsv) == 0 ]]; then
  az group delete --subscription "$SUB_ID" -n "$RESOURCE_GROUP" --yes
  echo "Removed the empty resource group $RESOURCE_GROUP."
fi
echo "Done. A new key vault can still be restored for 7 days."
