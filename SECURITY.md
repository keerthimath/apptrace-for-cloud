# Security

## Reporting a vulnerability

Please **don't open a public issue**. Report it privately through
[GitHub's private vulnerability reporting](https://github.com/keerthimath/apptrace-for-cloud/security/advisories/new),
with what you found, how to reproduce it and what an attacker could do with it.

You can expect an acknowledgement within a week. Fixes go into the latest release; there are no separately
maintained older versions.

Never include real tokens, passwords, connection strings, subscription IDs or resource names in a report. Use
placeholders.

## Security model

AppTrace runs on your own machine with **your** Azure sign-in (`az login`). Treat the machine, the `data/`
folder and `config/server.json` as sensitive: they describe your cloud environment.

### What it reads

- Azure: resource lists and properties, role assignments, Defender for Cloud and Azure Policy results, cost
  grouped by Databricks billing tags. Everything is read-only: `src/azure_client.py` sends GET and four listed
  POSTs that only read (Resource Graph, Cost Management, Policy states, app settings lists) and refuses anything else.
  The access token comes from `az login`, stays in memory and goes to `management.azure.com` only. Web app settings need `Microsoft.Web/sites/config/list/action`.
- Databricks workspaces, Azure DevOps / git repositories and Confluence pages, when configured: read-only.

### What it stores, and where

| What | Where | How |
|---|---|---|
| Audit results | `data/audit-*/` | JSON (the collected data and the dashboard data). **App setting values are never saved**: only setting names and the resources they point at. Keys, passwords, connection strings and secret-looking named values (such as a container's environment variables) are removed from Resource Graph and child-resource properties; child types that hold secrets (keys, secrets, credentials, named values) are never listed. |
| Code scans | `data/audit-*/11-repos/` | File paths, line numbers and what matched. Never the code. Shallow clones are kept in `data/repos/`. |
| Confluence scans | `data/audit-*/12-docs/`, `data/confluence-cache.json` | Page titles, links, dates and what each page mentions. Never page text, never editor names. |
| Secret-looking text | the two scans above | Only the kind (e.g. "storage account key") and where it was found. Never the value. |
| Owner password, viewer passwords | `config/server.json` (mode 600) | Salted PBKDF2-SHA256 hashes, 600,000 iterations. A viewer password's last 4 characters are kept to tell shares apart. |
| Login cookie key | `config/server.json` | Random, created on first run. |
| Confluence and Azure DevOps tokens | macOS Keychain, or the OS credential store through `keyring` | Never in config files. `CONFLUENCE_TOKEN` / `AZURE_DEVOPS_PAT` environment variables are the fallback. |

`data/`, `config/config.json` and `config/server.json` are in `.gitignore`. Don't commit them.

### The web server

- **Listens on 127.0.0.1 by default.** `--lan` (or `--host`) exposes it to the network.
- **Plain HTTP unless you pass `--cert` and `--key`.** Over plain HTTP on a shared network, passwords and session
  cookies can be read by others on that network. Use HTTPS, or keep it on localhost.
- Every page and API needs a sign-in. The owner can change settings and run audits; a viewer sees one shared
  subscription. The server refuses viewers every export download (app graph, offline copy) and tells the web app to
  hide CSV, PDF and PNG exports. A viewer can still read, and so copy, whatever is on screen. Changing a password ends the sessions made with the old one.
  After 5 wrong passwords a client is blocked for 15 minutes.
- Saving settings asks for the owner password again; audits run as the server's own `az login`, so anyone with
  the owner password can read what that account can read.
- Scripts are bundled with the web app (React, Cytoscape.js; see THIRD_PARTY_NOTICES.md); the pages load nothing
  else from third parties except fonts from Google Fonts.

### Offline copies

- The owner can download an **offline copy**: one HTML file with an audit's whole dashboard data (every resource,
  its settings references, findings and tags) that opens without a server and **without a password**. It is offered
  only to the owner, after a warning, and the page itself says what it holds. Treat it like the audit folder: share
  it only with people who may see the whole subscription.

### Known limits

- The failure limiter is in memory and per client address; it resets when the server restarts.
- The server is a Flask development server. It is meant for one person or a small team on a trusted network, not
  for exposure to the internet.
