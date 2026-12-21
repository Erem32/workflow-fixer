# Deployment

The website and the bot run in Azure. [`infra`](../infra) describes everything with Terraform, and
[deploy.yml](../.github/workflows/deploy.yml) brings each push to `main` online.

## What Terraform creates

| Part | Details |
|---|---|
| Container Apps environment | The website and three jobs: setup, worker, lookout |
| Container Registry | One image per commit |
| PostgreSQL Flexible Server 17 | One database, five users with only the rights they need |
| Key Vault | 8 secrets. Each program's identity can read only its own |
| Log Analytics | What the programs print, kept for 30 days |
| Sign-in for GitHub | Only for the branch `main` of this repository, without a stored password |

Terraform's own notes (the state) lie in a storage account that is created once by hand, because it has to exist first. They contain no passwords.

## Creating it

1. Create a resource group and a storage account for the state, and give your own account the role "Storage Blob Data Contributor" there.
2. Connect Terraform to it:

   ```powershell
   terraform -chdir=infra init "-backend-config=resource_group_name=<group>" "-backend-config=storage_account_name=<account>" "-backend-config=container_name=state"
   ```

3. Set `registry_name`, `github_repository`, `github_app_id`, `allowed_projects` and `repair_projects`, see [variables.tf](../infra/variables.tf).
4. Create the registry first and push a first image with the tag `first`. Then save a plan, read it, and apply exactly this file:

   ```powershell
   terraform -chdir=infra plan "-out=change.tfplan"
   terraform -chdir=infra apply change.tfplan
   ```

5. Put the App's key, the webhook secret and the Gemini key into the vault with `python tools/bot_secrets.py key <file>`, `webhook` and `gemini`.
6. Give the first version all visitors by its name. The deploys refuse to work before that:

   ```powershell
   az containerapp ingress traffic set -n workflow-fixer -g workflow-fixer --revision-weight <name>=100
   ```

7. At GitHub, set the four `AZURE_…` secrets that `deploy.yml` uses, and the variable `DEPLOYS` to `on`. The four aren't passwords, but as secrets they
   don't show up in public logs.

## How a deploy works

1. All checks run, and the image is built, started and asked for an answer.
2. GitHub signs in to Azure with a short-lived note that belongs to this run. There is no password.
3. The image gets the name of its commit.
4. The setup updates the tables. Then the worker and the lookout get the new image and have to finish one run each.
5. The new website version starts with 0% of the visitors and is tested. Then it gets 10%, is tested again, and gets 100%.

The worker comes before the website, because it has to understand every job that the website saves. Changes to the tables are never undone, so they must
also fit the version before.

If a test fails, the visitors go back to the old version first, then the lookout and the worker. The run turns red.

## Going back by hand

```powershell
az containerapp revision list -n workflow-fixer -g workflow-fixer -o table
az containerapp ingress traffic set -n workflow-fixer -g workflow-fixer --revision-weight <name>=100
```

Only the version directly before is kept ready. For an older one, open its deploy on GitHub and press "Re-run all jobs".

## Switches

| Switch | Command |
|---|---|
| Deploys off, the checks still run | `gh variable set DEPLOYS --body off` |
| No more AI calls | `python tools/ai_switch.py off` |
| Only some AI repairs | `az containerapp job update -n workflow-fixer-worker -g workflow-fixer --set-env-vars AI_REPAIRS=script-injection` |
| No more pull requests, checks go on | `az containerapp job update -n workflow-fixer-worker -g workflow-fixer --set-env-vars REPAIR_PROJECTS=none` |

The last two hold until the next `terraform apply`.

## Logs

When a deploy fails in one of the jobs, or a job fails later, the reason is in Azure. Open the Log Analytics workspace, then "Logs":

```text
ContainerAppConsoleLogs
| where JobName startswith "workflow-fixer"
| project TimeGenerated, JobName, Log
| order by TimeGenerated desc
```

New lines appear after 5 to 10 minutes. The line `job_attempt_completed` says how a job ended.
