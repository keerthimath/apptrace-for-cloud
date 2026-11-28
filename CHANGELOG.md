# Changelog

## Unreleased

- **App graph export**: `app-graph.json`, `app-graph.graphml` and `app-graph.mmd` (Mermaid) next to the app map, with
  each resource's evidence and cross-environment links marked. The owner downloads them from the app map; viewers
  don't (like the other exports).

## 0.1.0 (2026-11-28)

First public release.

- Audit a subscription with your `az login`: resources, settings, role assignments, Resource Graph, Defender for
  Cloud, Azure Policy, Databricks workspace contents (and, without workspace access, serving endpoints and jobs
  from billing tags), API Management backends and callers.
- **What's inside resources**: model deployments, APIs and their routes, queues, event hubs, databases, slots,
  endpoints, pipelines and linked services, found generically from each service's published child types plus
  `config/child-types.json`. Children inherit their parent's tags and environment, get their own checks (preview
  models, APIs without a subscription key, non-production routes on a production API) and link what they point at.
- **All resources** dashboard: findings (built-in checks with Microsoft cloud security benchmark controls,
  Defender, Policy), filters, grouping, CSV and PDF export of the expanded groups.
- **Application** dashboard: resources chosen by tags (project AND application AND extra filters, with inherited
  tags), keywords, settings, identities, network, deployments, code and Confluence; evidence for every resource;
  outside-the-subscription dependencies; cross-environment links; changes since the last audit.
- **App map**: the app as a diagram, one environment at a time.
- Code repository scan (Azure DevOps, GitHub, local folders; optional folders/files) and Confluence Data Center
  scan (spaces, pages with child pages, keyword search, draw.io / Gliffy diagrams), each with a "what it added"
  summary.
- Web server: owner and per-subscription viewer passwords, settings, subscription picker, background audits,
  light/dark theme. Listens on localhost by default; `--lan` and `--cert/--key` for network and HTTPS.
