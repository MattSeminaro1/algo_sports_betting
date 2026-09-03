# Running the collector on GCP, from zero

You have never used GCP. This is every step, in order. It ends with a $0/month
VM streaming ParlayAPI into the event log whether or not your laptop is on.

Budget: **~20 minutes**, and it stays free if you keep to the region and disk
type below.

---

## 1. Make a project and turn on billing

Billing must be enabled even for the free tier — Google wants a card on file;
the always-free allowances are then simply not charged.

1. <https://console.cloud.google.com> → project dropdown → **New Project**.
   Name it something like `algo-betting`. Note the **project ID** (it has a
   number suffix, e.g. `algo-betting-471203`) — that is what Terraform wants,
   not the display name.
2. **Billing → Link a billing account.** Add a card if you have none.
3. Optional but recommended: **Billing → Budgets & alerts → Create budget**,
   set $5/month with an email alert. If anything ever falls out of the free
   tier you find out in a day, not in a monthly statement.

## 2. Install the tools

```powershell
winget install Google.CloudSDK
winget install Hashicorp.Terraform
```

Close and reopen PowerShell so both land on PATH.

## 3. Log in

```powershell
gcloud auth login                      # opens a browser
gcloud config set project YOUR_PROJECT_ID
gcloud auth application-default login  # the credential Terraform itself uses
```

Both logins are needed and they are different: the first is for the `gcloud`
CLI, the second writes the Application Default Credentials that the Terraform
provider reads.

## 4. Enable the APIs

A new project has almost everything switched off.

```powershell
gcloud services enable compute.googleapis.com iam.googleapis.com
```

Takes a minute or two the first time.

## 5. Configure and apply

```powershell
cd deploy\terraform
copy terraform.tfvars.example terraform.tfvars
notepad terraform.tfvars      # fill in project_id and parlay_api_key
terraform init
terraform plan                # read this before applying
terraform apply
```

`terraform.tfvars` and `*.tfstate` are gitignored — **both contain the API key
in plaintext**. Do not commit either.

## 6. Check it

```powershell
terraform output               # ssh and logs commands, ready to paste
gcloud compute ssh algo-stream --zone us-central1-a --command "sudo journalctl -u algo-stream -n 40"
```

You want lines like:

```
streaming 4 sport(s) -> /opt/algo/data/events
  parlay ws connected: baseball_mlb
up 15m  4/4 connected  48,213 events  53.6/s  28.4GB free
```

## 7. Tear it down

```powershell
terraform destroy
```

**This deletes the disk, and the event log with it.** Copy anything you want
first:

```powershell
gcloud compute scp --recurse algo-stream:/opt/algo/data/events ./events-backup --zone us-central1-a
```

---

## Staying at $0

The always-free tier covers **one e2-micro per month** in `us-west1`,
`us-central1` or `us-east1`, with **30GB of pd-standard** disk and 1GB of North
America egress.

Three ways to accidentally start paying, all encoded in the Terraform:

| trap | what the config does |
|---|---|
| wrong region | `variables.tf` rejects anything outside the three free regions |
| `pd-balanced` disk | pinned to `pd-standard`, which is the free one |
| a second instance | one instance; a second e2-micro anywhere bills in full |

Egress is the one to watch that Terraform cannot enforce: the collector's
traffic is almost entirely *inbound* (websocket frames arriving), and inbound
is free. Outbound is small. But `gcloud compute scp` of a large event log is
egress and does count.

## What this box does and does not do

**Does:** hold the ParlayAPI websockets, write every quote to
`/opt/algo/data/events`, restart itself on failure or reboot, halt writes if
the disk drops below 500MB.

**Does not:** the PrizePicks scrape or the account batch. Those need a headed
Chrome on a residential IP to clear DataDome and cannot run here at any
instance size. They stay on the laptop or on a machine at your house.

## Security shape

- The VM has **no inbound ports opened** by this config. It dials out and never
  accepts a connection. SSH arrives through the `default` network's existing
  rule; tighten it with IAP if you want.
- Its service account has **no project roles and no API scopes**. If the box is
  compromised, it cannot touch anything else in the project.
- The API key travels via instance metadata, readable by anyone who can read
  the instance. Fine for a single-tenant box you own. To harden: put it in
  Secret Manager, grant the service account `secretAccessor`, and fetch it in
  `startup.sh` instead.

## Later: applying from CI

Once this works by hand, the GitOps version is Workload Identity Federation —
GitHub Actions authenticates to GCP with no long-lived key — plus a GCS backend
so state is not on one laptop:

```hcl
terraform {
  backend "gcs" {
    bucket = "YOUR_PROJECT-tfstate"
    prefix = "stream"
  }
}
```

Worth doing after you have seen `apply` succeed once, not before. A CI pipeline
that fails on step one is much harder to debug than a local command that does.
