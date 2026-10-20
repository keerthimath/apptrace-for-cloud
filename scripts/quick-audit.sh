#!/bin/bash
# quick-audit.sh - Fast resource discovery
# Use this for quick scanning instead of comprehensive audit

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# Subscription: $AZURE_SUBSCRIPTION, else subscription.name in config/config.json, else the current az subscription.
SUBSCRIPTION="${AZURE_SUBSCRIPTION:-$(jq -r '.subscription.name // empty' "${ROOT_DIR}/config/config.json" 2>/dev/null)}"
TIMESTAMP=$(date +%Y%m%d_%H%M%S)
OUTPUT_DIR="./quick-audit-${TIMESTAMP}"

# Create output directory
mkdir -p "$OUTPUT_DIR"

echo "🚀 Starting quick resource audit..."
echo "📁 Output: $OUTPUT_DIR"
echo ""

# Set subscription
[ -n "$SUBSCRIPTION" ] && az account set --subscription "$SUBSCRIPTION"

# Overview
echo "📋 Overview..."
az resource list --output json > "$OUTPUT_DIR/all-resources.json"
az resource list --output table > "$OUTPUT_DIR/all-resources.txt"

# Azure OpenAI
echo "🤖 Azure OpenAI..."
az cognitiveservices account list --output json | jq '. | map(select(.kind == "OpenAI"))' > "$OUTPUT_DIR/openai.json"
az cognitiveservices account list --output json | jq -r '.[] | select(.kind == "OpenAI") | "\(.name) - \(.location)"' > "$OUTPUT_DIR/openai.txt"
[ ! -s "$OUTPUT_DIR/openai.txt" ] && echo "No Azure OpenAI resources found" > "$OUTPUT_DIR/openai.txt"

# Databricks
echo "🧬 Databricks..."
az resource list --resource-type Microsoft.Databricks/workspaces --output json > "$OUTPUT_DIR/databricks.json"
az resource list --resource-type Microsoft.Databricks/workspaces --output table > "$OUTPUT_DIR/databricks.txt"

# Storage
echo "💾 Storage..."
az storage account list --output json > "$OUTPUT_DIR/storage-accounts.json"
az storage account list --output table > "$OUTPUT_DIR/storage-accounts.txt"

az sql server list --output json > "$OUTPUT_DIR/sql-servers.json"
az sql server list --output table > "$OUTPUT_DIR/sql-servers.txt"

az cosmosdb list --output json > "$OUTPUT_DIR/cosmos-db.json"
az cosmosdb list --output table > "$OUTPUT_DIR/cosmos-db.txt"

# Compute
echo "⚙️  Compute..."
az webapp list --output json > "$OUTPUT_DIR/web-apps.json"
az webapp list --output table > "$OUTPUT_DIR/web-apps.txt"

az functionapp list --output json > "$OUTPUT_DIR/function-apps.json"
az functionapp list --output table > "$OUTPUT_DIR/function-apps.txt"

# Messaging
echo "📨 Messaging..."
az servicebus namespace list --output json > "$OUTPUT_DIR/service-bus.json"
az servicebus namespace list --output table > "$OUTPUT_DIR/service-bus.txt"

az eventhubs namespace list --output json > "$OUTPUT_DIR/event-hubs.json"
az eventhubs namespace list --output table > "$OUTPUT_DIR/event-hubs.txt"

# Security
echo "🔐 Security..."
az keyvault list --output json > "$OUTPUT_DIR/key-vaults.json"
az keyvault list --output table > "$OUTPUT_DIR/key-vaults.txt"

# Monitoring
echo "📊 Monitoring..."
az monitor app-insights component list --output json > "$OUTPUT_DIR/app-insights.json"
az monitor app-insights component list --output table > "$OUTPUT_DIR/app-insights.txt"

# Resource Groups
echo "📂 Resource Groups..."
az group list --output json > "$OUTPUT_DIR/resource-groups.json"
az group list --output table > "$OUTPUT_DIR/resource-groups.txt"

# Tagging
echo "🏷️  Tagging audit..."
az resource list --output json | jq '.[] | select(.tags == null) | {name, type}' > "$OUTPUT_DIR/untagged-resources.json"

# Summary
echo ""
echo "✓ Quick audit complete!"
echo ""
echo "📁 Results saved to: $OUTPUT_DIR"
echo "📊 Total files: $(find "$OUTPUT_DIR" -type f | wc -l)"
echo "💾 Size: $(du -sh "$OUTPUT_DIR" | cut -f1)"
echo ""
echo "📂 Files created:"
ls -lh "$OUTPUT_DIR" | tail -n +2 | awk '{print "  " $9}'
echo ""
echo "✨ View results: cd $OUTPUT_DIR && cat all-resources.txt"
