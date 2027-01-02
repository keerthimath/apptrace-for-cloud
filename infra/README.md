# Hosted AppTrace

One AppTrace for a team, in your own Azure subscription. Everyone signs in with Microsoft Entra ID, audits run with
**their** Azure access, and only they see their reports, unless they share them. Reports are deleted after 30 days.

> **Preview.** It has been reviewed by its own developers, not by an independent party. Try it with a test subscription.

## What you should know first

- **The server acts as the people signed in.** Azure has no read-only version of this permission. AppTrace only sends
  read requests, but whoever controls the server while an Owner is signed in could do what that Owner can. Give people
  Reader accounts for this, and let only trusted admins change the app.
- **Reports, settings and tokens stay in your subscription**: reports and settings in a storage account, people's
  repository and Confluence tokens in a key vault, deleted after 180 days without an audit. Only the app's managed identity gets in. An admin of the subscription could
  give themselves access, as with everything in it.
- **It stops after 30 minutes without use**, so it costs nothing when idle. Reports and settings stay, but everyone is
  signed out. For a team, set `alwaysOn=true`. Don't run a second copy: sign-ins and running audits are in its memory.
- **People see only what they can read.** Someone with access to one resource group gets a report of that group.
- **Repositories and wikis are read from public `https://` addresses**, and from private ones you list in `privateHosts`.
  Private repositories on GitHub, GitLab, Bitbucket and other Git servers need an access token, which is only sent to its
  own host. `git@` addresses are read over `https://`; there are no SSH keys on the server.
- **Looking inside Databricks workspaces is each person's choice** (**Connect Databricks** under New audit). One approval covers
  every workspace they can open. As with Azure, there is no read-only version of it; AppTrace only sends read requests.
  Entra lets only an admin approve it, because AppTrace requires people to be assigned. For a team, an admin connects
  first and ticks **Consent on behalf of your organization**; everyone else then just presses the button.
- **Taking away someone's role** ends their access when their session ends, after 10 hours at most.
  `infra/scripts/restart.sh` ends all sessions at once.

## New, or in what you already have

Each of these can be created for AppTrace, or be one you already use, in any resource group or subscription of the tenant.

| Item | New | One you have |
|---|---|---|
| Resource group | Created | Used. Nothing else in it is touched |
| Container Apps environment | Consumption plan | Must be in the same region as AppTrace |
| Container registry | Basic | Must allow the AcrPull role (not repository permissions, ABAC) |
| Storage account | No keys, no public access, deletes reports after 30 days by itself | Gets a container of its own. Your account's settings stay as they are |
| Key vault | Only for AppTrace | Must use Azure role-based access control. **AppTrace's identity can then read every secret in it**, so a new one is safer, and free |
| Entra app registration | No secret. Only people you list can sign in | For when your Entra team makes it. See below |
| Virtual network | | For a private address: an empty subnet. A private DNS zone is added |

Always new: the container app (0.25 cores, 0.5 GiB, never more than one copy, HTTPS only) and its managed identity, which can
pull the image, prove it is this app, and use the storage and vault above. It has no other access to your subscriptions.

**Cost** (East US list prices, January 2027). Azure gives each subscription a free monthly amount, enough for about 200
hours at this size, shared by all its container apps. After that it's about 3 cents an hour while in use. With
`alwaysOn=true` it's about $6 a month while idle. The storage account and
key vault have no monthly fee; for a small team their use costs a few cents. A new Basic registry is $5 a month, and a
private address adds about $22 for its load balancer and IP address.

## Install

You need the Azure CLI, and:

- Owner on the resource group, or Contributor plus Role Based Access Control Administrator. The same roles, or at least the
  second one, on each existing registry, storage account and key vault.
- An Entra role that can create app registrations and assign people to them, such as Cloud Application Administrator.

```bash
az login
infra/scripts/configure.sh          # asks: everything new, or what you have? Writes infra/settings.env
infra/scripts/deploy.sh --preview   # checks everything and shows what would change
infra/scripts/deploy.sh             # builds the image in Azure, deploys, prints the address
```

Every setting is explained in [`settings.example.env`](settings.example.env). For more than one installation, give each its own
file: `--settings infra/prod.env`.

## Run it

All scripts are in `infra/scripts`. Each has `--help`, and asks before it changes anything (`--yes` skips that, for pipelines).

| Script | Use |
|---|---|
| `configure.sh` | Writes the settings file. Changes nothing in Azure |
| `check.sh` | Checks your access and the resources you want to reuse. Changes nothing |
| `deploy.sh` | Installs or updates. `--preview` only shows the changes, `--image TAG` skips the build |
| `status.sh` | Whether it runs, which version, who can reach it. `--logs` adds the latest log lines |
| `people.sh` | `list`, `add` or `remove` who can sign in |
| `restart.sh` | Restarts it, which also signs everyone out |
| `rollback.sh` | Lists the earlier images, or goes back to one |
| `remove.sh` | Removes what `deploy.sh` created, with all reports. What you already had stays |

Updating and restarting sign everyone out and stop running audits. Reports and settings stay.

**With an app registration from your Entra team**: it needs the app role `AppTrace.User` (for users) and the delegated permission
Azure Service Management `user_impersonation`. Put its client ID in `REGISTRATION_CLIENT_ID`. `deploy.sh` then prints the
redirect address and the federated credential they must add.

**With your own pipeline**: `main.bicep` is the whole installation, and `deploy.sh` shows how its parameters are filled in.

## Try it on your computer

With an app registration that has the app role `AppTrace.User` and the redirect address
`http://localhost/signin/callback` under "Mobile and desktop applications":

```bash
pip install -r requirements-hosted.txt
APPTRACE_URL=http://localhost:8000 APPTRACE_TENANT_ID=<tenant ID> APPTRACE_CLIENT_ID=<app ID> python3 src/hosted_server.py
```
