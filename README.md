<p><img src="docs/images/logo.svg" alt="" width="56" height="56"></p>

# AppTrace for Cloud

[![CI](https://github.com/keerthimath/apptrace-for-cloud/actions/workflows/ci.yml/badge.svg)](https://github.com/keerthimath/apptrace-for-cloud/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-blue)

**Audit a cloud subscription and work out which resources an application really uses, and why.**
Today it audits **Microsoft Azure** subscriptions.

AppTrace reads a subscription with your own `az login`, checks every resource's settings, adds Defender for
Cloud and Azure Policy findings, and then reconstructs an application from evidence: its tags, the app settings
and identities of its web apps, network links, deployments, code repositories and Confluence pages. The result is
a set of dashboards and a dependency map (a small React web app) served by a local web server with sign-in.

Everything runs on your machine. Nothing is sent anywhere except the read-only calls to Azure (and, if you
configure them, Azure DevOps, git and Confluence). Secret values are never written to disk.

**For a team (preview):** [`infra/`](infra/README.md) installs a hosted version in your own Azure. People sign in with Microsoft
Entra ID, audits run with their own access, and each person sees only their own reports unless they share them.

The idea behind it, and how to try it by hand: [Every Resource Needs a Reason](https://keerthimath.github.io/blog/every-resource-needs-a-reason/).

> Not affiliated with or endorsed by Microsoft. "Azure" is a trademark of Microsoft Corporation.

| Full inventory | Application inventory | Dependency map |
|---|---|---|
| [![Full inventory](docs/images/all-resources.png)](docs/images/all-resources.png) | [![Application inventory](docs/images/app-dashboard.png)](docs/images/app-dashboard.png) | [![Dependency map](docs/images/app-map.png)](docs/images/app-map.png) |

<sub>Screenshots use the fictional test data in `tests/fixtures/contoso.py`.</sub>

## What you get

- **Full inventory**: every resource with its settings, tags, role assignments and findings: built-in checks
  tagged with [Microsoft cloud security benchmark](https://learn.microsoft.com/security/benchmark/azure/) controls,
  Defender for Cloud recommendations and Azure Policy non-compliance. Filter, group, and export the expanded groups
  to CSV or PDF.
- **Application inventory**: only the app's resources, each with **why it's in the app** (tag, setting, identity, network,
  deployment, code, docs or name), what changed since the last audit, what the app depends on **outside the
  subscription**, and links between environments (a QA app calling a production API) flagged as findings.
- **Dependency map**: the app as a diagram, one environment at a time, with cross-environment links drawn in red.
- **App graph export**: the same graph as `app-graph.json`, `app-graph.graphml` (Gephi, yEd, Neo4j, NetworkX) and
  `app-graph.mmd` (Mermaid, for wikis and pull requests), written next to the dependency map and downloadable from it by the
  owner. Each resource keeps its evidence; cross-environment links are marked.
- **What's inside each resource**: model deployments in AI / Foundry accounts, APIs and their routes in API
  Management, queues and topics, event hubs, databases, slots, ML endpoints, Data Factory pipelines and linked
  services, and any other child type a service publishes. They're searchable (e.g. by route), get their own checks,
  and link what they point at. Services that don't publish their child types are listed in
  `config/child-types.json`; add a line there to cover a new one.
- **Databricks**: serving endpoints, clusters, jobs, warehouses, pipelines and apps inside each workspace, with
  checks for always-on compute, oversized jobs and production catalogs reachable from non-production workspaces.
  Without workspace access, endpoints and jobs are still found from Azure billing tags.
- **Code and docs**: scans Azure DevOps / GitHub repositories (optionally only some folders) and Confluence Data
  Center pages for references to resources, with a "what it added" summary so you can see whether they helped.
- **Web server**: sign-in with an owner password and per-subscription viewer passwords, a settings form that runs
  audits in the background, and a picker to switch between audited subscriptions.

## Requirements

- macOS or Linux (Windows through WSL), with `bash`, `git` and [`jq`](https://jqlang.github.io/jq/)
- Python **3.12** or newer
- Node.js 22 or newer **only to build the web app from source**; the release archive has it built
- [Azure CLI](https://learn.microsoft.com/cli/azure/install-azure-cli), signed in with `az login`
- **Reader** on the subscription. More access unlocks more:

| Access | Unlocks |
|---|---|
| Reader | Resources, Resource Graph, role assignments, Defender for Cloud, Azure Policy |
| `Microsoft.Web/sites/config/list/action` (e.g. Website Contributor) | What web and function apps connect to, from their app settings |
| Cost Management Reader | Databricks serving endpoints and jobs from billing tags, when workspaces can't be read |
| A user in each Databricks workspace | Workspace contents (endpoints, jobs, clusters, catalogs…) |
| Read access to the app's repositories / Confluence spaces | Code and documentation evidence |

Missing access never stops an audit: the dashboards show it as an "access gaps" note.

## Quick start

Download `apptrace-for-cloud-<version>.tar.gz` from the [latest release](https://github.com/keerthimath/apptrace-for-cloud/releases/latest)
(it includes the built web app), then:

```bash
tar -xzf apptrace-for-cloud-*.tar.gz && cd apptrace-for-cloud-*/
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements.txt

az login
python src/admin.py set-password          # the owner password for the web pages
./start-dashboard.sh                      # http://localhost:8000
```

From a git clone instead, build the web app once (and after pulling changes to `web/`):

```bash
git clone https://github.com/keerthimath/apptrace-for-cloud.git && cd apptrace-for-cloud
(cd web && npm ci && npm run build)       # writes web/dist and web/dist-offline
```

Sign in, pick a subscription under **Settings**, choose the app (optional) and **Save and run audit**. The audit
runs in the background (a few minutes for a typical subscription) and the dashboards update when it finishes.

From the command line instead:

```bash
cp config/config.example.json config/config.json   # set subscription.name and, optionally, the application
bash scripts/audit-resources.sh                     # writes data/audit-YYYYMMDD_HHMMSS/ and its dashboard data
```

The dashboards are at `/ui/all`, `/ui/app` and `/ui/map`. They read the audit's data from the server, which checks
the sign-in and what each viewer may do.

### Offline copy

The owner can turn an audit into **one HTML file** that opens straight from disk, with no server: account menu →
**Download offline copy**, or

```bash
python src/offline_copy.py data/audit-<time>        # writes apptrace-<subscription>-<date>.html
```

The file holds the subscription's **whole inventory** and has no sign-in in front of it: give it only to people who
may see all of it.

### Running the server on a network

The server listens on **localhost only** by default.

```bash
./start-dashboard.sh 8000 --lan                               # reachable from other devices, plain HTTP
./start-dashboard.sh 8443 --lan --cert cert.pem --key key.pem # HTTPS with your certificate (e.g. from mkcert)
```

Over plain HTTP, passwords cross the network unencrypted: use `--cert`/`--key` on any network you don't fully
trust. See [SECURITY.md](SECURITY.md).

## Choosing the application

An app is chosen by tags, in levels that each narrow the previous one (an empty level is skipped):

1. **Project**: one of the selected projects, or a custom tag marked *counts as project*;
2. **AND application**: one of the selected applications, or a custom tag marked *counts as application*;
3. **AND extra filters**: any custom tag marked *extra filter*.

Tags marked **always include** add resources regardless. Tags are compared loosely (case, spaces, hyphens and
underscores are ignored) and **inherited** from the resource group, from a parent resource named in a tag
(e.g. `cm-resource-parent` from Cost Management / the FinOps toolkit) and, for Databricks contents, from the
workspace. "Project" and "application" each cover several tag keys (`project, x_project, workload, product, team,
system, systems` and `application, app, x_application, service, services` by default).

On top of the tagged resources, AppTrace follows evidence from them:

| Evidence | Comes from |
|---|---|
| Config | App settings and connection strings (reduced to what they point at), App Service plans, API Management backends and callers |
| Identity | Roles and Key Vault access policies held by the app's managed identities |
| Network | VNet integration, private endpoints, peerings, log destinations |
| Deployment | Resources deployed in the same ARM deployment |
| Code | The app's repositories mention it (hostname, Key Vault reference, resource ID or name) |
| Docs | Confluence pages about the app mention it (weaker: docs go stale) |
| Name | Its name contains one of the app's keywords (weakest) |

The same settings in `config/config.json` (see `config/config.example.json`):

```json
"application": {
  "displayName": "Orders",
  "select": {
    "projects": ["retail"],
    "applications": ["orders"],
    "tags": [{"key": "repo", "value": "orders-service", "role": "application"}]
  },
  "keywords": ["orders"],
  "repositories": [{"url": "https://dev.azure.com/contoso/retail/_git/orders-service", "paths": ["infra"]}],
  "confluence": {"url": "https://wiki.example.com", "spaces": ["ORD"], "pages": [], "children": true, "search": true}
}
```

## Code repositories and Confluence

- **Repositories**: pick Azure DevOps, GitHub, GitLab, Bitbucket, another Git server or a local folder, and fill in its
  details (branch and folders are optional). You can also paste a whole `https://` or `git@` address. Azure DevOps signs in with a personal access token (*Code (read)*) saved from Settings, else
  `AZURE_DEVOPS_PAT`, else your `az login`; the others use the git sign-in of your computer. **Test connection** checks access without downloading anything.
- **Confluence (Data Center / Server)**: spaces, specific pages (with their child pages), and an optional
  whole-wiki search for the app's keywords. Page text and draw.io / Gliffy diagrams are scanned; later runs only
  re-read pages that changed.

Tokens are kept in the macOS Keychain, or the OS credential store through the optional `keyring` package
(`pip install -r requirements-optional.txt`), never in config files. Only file paths, page links and what matched
are saved, never code or page text. Secret-looking text is reported by kind and location only.

## Sharing with viewers

The owner shares a subscription from the account menu (**Share reports**). Each shared
subscription gets its own generated password, shown once and listed as *subscription (app) – ••••last4* with a
Revoke button. Viewers see that subscription's dashboards and dependency map only: no settings, no exports (CSV, PDF, PNG,
app graph, offline copy). The server refuses the downloads; what is on screen can of course still be read.

```bash
python src/admin.py set-password        # change the owner password
python src/admin.py list-shares         # viewer shares
python src/admin.py revoke-all-shares
```

## Refreshing part of an audit

```bash
python src/collect_details.py data/audit-<time> --posture-only     # Resource Graph, Defender, Policy
python src/collect_details.py data/audit-<time> --databricks-only  # Databricks contents and billing tags
python src/collect_details.py data/audit-<time> --contents-only    # what's inside resources (deployments, APIs, ...)
python src/repo_scan.py data/audit-<time>
python src/confluence_scan.py data/audit-<time>
python src/generate-dashboard-generic.py data/audit-<time>
python src/generate-app-dashboard-generic.py data/audit-<time>
```

## Development

```bash
python -m pip install -r requirements-dev.txt
python -m pytest

cd web && npm ci
npm test                  # Vitest
npm run dev               # the web app with hot reload at http://localhost:5173/ui/, using the server on :8000 for data
npm run build             # type check, web/dist (served at /ui/) and web/dist-offline (the offline copy's template)
```

After changing the dashboard data's shape, regenerate the web tests' data with `python tests/make_web_fixtures.py`.

The tests run on a fictional audit (`tests/fixtures/contoso.py`) and never touch Azure, the network or your
credential store. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) explains the design and
[CONTRIBUTING.md](CONTRIBUTING.md) the ground rules, the first of which is: **no real data in code, tests, docs or
screenshots**.

## Security

Read [SECURITY.md](SECURITY.md) for what AppTrace reads and stores, and how to report a vulnerability
privately.

## License

[Apache-2.0](LICENSE). Third-party code bundled into the web app is listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
