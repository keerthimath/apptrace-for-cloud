#!/bin/bash
# Is it running, which version, who can reach it. Changes nothing.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: status.sh [--logs] [--settings FILE]   Shows whether AppTrace runs. --logs: also its latest log lines. Changes nothing."; }
common_args "$@"
load_settings; need_app
URL=https://$(app show --query properties.configuration.ingress.fqdn -o tsv)
echo "Address     $URL"
echo "Version     $(app show --query 'properties.template.containers[0].image' -o tsv)"
app show --query "['State       ' , properties.runningStatus] | join('', @)" -o tsv
echo "Can reach   $(app show --query "properties.configuration.ingress.ipSecurityRestrictions[].ipAddressRange | join(', ', @)" -o tsv)"
echo "Running     $(app "replica list" --query 'length(@)' -o tsv 2>/dev/null || echo 0) of 1 (0: asleep, it starts when someone opens it)"
echo "Reports     $(output storageId)"
echo "Tokens      $(output vaultId)"
if [[ " ${REST[*]-} " == *" --logs "* ]]; then
  echo; app "logs show" --tail 50 --format text || echo "No log: AppTrace is asleep."
fi
