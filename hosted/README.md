# Hosted AppTrace

One AppTrace for a team, in your own Azure subscription. Everyone signs in with Microsoft Entra ID, audits run with
**their** Azure access, and only they see their reports, unless they share them. Reports are deleted after 30 days.

> **Preview.** It hasn't had a security review yet. Try it with a test subscription.

## What you should know first

- **The server acts as the people signed in.** Azure has no read-only version of this permission. AppTrace only sends
  read requests, but whoever controls the server while an Owner is signed in could do what that Owner can. Give people
  Reader accounts for this, and let only trusted admins change the app.
- **Reports, settings and tokens stay in your subscription**: reports and settings in a storage account, people's Azure
  DevOps and Confluence tokens in a key vault. Only the app's managed identity gets in. An admin of the subscription could
  give themselves access, as with everything in it.
- **It stops after 30 minutes without use**, so it costs nothing when idle. Reports and settings stay, but everyone is
  signed out. For a team, set `alwaysOn=true`. Don't run a second copy: sign-ins and running audits are in its memory.
- **People see only what they can read.** Someone with access to one resource group gets a report of that group.

- **Repositories and wikis are read from public `https://` addresses**, and from private ones you list in `privateHosts`.
  Outside Azure DevOps, only public repositories can be read.

## What the template creates

| Item | Notes |
|---|---|
| Container app | 0.25 cores and 0.5 GiB, never more than one copy, HTTPS only |
| Container Apps environment | Only if you don't give one you already have |
| Managed identity | Can pull the image, prove it is this app and use its own storage and vault. No other access to your subscriptions |
| Storage account | Reports for 30 days, settings, who shares with whom. No keys, no public access |
| Key vault | People's Azure DevOps and Confluence tokens |
| Entra app registration "AppTrace" | No secret. Only people you list can sign in |
| Private DNS zone | Private address only |

**Cost** (East US list prices, January 2027). Azure gives each subscription a free monthly amount, enough for about 200
hours at this size, shared by all its container apps. After that it's about 3 cents an hour while in use. With
`alwaysOn=true` it's about $6 a month while idle. The storage account
and key vault have no monthly fee; for a small team their use costs a few cents. A new Basic registry is $5 a month, and a private address adds about $22
for its load balancer and IP address.

## Deploy

You need Owner on the resource group and an Entra role that can create app registrations and assign people to them, such
as Cloud Application Administrator. Run these in the repository's root.

```bash
az group create -n rg-apptrace -l eastus
az acr create -g rg-apptrace -n <registry name> --sku Basic
az acr build -r <registry name> -t apptrace:0.3.0 -f hosted/Dockerfile .

az deployment group create -g rg-apptrace -f hosted/main.bicep \
  -p registryName=<registry name> image=apptrace:0.3.0 \
     people='["<object ID>"]' allowedIps='["<your public IP>/32"]' \
  --query properties.outputs.url.value -o tsv
```

It prints the address to open. Object IDs: `az ad user show --id <email> --query id`.

| Setting | Use |
|---|---|
| `environmentId` | The resource ID of a Container Apps environment you already have. `location` must be its region |
| `registryResourceGroup` | The registry's resource group, if it's another one |
| `alwaysOn` | `true`: keeps running, so sign-ins last |
| `cores` | `0.25` (default), `0.5` or `1.0`. Two audits of 500 resources at once used 50 MB in a test, so the smallest is usually enough |
| `allowedIps` | Public address: the only IP ranges that can reach it. It can't be left open to everyone |
| `subnetId` | Private address instead: an empty subnet, /27 or larger, delegated to `Microsoft.App/environments` |
| `people` | Object IDs of users, or of groups (groups need Entra ID P1) |
| `approveForEveryone` | `true`: an admin approves the Azure permission for everyone listed, so nobody is asked |
| `azureDevOps` | `true`: reads Azure DevOps repositories as the signed-in person. Approved for everyone listed, so it needs an Entra admin |
| `privateHosts` | Hosts on your own network that repositories and Confluence may have. The app must be able to reach them |
| `logWorkspaceId` | Keeps the log: who signed in (by ID) and errors. No names, resources or tokens |

Removing someone from the template doesn't remove their access. Do that in Entra: Enterprise applications, AppTrace,
Users and groups.

## Remove it

```bash
az ad app delete --id "$(az ad app list --display-name AppTrace --query '[0].appId' -o tsv)"   # check it's the right one
az group delete -n rg-apptrace   # with all reports and tokens
```

If the registry is in another resource group, also remove the image and the AcrPull role of `id-apptrace` there, before
deleting the group.

## Try it on your computer

With an app registration that has the app role `AppTrace.User` and the redirect address
`http://localhost/signin/callback` under "Mobile and desktop applications":

```bash
pip install -r requirements-hosted.txt
APPTRACE_URL=http://localhost:8000 APPTRACE_TENANT_ID=<tenant ID> APPTRACE_CLIENT_ID=<app ID> python3 src/hosted_server.py
```
