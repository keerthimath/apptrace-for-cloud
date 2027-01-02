#!/bin/bash
# Who can sign in to AppTrace. Changes Entra, so it needs a role such as Cloud Application Administrator.
source "$(dirname "$0")/common.sh"
usage() {
  cat <<'TEXT'
Usage: people.sh list
       people.sh add PERSON       an email, or the object ID of a user or group (groups need Entra ID P1)
       people.sh remove PERSON
  Also: --yes, --settings FILE
TEXT
}
common_args "$@"
set -- ${REST[@]+"${REST[@]}"}
ACTION=${1:-list} PERSON=${2:-}
[[ $ACTION == list || ( ( $ACTION == add || $ACTION == remove ) && $PERSON =~ ^[A-Za-z0-9_.@#+-]+$ ) ]] || { usage >&2; exit 2; }
load_settings; need_app
CLIENT=$(client_id)
SERVICE=$(az ad sp show --id "$CLIENT" --query id -o tsv)
ROLE=$(az ad sp show --id "$CLIENT" --query "appRoles[?value=='AppTrace.User'].id | [0]" -o tsv)
URL=https://graph.microsoft.com/v1.0/servicePrincipals/$SERVICE/appRoleAssignedTo

if [[ $ACTION == list ]]; then
  az rest --method get --url "$URL?\$top=999" --query "value[?appRoleId=='$ROLE'].{Name:principalDisplayName,Kind:principalType,ObjectId:principalId}" -o table
  exit
fi
ID=$(person_id "$PERSON")
ENTRY=$(az rest --method get --url "$URL?\$top=999" --query "value[?appRoleId=='$ROLE' && principalId=='$ID'].id | [0]" -o tsv)
if [[ $ACTION == add ]]; then
  [[ -z $ENTRY ]] || { echo "$PERSON can already sign in."; exit; }
  echo "$PERSON will be able to sign in to AppTrace ($NAME)."; confirm add
  az rest --method post --url "$URL" --body "{\"principalId\":\"$ID\",\"resourceId\":\"$SERVICE\",\"appRoleId\":\"$ROLE\"}" -o none
  echo "Added. Also add them to PEOPLE in $SETTINGS, so a new installation has them too."
else
  [[ -n $ENTRY ]] || { echo "$PERSON has no access of their own. They may have it through a group."; exit; }
  echo "$PERSON won't be able to sign in to AppTrace ($NAME) any more. Their reports are deleted after 30 days."; confirm remove
  az rest --method delete --url "$URL/$ENTRY" -o none
  echo "Removed. Take them out of PEOPLE in $SETTINGS, or the next deployment adds them again."
  echo "If they are signed in now, end that with: infra/scripts/restart.sh"
fi
