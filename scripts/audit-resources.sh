#!/bin/bash
# audit-resources.sh
# Comprehensive audit of all resources in subscription with organized output folders

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG_FILE="${ROOT_DIR}/config/config.json"

# Subscription: $AZURE_SUBSCRIPTION, else subscription.name in config/config.json,
# else whatever subscription az is currently set to.
SUBSCRIPTION="${AZURE_SUBSCRIPTION:-$(jq -r '.subscription.name // empty' "$CONFIG_FILE" 2>/dev/null)}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
OUTPUT_DIR="${ROOT_DIR}/data/audit-${TIMESTAMP}"

# Define folder structure
OVERVIEW_DIR="${OUTPUT_DIR}/01-overview"
COMPUTE_DIR="${OUTPUT_DIR}/02-compute"
AI_ML_DIR="${OUTPUT_DIR}/03-ai-ml"
STORAGE_DIR="${OUTPUT_DIR}/04-storage"
MESSAGING_DIR="${OUTPUT_DIR}/05-messaging"
SECURITY_DIR="${OUTPUT_DIR}/06-security"
MONITORING_DIR="${OUTPUT_DIR}/07-monitoring"
NETWORKING_DIR="${OUTPUT_DIR}/08-networking"
DATABRICKS_DIR="${OUTPUT_DIR}/09-databricks"
REPORTS_DIR="${OUTPUT_DIR}/10-reports"

# Create all directories
mkdir -p "$OVERVIEW_DIR" "$COMPUTE_DIR" "$AI_ML_DIR" "$STORAGE_DIR" "$MESSAGING_DIR" \
         "$SECURITY_DIR" "$MONITORING_DIR" "$NETWORKING_DIR" "$DATABRICKS_DIR" "$REPORTS_DIR"
# Dashboards and the web server ignore this audit until it finishes successfully.
touch "${OUTPUT_DIR}/.in-progress"

# Initialize audit summary file
SUMMARY_FILE="${REPORTS_DIR}/AUDIT_SUMMARY.txt"
echo "Azure Resource Audit Summary" > "$SUMMARY_FILE"
echo "=============================" >> "$SUMMARY_FILE"
echo "Subscription: $SUBSCRIPTION" >> "$SUMMARY_FILE"
echo "Audit Date: $(date)" >> "$SUMMARY_FILE"
echo "Output Directory: $OUTPUT_DIR" >> "$SUMMARY_FILE"
echo "" >> "$SUMMARY_FILE"

log_message() {
  echo "$1"
  echo "$1" >> "$SUMMARY_FILE"
}

log_message "Starting comprehensive resource audit..."

# Set subscription
if [ -n "$SUBSCRIPTION" ]; then
  az account set --subscription "$SUBSCRIPTION" || { echo "Could not select subscription '$SUBSCRIPTION'"; exit 1; }
else
  SUBSCRIPTION=$(az account show --query name -o tsv) || { echo "Not logged in. Run: az login"; exit 1; }
fi
log_message "Subscription: $SUBSCRIPTION"
ALL_RESOURCES="${OVERVIEW_DIR}/all-resources.json"

# ============================================================================
# SECTION 1: OVERVIEW
# ============================================================================
log_message ""
log_message "--- SECTION 1: OVERVIEW ---"

log_message "Exporting all resources..."
az resource list --output json > "${OVERVIEW_DIR}/all-resources.json"
az resource list --output table > "${OVERVIEW_DIR}/all-resources.txt"

log_message "Analyzing resources by type..."
jq 'group_by(.type) | map({type: .[0].type, count: length, resources: map(.name)})' "$ALL_RESOURCES" > "${OVERVIEW_DIR}/resources-by-type.json"
jq -r 'group_by(.type) | .[] | "\(.[] | .type) (Count: \(length))\n\(.[] | .name)" | @text' "$ALL_RESOURCES" > "${OVERVIEW_DIR}/resources-by-type.txt"

log_message "Exporting resource groups..."
az group list --output json > "${OVERVIEW_DIR}/resource-groups.json"
az group list --output table > "${OVERVIEW_DIR}/resource-groups.txt"

# ============================================================================
# SECTION 2: COMPUTE RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 2: COMPUTE RESOURCES ---"

log_message "Collecting App Service Plans..."
az appservice plan list --output json > "${COMPUTE_DIR}/app-service-plans.json"
az appservice plan list --output table > "${COMPUTE_DIR}/app-service-plans.txt"

log_message "Collecting Web Apps..."
az webapp list --output json > "${COMPUTE_DIR}/web-apps.json"
az webapp list --query "[].{name:name, resourceGroup:resourceGroup, state:state, host:defaultHostName}" --output table > "${COMPUTE_DIR}/web-apps.txt"

log_message "Collecting Function Apps..."
az functionapp list --output json > "${COMPUTE_DIR}/function-apps.json"
az functionapp list --query "[].{name:name, resourceGroup:resourceGroup, state:state, host:defaultHostName}" --output table > "${COMPUTE_DIR}/function-apps.txt"

log_message "Collecting Container Instances..."
# Without the values of environment variables, which can be secrets.
(set -o pipefail; az container list --output json 2>/dev/null \
  | jq 'map(del(.containers[]?.environmentVariables[]? | .value, .secureValue) | del(.initContainers[]?.environmentVariables[]? | .value, .secureValue))' \
  > "${COMPUTE_DIR}/container-instances.json") || echo "No Container Instances found" >> "${COMPUTE_DIR}/container-instances.txt"
az container list --output table > "${COMPUTE_DIR}/container-instances.txt" 2>/dev/null || echo "No Container Instances found" >> "${COMPUTE_DIR}/container-instances.txt"

# ============================================================================
# SECTION 3: AI & ML RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 3: AI & ML RESOURCES ---"

log_message "Collecting Azure OpenAI resources..."
az cognitiveservices account list --output json | jq '. | map(select(.kind == "OpenAI"))' > "${AI_ML_DIR}/openai-resources.json"
az cognitiveservices account list --output json | jq -r '.[] | select(.kind == "OpenAI") | "\(.name) (\(.id))"' > "${AI_ML_DIR}/openai-resources.txt"
[ ! -s "${AI_ML_DIR}/openai-resources.txt" ] && echo "No Azure OpenAI resources found" > "${AI_ML_DIR}/openai-resources.txt"

log_message "Collecting all Cognitive Services..."
az cognitiveservices account list --output json > "${AI_ML_DIR}/cognitive-services.json"
az cognitiveservices account list --output table > "${AI_ML_DIR}/cognitive-services.txt"

# ============================================================================
# SECTION 4: STORAGE RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 4: STORAGE RESOURCES ---"

log_message "Collecting Storage Accounts..."
az storage account list --output json > "${STORAGE_DIR}/storage-accounts.json"
az storage account list --output table > "${STORAGE_DIR}/storage-accounts.txt"

log_message "Collecting SQL Servers..."
az sql server list --output json > "${STORAGE_DIR}/sql-servers.json"
az sql server list --output table > "${STORAGE_DIR}/sql-servers.txt"

log_message "Collecting Cosmos DB Accounts..."
az cosmosdb list --output json > "${STORAGE_DIR}/cosmos-accounts.json"
az cosmosdb list --output table > "${STORAGE_DIR}/cosmos-accounts.txt"

log_message "Collecting Blob Storage details..."
az storage account list --output json | jq -r '.[].name' | while read account; do
  echo "=== Storage Account: $account ===" >> "${STORAGE_DIR}/storage-accounts-details.txt"
  az storage container list --account-name "$account" --output table >> "${STORAGE_DIR}/storage-accounts-details.txt" 2>/dev/null || echo "Could not list containers" >> "${STORAGE_DIR}/storage-accounts-details.txt"
  echo "" >> "${STORAGE_DIR}/storage-accounts-details.txt"
done

# ============================================================================
# SECTION 5: MESSAGING SERVICES
# ============================================================================
log_message ""
log_message "--- SECTION 5: MESSAGING SERVICES ---"

log_message "Collecting Service Bus Namespaces..."
az servicebus namespace list --output json > "${MESSAGING_DIR}/service-bus-namespaces.json"
az servicebus namespace list --output table > "${MESSAGING_DIR}/service-bus-namespaces.txt"

log_message "Collecting Event Hub Namespaces..."
az eventhubs namespace list --output json > "${MESSAGING_DIR}/event-hub-namespaces.json"
az eventhubs namespace list --output table > "${MESSAGING_DIR}/event-hub-namespaces.txt"

log_message "Collecting Service Bus Queue details..."
az servicebus namespace list --output json | jq -r '.[].name' | while read namespace; do
  RG=$(az servicebus namespace show --name "$namespace" --output json | jq -r '.resourceGroup')
  echo "=== Service Bus Namespace: $namespace (RG: $RG) ===" >> "${MESSAGING_DIR}/service-bus-queues.txt"
  az servicebus queue list --resource-group "$RG" --namespace-name "$namespace" --output table >> "${MESSAGING_DIR}/service-bus-queues.txt" 2>/dev/null || echo "Could not list queues" >> "${MESSAGING_DIR}/service-bus-queues.txt"
  echo "" >> "${MESSAGING_DIR}/service-bus-queues.txt"
done

log_message "Collecting Service Bus Topic details..."
az servicebus namespace list --output json | jq -r '.[].name' | while read namespace; do
  RG=$(az servicebus namespace show --name "$namespace" --output json | jq -r '.resourceGroup')
  echo "=== Service Bus Namespace: $namespace (RG: $RG) ===" >> "${MESSAGING_DIR}/service-bus-topics.txt"
  az servicebus topic list --resource-group "$RG" --namespace-name "$namespace" --output table >> "${MESSAGING_DIR}/service-bus-topics.txt" 2>/dev/null || echo "Could not list topics" >> "${MESSAGING_DIR}/service-bus-topics.txt"
  echo "" >> "${MESSAGING_DIR}/service-bus-topics.txt"
done

# ============================================================================
# SECTION 6: SECURITY RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 6: SECURITY RESOURCES ---"

log_message "Collecting Key Vaults..."
az keyvault list --output json > "${SECURITY_DIR}/key-vaults.json"
az keyvault list --output table > "${SECURITY_DIR}/key-vaults.txt"

log_message "Collecting RBAC Role Assignments..."
# --all includes assignments on resource groups and individual resources, not just the subscription.
az role assignment list --all --output json > "${SECURITY_DIR}/rbac-assignments.json"
jq -r '.[] | "\(.principalName // .principalId)\t\(.roleDefinitionName)\t\(.scope)"' "${SECURITY_DIR}/rbac-assignments.json" > "${SECURITY_DIR}/rbac-assignments.txt"

log_message "Collecting User Assigned Managed Identities..."
az identity list --output json > "${SECURITY_DIR}/user-assigned-identities.json"
az identity list --output table > "${SECURITY_DIR}/user-assigned-identities.txt"

# ============================================================================
# SECTION 7: MONITORING RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 7: MONITORING RESOURCES ---"

log_message "Collecting Log Analytics Workspaces..."
az monitor log-analytics workspace list --output json > "${MONITORING_DIR}/log-analytics-workspaces.json"
az monitor log-analytics workspace list --output table > "${MONITORING_DIR}/log-analytics-workspaces.txt"

# ============================================================================
# SECTION 8: NETWORKING RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 8: NETWORKING RESOURCES ---"

log_message "Collecting Virtual Networks..."
az network vnet list --output json > "${NETWORKING_DIR}/vnets.json"
az network vnet list --output table > "${NETWORKING_DIR}/vnets.txt"

log_message "Collecting Private Endpoints..."
az network private-endpoint list --output json > "${NETWORKING_DIR}/private-endpoints.json"
az network private-endpoint list --output table > "${NETWORKING_DIR}/private-endpoints.txt"

log_message "Collecting Network Security Groups..."
az network nsg list --output json > "${NETWORKING_DIR}/network-security-groups.json"
az network nsg list --output table > "${NETWORKING_DIR}/network-security-groups.txt"

log_message "Collecting Public IPs..."
az network public-ip list --output json > "${NETWORKING_DIR}/public-ips.json"
az network public-ip list --output table > "${NETWORKING_DIR}/public-ips.txt"

# ============================================================================
# SECTION 9: DATABRICKS RESOURCES
# ============================================================================
log_message ""
log_message "--- SECTION 9: DATABRICKS RESOURCES ---"

log_message "Collecting Databricks Workspaces..."
az resource list --resource-type Microsoft.Databricks/workspaces --output json > "${DATABRICKS_DIR}/databricks-workspaces.json"
az resource list --resource-type Microsoft.Databricks/workspaces --output table > "${DATABRICKS_DIR}/databricks-workspaces.txt"

# ============================================================================
# SECTION 10: TAGGING & COMPLIANCE AUDIT
# ============================================================================
log_message ""
log_message "--- SECTION 10: TAGGING & COMPLIANCE AUDIT ---"

log_message "Auditing resource tags..."
jq '[.[] | {name, type, tags}]' "$ALL_RESOURCES" > "${REPORTS_DIR}/all-resources-with-tags.json"

log_message "Finding untagged resources..."
jq -r '.[] | select((.tags // {}) == {}) | "\(.name) (\(.type))"' "$ALL_RESOURCES" > "${REPORTS_DIR}/untagged-resources.txt"
jq '[.[] | select((.tags // {}) == {}) | {name, type, resourceGroup}]' "$ALL_RESOURCES" > "${REPORTS_DIR}/untagged-resources.json"

log_message "Tag compliance analysis..."
jq '
  group_by((.tags // {}) | keys | sort) |
  map({
    tags: .[0].tags,
    count: length,
    resources: map(.name)
  })
'  "$ALL_RESOURCES" > "${REPORTS_DIR}/tag-analysis.json"

# ============================================================================
# SECTION 11: DETAILS AND APP LINKS
# ============================================================================
log_message ""
log_message "--- SECTION 11: DETAILS AND APP LINKS ---"
log_message "Collecting app settings, Key Vault, SQL, App Insights, diagnostics and deployments..."
python3 "${ROOT_DIR}/src/collect_details.py" "$OUTPUT_DIR"

# ============================================================================
# SECTION 12: CODE REPOSITORIES
# ============================================================================
if [ "$(jq '.application.repositories // [] | length' "$CONFIG_FILE" 2>/dev/null || echo 0)" -gt 0 ]; then
  log_message ""
  log_message "--- SECTION 12: CODE REPOSITORIES ---"
  python3 "${ROOT_DIR}/src/repo_scan.py" "$OUTPUT_DIR"
fi

# ============================================================================
# SECTION 13: CONFLUENCE
# ============================================================================
if [ -n "$(jq -r '.application.confluence.url // empty' "$CONFIG_FILE" 2>/dev/null)" ]; then
  log_message ""
  log_message "--- SECTION 13: CONFLUENCE ---"
  python3 "${ROOT_DIR}/src/confluence_scan.py" "$OUTPUT_DIR" || log_message "Confluence scan failed; continuing"
fi

# ============================================================================
# DASHBOARDS
# ============================================================================
log_message ""
log_message "Building dashboard data..."
python3 "${ROOT_DIR}/src/generate-dashboard-generic.py" "$OUTPUT_DIR" || exit 1
python3 "${ROOT_DIR}/src/generate-app-dashboard-generic.py" "$OUTPUT_DIR" || exit 1
rm -f "${OUTPUT_DIR}/.in-progress"

# ============================================================================
# FINAL SUMMARY
# ============================================================================
log_message ""
log_message "✓ Audit complete!"
log_message ""
log_message "Results saved to: $OUTPUT_DIR"
log_message ""
log_message "Directory Structure:"
find "$OUTPUT_DIR" -type f | sort >> "$SUMMARY_FILE"

log_message ""
log_message "File Summary:"
echo "" >> "$SUMMARY_FILE"
echo "Total files created: $(find "$OUTPUT_DIR" -type f | wc -l)" >> "$SUMMARY_FILE"
echo "Total disk usage: $(du -sh "$OUTPUT_DIR" | cut -f1)" >> "$SUMMARY_FILE"

# Display summary
echo ""
echo "╔════════════════════════════════════════════╗"
echo "║ ✓ AUDIT COMPLETE                           ║"
echo "╚════════════════════════════════════════════╝"
echo ""
echo "📁 Output Directory: $OUTPUT_DIR"
echo "📊 Total Files: $(find "$OUTPUT_DIR" -type f | wc -l)"
echo "💾 Disk Usage: $(du -sh "$OUTPUT_DIR" | cut -f1)"
echo ""
echo "📂 Folder Structure:"
tree -L 2 "$OUTPUT_DIR" 2>/dev/null || find "$OUTPUT_DIR" -type d | sort | sed 's|[^/]*/|  |g'
echo ""
echo "📋 Summary Report: $SUMMARY_FILE"
echo ""
echo "✨ To view the dashboards: ./start-dashboard.sh, then open http://localhost:8000/ui/all"
echo "   Offline copy (one HTML file, holds the whole inventory): python3 src/offline_copy.py \"$OUTPUT_DIR\""
