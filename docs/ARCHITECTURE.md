# Architecture

AppTrace is a set of collectors that write an **audit folder**, generators that turn an audit folder into
static HTML pages, and a small web server for settings, sign-in and serving those pages. Every page is
self-contained (its data is embedded as JSON), so a generated dashboard also opens straight from disk.

```
az login ─► scripts/audit-resources.sh ─► data/audit-YYYYMMDD_HHMMSS/ ─► generators ─► dashboard.html
             (az CLI lists, Section 1-10)     01-overview/ … 12-docs/                 app-dashboard.html
             src/collect_details.py (11)      10-reports/AUDIT_SUMMARY.txt            app-map.html
             src/repo_scan.py (12)            settings-used.json
             src/confluence_scan.py (13)                                    ▲
                                                                            │ serves, adds sign-in,
                                                         src/web_server.py ─┘ settings, subscription picker
```

## Audit folder

| Folder | Written by | Holds |
|---|---|---|
| `01-overview/` | audit script, `collect_details.py` | all resources, resource groups, Resource Graph properties, deployments, subscriptions, child resources (`child-resources.json`) |
| `02-compute/` … `09-databricks/` | audit script, `collect_details.py` | per-type details: web apps and their (sanitised) settings, API Management backends, storage, Key Vaults, identities, role assignments, Defender, Policy, networking, Databricks workspaces and their contents, Databricks billing tags |
| `10-reports/` | audit script, generators | `AUDIT_SUMMARY.txt` (the subscription name is read from here), `app-membership.json` |
| `11-repos/` | `repo_scan.py` | references found in code |
| `12-docs/` | `confluence_scan.py` | references found in Confluence pages |
| `settings-used.json` | generators | the settings the dashboards were built with, so another subscription's audit can be shown with its own settings |
| `.in-progress` | audit script | present while an audit runs (or after it failed); such folders are ignored |

## Modules (`src/`)

| Module | Role |
|---|---|
| `collect_details.py` | Details list commands don't return: Resource Graph, Defender, Policy, app settings (reduced to references), Databricks contents and billing tags, API Management backends and callers, diagnostics, deployments, child resources |
| `resource_details.py` | Turns an audit folder into resource records: categories, environments, settings and **findings** (built-in checks, Defender, Policy, MCSB controls) |
| `azure_refs.py` | Finds references to Azure resources in text (hostnames, Key Vault references, resource IDs, serving endpoints) and secret-looking text; resolves references to resources |
| `app_tags.py` | Tag rules: inherited tags (resource group, parent resource, Databricks workspace) and the levelled app selection (project AND application AND extra filters) |
| `app_links.py` | Which resources belong to the app and why: tags, keywords, settings, identities, network, deployments, code, docs; outside dependencies; edges for the map |
| `app_map.py` | The app as a graph per environment, with cross-environment links, laid out in lanes and drawn with Cytoscape.js |
| `graph_export.py` | The app graph as JSON, GraphML and Mermaid files (`app-graph.*`), from the app map's data |
| `audit_diff.py` | Changes since the previous audit of the same subscription |
| `repo_scan.py` | Clones (shallow) and scans repositories, optionally only some folders |
| `confluence.py`, `confluence_scan.py` | Confluence Data Center / Server client and page / diagram scanner |
| `keychain.py` | Access tokens in the OS credential store |
| `dashboard_ui.py` | Shared page shell, styles and browser scripts; settings snapshots |
| `generate-dashboard-generic.py` | Builds `dashboard.html` (all resources) |
| `generate-app-dashboard-generic.py` | Builds `app-dashboard.html`, `app-map.html` and the `app-graph.*` exports |
| `admin.py` | Owner password, viewer shares, login cookie key, background audit runner |
| `web_server.py` | Flask server: sign-in, roles, settings form, subscription picker, viewer access, connection tests |

## Child resources

Many services hold the parts an app actually uses one level down: model deployments in an AI account, APIs in API
Management, queues in Service Bus. `collect_child_resources` finds them without per-service code:

1. **Which child types**: each resource provider's published metadata (`az provider show`), plus
   `config/child-types.json` for services that don't publish theirs, minus `CHILD_SKIP_RE` (actions, settings,
   infrastructure plumbing, and anything holding secrets or naming people) and the catalog's `skip` list.
2. **Probe, then list**: each type is tried on one resource; types the service answers with a list are then listed
   for every resource of that kind (within a call budget). Refusals are expected and not reported.
3. **Rows**: name, state, created date and a few scalar properties (scrubbed of secrets), plus richer fields for
   known types (model and throughput for deployments; path, backend and routes for APIs).

Children inherit tags and environment from their parent, join the app with it (as strongly as the parent did), and
link whatever their properties point at. On the map, more than 8 children of one type are summed up on the parent.

## Design rules

- **Never store secrets.** Settings, code and pages are reduced to *what they point at*; secret-looking text is
  reported by kind only. Tokens live in the OS credential store.
- **Evidence, not guesses.** Every resource on the app dashboard says why it's there. Weak evidence (name match,
  docs) is labelled as such, and naming-based links on the map are drawn dashed.
- **Compare like with like.** Change tracking only compares data both audits collected, so adding a check doesn't
  produce a wave of "new" findings.
- **Static output.** Generators write plain HTML with embedded data; the server only adds sign-in and settings.

## Tests

`tests/fixtures/contoso.py` writes a small fictional audit folder. The tests run the real collectors' outputs
through linking, the generators, the app map, change tracking, the scanners and the server's sign-in and roles.
They never touch Azure, the network or the real credential store.
