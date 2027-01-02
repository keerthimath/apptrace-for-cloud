# Architecture

AppTrace is a set of collectors that write an **audit folder**, generators that turn an audit folder into
**dashboard data** (JSON), a React web app (`web/`) that shows it, and a Flask server for sign-in, settings and
serving the app and its data.

```
az login ─► scripts/audit-resources.sh ─► data/audit-YYYYMMDD_HHMMSS/ ─► generators ─► dashboard-data.json
             src/collect_inventory.py (1-10)  01-overview/ … 12-docs/                 app-data.json (+ app map)
             src/collect_details.py (11)      10-reports/AUDIT_SUMMARY.txt            app-graph.json/.graphml/.mmd
             src/repo_scan.py (12)            settings-used.json                              │
             src/confluence_scan.py (13)                                                       ▼
                                   web/ (React) ◄── /api/data/all|app ── src/web_server.py (sign-in, roles,
                                   at /ui/all, /ui/app, /ui/map                              settings, picker)
                                   offline copy: web/dist-offline + data ── src/offline_copy.py (owner)
```

## Audit folder

| Folder | Written by | Holds |
|---|---|---|
| `01-overview/` | `collect_inventory.py`, `collect_details.py` | all resources, resource groups, Resource Graph properties, deployments, subscriptions, child resources (`child-resources.json`) |
| `02-compute/` … `09-databricks/` | `collect_inventory.py`, `collect_details.py` | per-type details: web apps and their (sanitised) settings, API Management backends, storage, Key Vaults, identities, role assignments, Defender, Policy, networking, Databricks workspaces and their contents, Databricks billing tags |
| `10-reports/` | audit script, generators | `AUDIT_SUMMARY.txt` (the subscription name is read from here), `app-membership.json` |
| `11-repos/` | `repo_scan.py` | references found in code |
| `12-docs/` | `confluence_scan.py` | references found in Confluence pages |
| `settings-used.json` | generators | the settings the dashboards were built with, so another subscription's audit can be shown with its own settings |
| `.in-progress` | audit script | present while an audit runs (or after it failed); such folders are ignored |

## Modules (`src/`)

| Module | Role |
|---|---|
| `azure_client.py` | The only place that calls Azure's management API: read-only by construction, for whoever its tokens belong to; tokens from `az login` (`CliTokens`) |
| `collect_inventory.py` | What is in the subscription: resources, groups, a list per type (from Resource Graph when a list is refused), role assignments, tag reports |
| `collect_details.py` | Details list commands don't return: Resource Graph, Defender, Policy, app settings (reduced to references), Databricks contents and billing tags, API Management backends and callers, diagnostics, deployments, child resources |
| `resource_details.py` | Turns an audit folder into resource records: categories, environments, settings and **findings** (built-in checks, Defender, Policy, MCSB controls) |
| `azure_refs.py` | Finds references to Azure resources in text (hostnames, Key Vault references, resource IDs, serving endpoints) and secret-looking text; resolves references to resources |
| `app_tags.py` | Tag rules: inherited tags (resource group, parent resource, Databricks workspace) and the levelled app selection (project AND application AND extra filters) |
| `app_links.py` | Which resources belong to the app and why: tags, keywords, settings, identities, network, deployments, code, docs; outside dependencies; edges for the map |
| `app_map.py` | The app as a graph per environment, with cross-environment links, laid out in lanes (drawn by the web app with Cytoscape.js) |
| `graph_export.py` | The app graph as JSON, GraphML and Mermaid files (`app-graph.*`), from the app map's data |
| `audit_diff.py` | Changes since the previous audit of the same subscription |
| `repo_scan.py` | Clones (shallow) and scans repositories, optionally only some folders |
| `confluence.py`, `confluence_scan.py` | Confluence Data Center / Server client and page / diagram scanner |
| `keychain.py` | Access tokens in the OS credential store |
| `dashboard_data.py` | Shared pieces of the dashboard data: header, audit info, posture, changes, app selection, resource list |
| `dashboard_ui.py` | Config and audit-folder helpers, settings snapshots; page shell and styles of the server's own pages |
| `generate-dashboard-generic.py` | Writes `dashboard-data.json` (all resources) |
| `generate-app-dashboard-generic.py` | Writes `app-data.json` (the app's resources, evidence, Confluence and repository results, app map) and the `app-graph.*` exports |
| `offline_copy.py` | The dashboards as one HTML file with an audit's data, opening without a server (owner only) |
| `admin.py` | Owner password, viewer shares, login cookie key, background audit runner |
| `web_server.py` | Flask server: sign-in, roles, subscription picker, viewer access, connection tests; serves `web/dist` at `/ui/` and the data at `/api/data/` |
| `settings_form.py` | The settings form of both servers: HTML, script, and the checks on what it sends |
| `web_data.py` | Loads the two generators for both servers |
| `hosted_server.py` | Hosted mode's own server, for many people. Every route works from the signed-in person and takes no person or folder; a report is only ever picked among those this person may open. Needs an `auth` object for the sign-in |
| `hosted_auth.py` | Hosted mode's Entra sign-in with MSAL: sessions and tokens in memory only, one tenant, app role `AppTrace.User` required, managed identity instead of a client secret |
| `hosted_store.py` | Hosted mode's reports (checked against the person on every read, never returned after 30 days), each person's settings, and shares |
| `hosted_azure.py` | Where those are kept: blob storage and Key Vault through the app's managed identity, or a folder and memory when trying it out |
| `hosted_scan.py` | Hosted mode's way into repositories and wikis: https only, no redirects, no private networks unless allowed, tokens only to the host they were saved for |
| `hosted_jobs.py` | Hosted mode's audit queue: one per person, two at a time. Every Azure call asks the job for its token, so a stopped job can't make another |
| `hosted_page.py` | Hosted mode's own pages: Reports, New audit, Share reports, invitation, How AppTrace works |

`infra/` holds hosted mode's container image, Azure template (Bicep, with a module for each thing that can be new or reused), the scripts to install and run it, and the guide. `.dockerignore` lists what
may go into the image; everything else, such as `data/`, stays out.

## Web app (`web/`)

Vite, React and TypeScript, versions pinned in `web/package-lock.json`. `npm run build` writes two builds:

- `web/dist/`: served by Flask at `/ui/`. The pages (`all`, `app`, `map`) fetch `/api/data/all` and `/api/data/app`;
  each response says the reader's role and whether exports are allowed, and the server refuses export downloads to
  viewers. The app map (Cytoscape.js) is a separate chunk loaded only on the map page.
- `web/dist-offline/index.html`: the same app in one file, the template `offline_copy.py` puts an audit's data into
  (`window.__APPTRACE_DATA__`); it then uses hash routes (`#all`, `#app`, `#map`) and fetches nothing.

| Path | Role |
|---|---|
| `src/App.tsx` | Loads the data, picks the page, sign-in redirect |
| `src/components/Shell.tsx` | Top bar: pages, subscription picker, theme, account menu (offline copy for the owner) |
| `src/components/ResourceList.tsx` | Summary, findings, filters, grouping, rows and detail panels, CSV and print-to-PDF |
| `src/components/Sections.tsx` | Changes since the last audit, app selection, access gaps, Confluence, repositories |
| `src/components/AppMap.tsx` | The app map: one environment at a time, focus, search, cross-environment links, PNG, graph downloads |
| `src/types.ts` | The data's shape, matching `dashboard_data.py` and the generators |

Releases ship both builds in `apptrace-for-cloud-<version>.tar.gz` (`.github/workflows/release.yml`), so running
AppTrace needs no Node.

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
- **Data, then views.** Generators write plain JSON with no HTML in it (a span in `backticks` is shown as code);
  the web app only displays it. The server decides who gets which data and downloads.

## Tests

`tests/fixtures/contoso.py` writes a small fictional audit folder. The tests run the real collectors' outputs
through linking, the generators, the app map, change tracking, the scanners and the server's sign-in and roles.
They never touch Azure, the network or the real credential store. The web app's tests (Vitest, `web/src/test/`)
render the pages from the same fictional audit, written to JSON by `tests/make_web_fixtures.py`.
