#!/bin/bash
# Restarts AppTrace: signs everyone out and stops running audits. Reports and settings stay.
source "$(dirname "$0")/common.sh"
usage() { echo "Usage: restart.sh [--yes] [--settings FILE]   Restarts AppTrace: signs everyone out and stops running audits."; }
common_args "$@"
load_settings; need_app
echo "This signs everyone out of AppTrace ($NAME) and stops running audits. Reports and settings stay."
confirm restart
az containerapp revision restart --subscription "$SUB_ID" -g "$RESOURCE_GROUP" -n "$NAME" --revision "$(app show --query properties.latestReadyRevisionName -o tsv)" -o none
echo "Restarted."
