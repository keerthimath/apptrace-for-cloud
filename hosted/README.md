# Hosted AppTrace

One AppTrace for a team, in your own Azure subscription. Everyone signs in with Microsoft Entra ID, audits run with
**their** Azure access, and only they see their reports, which are deleted after 24 hours.

> **Preview.** It hasn't had a security review yet. Try it with a test subscription.

## What you should know first

- **The server acts as the people signed in.** Azure has no read-only version of this permission. AppTrace only sends
  read requests, but whoever controls the server while an Owner is signed in could do what that Owner can. Give people
  Reader accounts for this, and let only trusted admins change the app.
- **When it stops, everyone is signed out and all reports are gone.** Both live in the one running copy. Don't add a
  second. By default it stops after 30 minutes without use, so it costs nothing when idle. For a team, set `alwaysOn=true`.
- **People see only what they can read.** Someone with access to one resource group gets a report of that group.

## What the template creates

| Item | Notes |
|---|---|
| Container app | 0.25 cores and 0.5 GiB, never more than one copy, HTTPS only |
| Container Apps environment | Only if you don't give one you already have |
| Managed identity | Can pull the image and prove it is this app. No access to your subscriptions |
| Entra app registration "AppTrace" | No secret. Only people you list can sign in |
| Private DNS zone | Private address only |

**Cost** (East US list prices, January 2027). Azure gives each subscription a free monthly amount, enough for about 200
hours at this size, shared by all its container apps. After that it's about 3 cents an hour while in use. With
`alwaysOn=true` it's about $6 a month while idle. A new Basic registry is $5 a month, and a private address adds about $22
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
| `alwaysOn` | `true`: keeps running, so sign-ins and reports last |
| `cores` | `0.25` (default), `0.5` or `1.0`. Two audits of 500 resources at once used 50 MB in a test, so the smallest is usually enough |
| `allowedIps` | Public address: the only IP ranges that can reach it. It can't be left open to everyone |
| `subnetId` | Private address instead: an empty subnet, /27 or larger, delegated to `Microsoft.App/environments` |
| `people` | Object IDs of users, or of groups (groups need Entra ID P1) |
| `approveForEveryone` | `true`: an admin approves the Azure permission for everyone listed, so nobody is asked |
| `logWorkspaceId` | Keeps the log: who signed in (by ID) and errors. No names, resources or tokens |

Removing someone from the template doesn't remove their access. Do that in Entra: Enterprise applications, AppTrace,
Users and groups.

## Remove it

```bash
az ad app delete --id "$(az ad app list --display-name AppTrace --query '[0].appId' -o tsv)"   # check it's the right one
az group delete -n rg-apptrace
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
