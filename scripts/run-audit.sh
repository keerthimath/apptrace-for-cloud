#!/bin/bash
# run-audit.sh - Interactive audit helper menu

clear

echo "╔════════════════════════════════════════════════════════════════╗"
echo "║    Azure Resource Audit                                        ║"
echo "╚════════════════════════════════════════════════════════════════╝"
echo ""
echo "Choose an audit type:"
echo ""
echo "  1) 🚀 Quick Audit (Essential resources - 2-3 min)"
echo "  2) 🔍 Comprehensive Audit (Full analysis - 5-10 min)"
echo "  3) 📋 View Recent Results"
echo "  4) 🔄 Compare Two Audits"
echo "  5) ❌ Exit"
echo ""

read -p "Select option (1-5): " choice

case $choice in
  1)
    echo ""
    echo "Starting quick audit..."
    echo "This will collect essential Azure resources."
    echo ""
    read -p "Continue? (y/n): " confirm
    if [[ $confirm == "y" ]]; then
      ./quick-audit.sh
      echo ""
      read -p "Open results? (y/n): " open
      if [[ $open == "y" ]]; then
        cd quick-audit-* 2>/dev/null && pwd
        ls -la
      fi
    fi
    ;;
    
  2)
    echo ""
    echo "Starting comprehensive audit..."
    echo "This will collect detailed resource information organized by category."
    echo "⏱️  This may take 5-10 minutes."
    echo ""
    read -p "Continue? (y/n): " confirm
    if [[ $confirm == "y" ]]; then
      ./audit-resources.sh
      echo ""
      read -p "Open results? (y/n): " open
      if [[ $open == "y" ]]; then
        cd audit-* 2>/dev/null && pwd
        tree -L 1
      fi
    fi
    ;;
    
  3)
    echo ""
    echo "📂 Recent Audit Results:"
    echo ""
    
    # Find most recent audits
    quick=$(ls -td quick-audit-* 2>/dev/null | head -1)
    comp=$(ls -td audit-* 2>/dev/null | head -1)
    
    if [[ -z "$quick" && -z "$comp" ]]; then
      echo "No audit results found. Run an audit first!"
    else
      if [[ -n "$quick" ]]; then
        echo "📋 Quick Audit:"
        echo "   Directory: $quick"
        echo "   Files: $(find $quick -type f | wc -l)"
        echo "   Size: $(du -sh $quick | cut -f1)"
        echo ""
      fi
      
      if [[ -n "$comp" ]]; then
        echo "📊 Comprehensive Audit:"
        echo "   Directory: $comp"
        echo "   Files: $(find $comp -type f | wc -l)"
        echo "   Size: $(du -sh $comp | cut -f1)"
        echo ""
      fi
      
      echo "Available audit directories:"
      ls -td quick-audit-* audit-* 2>/dev/null | head -10
    fi
    
    echo ""
    read -p "Which audit to view? (enter directory name or 'exit'): " audit_dir
    if [[ $audit_dir != "exit" && -d "$audit_dir" ]]; then
      echo ""
      echo "Opening: $audit_dir"
      echo ""
      cd "$audit_dir"
      echo "📂 Contents:"
      ls -lh
      echo ""
      read -p "View summary? (y/n): " view
      if [[ $view == "y" ]] && [[ -f "10-reports/AUDIT_SUMMARY.txt" ]]; then
        cat 10-reports/AUDIT_SUMMARY.txt
      elif [[ $view == "y" ]]; then
        echo "No summary found. Available files:"
        find . -name "*.txt" | head -10
      fi
    fi
    ;;
    
  4)
    echo ""
    echo "📊 Compare Audits"
    echo ""
    echo "Available audits:"
    echo ""
    audits=($(ls -td quick-audit-* audit-* 2>/dev/null | head -10))
    
    if [[ ${#audits[@]} -lt 2 ]]; then
      echo "Need at least 2 audits to compare."
      echo "Run audits first!"
    else
      i=1
      for audit in "${audits[@]}"; do
        echo "  $i) $audit ($(du -sh $audit | cut -f1))"
        ((i++))
      done
      
      echo ""
      read -p "First audit (number): " first
      read -p "Second audit (number): " second
      
      audit1="${audits[$((first-1))]}"
      audit2="${audits[$((second-1))]}"
      
      if [[ -d "$audit1" && -d "$audit2" ]]; then
        echo ""
        echo "Comparing $audit1 vs $audit2"
        echo ""
        
        # Compare resource counts
        count1=$(cat "$audit1"/*/all-resources.json 2>/dev/null | jq 'length')
        count2=$(cat "$audit2"/*/all-resources.json 2>/dev/null | jq 'length')
        
        echo "Resource Count:"
        echo "  $audit1: $count1"
        echo "  $audit2: $count2"
        echo ""
        
        # Look for differences
        echo "Comparing resource lists..."
        if [[ -f "$audit1"/01-overview/all-resources.txt && -f "$audit2"/01-overview/all-resources.txt ]]; then
          echo ""
          echo "Differences (using diff):"
          diff "$audit1"/01-overview/all-resources.txt "$audit2"/01-overview/all-resources.txt | head -20
        fi
      fi
    fi
    ;;
    
  5)
    echo "👋 Goodbye!"
    exit 0
    ;;
    
  *)
    echo "❌ Invalid option. Exiting."
    exit 1
    ;;
esac

echo ""
echo "Thank you for using Azure Resource Audit!"
echo "📖 For more info, see HOW_TO_RUN_AUDITS.md"
