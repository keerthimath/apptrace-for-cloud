#!/bin/bash
# Checks before a deployment: your access, and whether the things you already have will work. Changes nothing.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: check.sh [--settings FILE]   Checks the settings, your access and existing resources. Changes nothing."; }
common_args "$@"
load_settings

PROBLEMS=0
ok() { echo "  ok       $*"; }
note() { echo "  note     $*"; }
problem() { echo "  PROBLEM  $*"; PROBLEMS=$((PROBLEMS + 1)); }

GROUP_ID=/subscriptions/$SUB_ID/resourceGroups/$RESOURCE_GROUP
echo "Your access"
may_assign() { # may_assign SCOPE: can this account create resources and give roles there?
  quiet az rest --method get --url "https://management.azure.com$1/providers/Microsoft.Authorization/permissions?api-version=2022-04-01" -o tsv --query \
    "length(value[?(contains(actions,'*') || contains(actions,'Microsoft.Authorization/*') || contains(actions,'Microsoft.Authorization/roleAssignments/write')) && !contains(notActions,'Microsoft.Authorization/*/Write')])"
}
check_assign() {
  local count; count=$(may_assign "$1")
  if [[ ${count:-0} -gt 0 ]]; then ok "You can give roles on $2"
  else problem "You can't give roles on $2. AppTrace's identity needs one there: you need Owner, or Contributor plus Role Based Access Control Administrator"; fi
}
REGION=$(quiet az group show --subscription "$SUB_ID" -n "$RESOURCE_GROUP" --query location -o tsv)
if [[ -n $REGION ]]; then ok "Resource group $RESOURCE_GROUP exists ($REGION)"; check_assign "$GROUP_ID" "$RESOURCE_GROUP"
else ok "Resource group $RESOURCE_GROUP will be created"; check_assign "/subscriptions/$SUB_ID" "the subscription"; fi
if [[ -z $REGISTRATION_CLIENT_ID ]]; then
  # shellcheck disable=SC2016
  ROLES=$(quiet az rest --method get --url 'https://graph.microsoft.com/v1.0/me/transitiveMemberOf/microsoft.graph.directoryRole?$select=displayName' --query 'value[].displayName' -o tsv)
  case $ROLES in
    *"Global Administrator"* | *"Application Administrator"*) ok "You can create the app registration and choose who signs in" ;;
    *) note "No Entra role found that can assign people to an app. You need one such as Cloud Application Administrator, or a registration made by your Entra team (REGISTRATION_CLIENT_ID)" ;;
  esac
fi
for provider in Microsoft.App Microsoft.ContainerRegistry Microsoft.Storage Microsoft.KeyVault Microsoft.ManagedIdentity; do
  state=$(quiet az provider show --subscription "$SUB_ID" -n $provider --query registrationState -o tsv)
  [[ $state == Registered ]] || problem "$provider isn't registered: az provider register --subscription $SUB_ID -n $provider"
done

echo "What is used"
show() { quiet az resource show --ids "$1" --api-version "$2" --query "$3" -o tsv; }
closed() { [[ $1 == Disabled || $2 == Deny ]]; }
if [[ -n $REGISTRY_ID ]]; then
  found=$(show "$REGISTRY_ID" 2025-04-01 "[properties.provisioningState, properties.roleAssignmentMode || 'none', properties.publicNetworkAccess || 'none'] | join(' ', @)")
  read -r _ mode network <<< "$found" || true
  if [[ -z $found ]]; then problem "Registry $(last "$REGISTRY_ID") wasn't found"
  elif [[ $mode == AbacRepositoryPermissions ]]; then problem "Registry $(last "$REGISTRY_ID") uses repository permissions (ABAC), where the AcrPull role does nothing"
  else
    ok "Registry $(last "$REGISTRY_ID")"; check_assign "$REGISTRY_ID" "the registry"
    closed "$network" '' && note "The registry has no public access: push the image yourself, use deploy.sh --image TAG, and make sure the environment can reach it"
  fi
else ok "A new Basic registry (about \$5 a month)"; fi

if [[ -n $ENVIRONMENT_ID ]]; then
  found=$(show "$ENVIRONMENT_ID" 2025-01-01 "[location, properties.provisioningState, to_string(properties.vnetConfiguration.internal || \`false\`)] | join('|', @)")
  IFS='|' read -r region state internal <<< "$found" || true
  region=$(echo "$region" | tr -d ' ' | tr '[:upper:]' '[:lower:]')
  if [[ -z $found ]]; then problem "Environment $(last "$ENVIRONMENT_ID") wasn't found"
  elif [[ $region != "$LOCATION" ]]; then problem "Environment $(last "$ENVIRONMENT_ID") is in $region, but LOCATION is $LOCATION"
  elif [[ $state != Succeeded ]]; then problem "Environment $(last "$ENVIRONMENT_ID") isn't ready: $state"
  else ok "Environment $(last "$ENVIRONMENT_ID")"; [[ $internal == true ]] && note "It is private: only its network can reach AppTrace"; fi
  [[ -n $LOG_WORKSPACE_ID ]] && note "LOG_WORKSPACE_ID isn't used: the log goes where that environment sends it"
else ok "A new Container Apps environment"; fi

if [[ -n $STORAGE_ACCOUNT_ID ]]; then
  found=$(show "$STORAGE_ACCOUNT_ID" 2023-05-01 "[kind, properties.publicNetworkAccess || 'none', properties.networkAcls.defaultAction || 'none'] | join(' ', @)")
  read -r kind network default <<< "$found" || true
  name=$(last "$STORAGE_ACCOUNT_ID")
  if [[ -z $found ]]; then problem "Storage account $name wasn't found"
  elif [[ $kind != StorageV2 && $kind != BlockBlobStorage ]]; then problem "Storage account $name is a $kind account. It must be StorageV2"
  else
    ok "Storage account $name, in a container of its own: $NAME"; check_assign "$STORAGE_ACCOUNT_ID" "the storage account"
    closed "$network" "$default" && note "The account only allows some networks: the environment must be one of them"
    days=$(quiet az storage account blob-service-properties show --subscription "$(sub_of "$STORAGE_ACCOUNT_ID")" -g "$(group_of "$STORAGE_ACCOUNT_ID")" -n "$name" --query "deleteRetentionPolicy.enabled && deleteRetentionPolicy.days" -o tsv)
    [[ $days =~ ^[0-9]+$ ]] && note "The account keeps deleted files for $days more days, so deleted reports can be restored that long"
    note "AppTrace deletes reports after 30 days while it is in use. To be sure, add a lifecycle rule for $NAME/reports/"
    if ! app show -o none 2>/dev/null && az storage container-rm show --subscription "$(sub_of "$STORAGE_ACCOUNT_ID")" -g "$(group_of "$STORAGE_ACCOUNT_ID")" --storage-account "$name" -n "$NAME" -o none 2>/dev/null; then
      problem "The account already has a container $NAME. Choose another NAME, or remove that container if it is left over from AppTrace"
    fi
  fi
else ok "A new storage account"; fi

if [[ -n $KEY_VAULT_ID ]]; then
  found=$(show "$KEY_VAULT_ID" 2023-07-01 "[to_string(properties.enableRbacAuthorization || \`false\`), properties.publicNetworkAccess || 'none', properties.networkAcls.defaultAction || 'none'] | join(' ', @)")
  read -r rbac network default <<< "$found" || true
  name=$(last "$KEY_VAULT_ID")
  if [[ -z $found ]]; then problem "Key vault $name wasn't found"
  elif [[ $rbac != true ]]; then problem "Key vault $name uses access policies. It must use Azure role-based access control"
  else
    ok "Key vault $name"; check_assign "$KEY_VAULT_ID" "the key vault"
    note "AppTrace's identity will be able to read and change every secret in $name. A vault of its own is safer, and has no monthly fee"
    closed "$network" "$default" && note "The vault only allows some networks: the environment must be one of them"
  fi
else ok "A new key vault"; fi

if [[ -n $REGISTRATION_CLIENT_ID ]]; then
  found=$(quiet az ad sp show --id "$REGISTRATION_CLIENT_ID" --query "[appDisplayName, to_string(appRoleAssignmentRequired), to_string(length(appRoles[?value=='AppTrace.User']))] | join('|', @)" -o tsv)
  IFS='|' read -r title required roles <<< "$found" || true
  if [[ -z $found ]]; then problem "App registration $REGISTRATION_CLIENT_ID has no enterprise application in this tenant"
  elif [[ $roles == 0 ]]; then problem "App registration $title has no app role AppTrace.User"
  else ok "App registration $title"; [[ $required == true ]] || note "It doesn't require assignment. AppTrace still only lets people with AppTrace.User in"; fi
else ok "A new app registration, without a secret"; fi

[[ $PROBLEMS -eq 0 ]] || die "$PROBLEMS problem(s) to solve first."
echo "No problems found."
