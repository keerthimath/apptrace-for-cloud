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

REPORTS_DIR="${OUTPUT_DIR}/10-reports"
mkdir -p "$REPORTS_DIR"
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

# SECTIONS 1 TO 10: what is in the subscription (with the account from `az login`)
if [ -z "$SUBSCRIPTION" ]; then
  SUBSCRIPTION=$(az account show --query name -o tsv) || { echo "Not logged in. Run: az login"; exit 1; }
fi
log_message "Subscription: $SUBSCRIPTION"
python3 "${ROOT_DIR}/src/collect_inventory.py" "$OUTPUT_DIR" "$SUBSCRIPTION" || exit 1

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
