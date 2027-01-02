#!/bin/bash
# Goes back to an earlier image. Settings, reports and everything else in Azure stay as they are.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: rollback.sh [TAG] [--yes] [--settings FILE]   Without TAG: lists the images you can go back to."; }
common_args "$@"
TAG=${REST[0]:-}
load_settings; need_app
REGISTRY=$(registry_id)
NOW=$(app show --query 'properties.template.containers[0].image' -o tsv)
if [[ -z $TAG ]]; then
  echo "Running now: $NOW"; echo "In the registry, newest first:"
  az acr repository show-tags --subscription "$(sub_of "$REGISTRY")" -n "$(last "$REGISTRY")" --repository apptrace --orderby time_desc --detail --query '[].{Tag:name,Built:createdTime}' -o table
  exit
fi
[[ $TAG =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]] || die "That isn't a tag."
az acr repository show --subscription "$(sub_of "$REGISTRY")" -n "$(last "$REGISTRY")" --image "apptrace:$TAG" -o none 2>/dev/null || die "There is no image apptrace:$TAG in $(last "$REGISTRY")."
echo "From  $NOW"; echo "To    ${NOW%:*}:$TAG"
echo "Everyone is signed out and running audits stop. Reports and settings stay."
confirm rollback
app update --image "${NOW%:*}:$TAG" -o none
echo "Done. Check it with: infra/scripts/status.sh"
