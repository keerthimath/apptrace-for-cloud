# Changelog

## 0.3.0 (2027-01-02)

- **Hosted AppTrace** (`infra/`, preview). Many people use one server, each audit runs with that
  person's own Azure access, and only they can see the result. Sign-in is with Microsoft Entra ID, for people given the
  `AppTrace.User` role. It has the same settings form and dashboards as the local app, kept separately for each person:
  - Reports are kept for 30 days in a storage account, also while the app is stopped. The first tab opens the newest one
    and lists the earlier ones, to open, run again with the same settings, or delete.
  - Private repositories on Azure DevOps, GitHub, GitLab, Bitbucket and other Git servers, each host with its own access
    token. Tokens are kept in a key vault and deleted after 180 days without an audit. Repositories and wikis are read from `https://`
    addresses only, and private networks only where the admin allows the host.
  - **Connect Databricks**: with one approval, audits also list the jobs, clusters, serving endpoints and other contents of
    every Databricks workspace the person can open. Not yet tried with a real Azure Databricks workspace.
  - Reports of a subscription can be shared by invitation link. Viewers sign in with Microsoft and can only look.
  - App settings are only read when asked for, and each report says whose access it was made with.
  - `infra/` installs it in Azure, all new or into a resource group, registry, environment, storage account, key vault and app
    registration you already have. `infra/scripts/` has what Ops needs: configure, check, deploy, status, people, restart,
    roll back and remove.
- **Clearer names**: Full inventory (was All resources), Application inventory (was the application's name), Dependency map
  (was App map), Share reports (was Viewer access), and in the settings Application scope, Tag mapping and Documentation.
- **Adding a repository** starts with picking where it is, then shows the fields that place needs. Pasting a whole address
  still works.
- **Security:** links inside a scanned repository are no longer followed, so a repository can't make a scan read files
  outside it.
- **Security:** a link in a wiki's answer that leads to another server is no longer followed. The Confluence token could
  have been sent there.
- **Security:** pages, diagrams and files made to take very long or fill the memory no longer stop a scan.
- Fixed: the label of a cross-environment link was partly hidden on the dependency map.
- Fixed: on a phone, a resource's details on the dependency map opened below the map, out of sight.
- **One Azure client** (`src/azure_client.py`) replaces the separate Azure CLI commands of an audit. `az login` is
  still how you sign in; AppTrace takes the access token from it and calls the management API itself. Audits start
  far fewer processes, and an audit no longer changes which subscription `az` is set to.
- **Read-only by construction**: the client sends GET, plus four listed POSTs that only read, and refuses anything
  else before fetching a token. The token goes to `management.azure.com` only, and redirects aren't followed.
- **Partial access works better**: when an account can't list a type over the whole subscription (Reader on one
  resource group), its details come from Azure Resource Graph.
- Fixed: Cosmos DB, Service Bus and Event Hubs were never checked for public network access, old TLS versions or key
  sign-in, so **new findings can appear** for them. Cosmos DB's way of writing TLS versions (`Tls11`) is understood.
- Fixed: a Key Vault's "RBAC authorization" was missing when its details came from Resource Graph.
- The audit no longer writes `.txt` tables of each list, `openai-resources.json`, or the lists of blob containers,
  queues and topics as text (queues and topics are in `child-resources.json`). Role assignments no longer look up
  people's names in the directory. No dashboard used any of these.

## 0.2.1 (2026-12-31)

- **Security:** secret-looking values in named settings of a resource's definition, such as a container's environment
  variables, were saved in the audit folder as plain text. They are now removed, and reported as "Secret in the
  resource definition". **Audits made with 0.2.0 or earlier may hold them**: delete old `data/audit-*` folders you
  don't need, and run a new audit.
- Fixed: a public IP address that isn't attached to anything stopped the audit.
- Fixed: "Plan hosts no apps" and App Service plan details could be missing, depending on how Azure capitalised the type.

## 0.2.0 (2026-12-31)

- **Dashboards are a React web app** (`web/`: Vite, React, TypeScript) served by the server at `/ui/all`,
  `/ui/app` and `/ui/map`, with the same look and features: summary, findings, filters, grouping, detail panels,
  CSV and PDF export, changes since the last audit, Confluence and repository results, and the app map (Cytoscape.js,
  loaded only on the map page). A subscription picker sits in the top bar.
- **Generators write data, not HTML**: `dashboard-data.json` and `app-data.json` in each audit folder, served at
  `/api/data/all` and `/api/data/app`. Audits made by 0.1 get their data built on first view; old
  `/dashboards/*.html` links redirect.
- **Viewer rules are enforced by the server**: exports (app graph, offline copy) are refused to viewers, and the web
  app hides CSV, PDF and PNG for them. In 0.1 the whole data sat in the page source.
- **Viewer access** opens from the account menu on every page, not only Home.
- **Offline copy** for the owner: one HTML file with an audit's data that opens without a server (account menu, or
  `python src/offline_copy.py`), behind a warning that it holds the whole inventory.
- **Releases include the built web app** (`apptrace-for-cloud-<version>.tar.gz`), so running AppTrace needs no Node;
  building from a clone needs Node.js 22+. CI builds and tests the web app.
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
