# workflow-fixer

**AI-powered auto-fix bot for GitHub Actions security. It finds the holes, writes the repairs and opens the pull requests.**

[![CI](https://github.com/Erem32/workflow-fixer/actions/workflows/deploy.yml/badge.svg)](https://github.com/Erem32/workflow-fixer/actions/workflows/deploy.yml)
![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)

[**Live scanner**](https://workflow-fixer.politerock-632828c4.germanywestcentral.azurecontainerapps.io) ·
[Architecture](docs/architecture.md) ·
[Design decisions](docs/decisions.md) ·
[Setup](docs/setup.md) ·
[Deployment](docs/deployment.md)

A workflow tells GitHub what to run after a change. One careless line in it can give a stranger your access tokens. workflow-fixer scans the workflows
after every push, marks each problem on its line, and opens pull requests with repairs. Gemini works out the difficult ones, plain code checks every change
it makes, and a person decides whether to merge.

- **30 seconds from a push to the result on GitHub**, measured live in Azure, or 53 when the website first has to wake from zero.
- **Survives a worker killed mid-job.** It runs on [my own PostgreSQL job scheduler](https://github.com/Erem32/Distributed-Cloud-Scheduler). Another worker
  took over and the job ended with exactly one result.
- **AI that is never trusted.** Gemini returns only a few values. Code writes them in and proves that nothing else in the file has changed.
- **Deploys that roll themselves back.** Every push to `main` goes live in steps of 0%, 10% and 100%, with a test at each.
- **Over 1,600 automatic tests**, about 150 of them against a real PostgreSQL.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/system-dark.svg">
  <img alt="A push goes from GitHub to the website in Azure and becomes a job in PostgreSQL. KEDA starts the worker, which scans the files, asks Gemini, checks the repair and opens a pull request" src="docs/images/system-light.svg" width="100%">
</picture>

## An example

This line looks harmless:

```yaml
run: title="${{ github.event.issue.title }}"
```

GitHub pastes the issue's title into the script before it starts. So anybody who opens an issue with the right title can run their own commands. This is the
bot's real repair from a test project. It moves the title into a variable, where it is only text:

```diff
         env:
           GH_TOKEN: ${{ github.token }}
+          ISSUE_TITLE: ${{ github.event.issue.title }}
         run: |
-          title="${{ github.event.issue.title }}"
+          title="$ISSUE_TITLE"
```

## What it finds and repairs

| Problem | What can happen | Repair |
|---|---|---|
| `script-injection` | A stranger's text runs as a command | AI, checked by code |
| `unsafe-artifact-transfer` | Files from another run replace the project's own | AI, checked by code |
| `excessive-permissions` | A stolen token can do more than the job needs | AI, checked by code |
| `unpinned-action` | Someone else's code changes without notice | Plain code |
| `dangerous-pull-request-target` | A stranger's code runs next to your secrets | Reported |
| `secret-exposure` | A secret ends up in a log or a file | Reported |

## How to use it

### In the browser

Open the [live scanner](https://workflow-fixer.politerock-632828c4.germanywestcentral.azurecontainerapps.io) and type any public project. There is nothing
to install, and a project like pallets/flask takes about a second. It scales to zero while nobody uses it, so the first visit can take about half a minute.

<img alt="The scanner's result for actions/checkout: 25 problems in 7 files" src="docs/images/scanner.png" width="720">

### On the command line

You need Python 3.12 or newer and Git.

```bash
pip install "git+https://github.com/Erem32/workflow-fixer"

wg scan .                                  # check a project
wg fix .github/workflows/ci.yml --write    # pin its actions to exact commits
```

### In your own CI

`wg scan` ends with an error if it finds a problem, so a pull request with a new hole turns red:

```yaml
- run: pip install "git+https://github.com/Erem32/workflow-fixer"
- run: wg scan .
```

### As a bot for your own projects

The bot runs as a GitHub App. The hosted one only works for my projects, so that nobody else's code goes to an AI service. You can run your own: `docker compose
up` starts it on your computer, and [the setup guide](docs/setup.md#the-bot-for-your-own-projects) shows how to connect it to GitHub.

Once it is connected:

1. Push to your default branch.
2. The commit gets a check, with a note next to each problem.
3. For each problem it can repair, a pull request opens. It says what changed, who wrote it, and what to look at.
4. Merge it, or close it. A closed repair isn't suggested again.

## The job scheduler

Scans take time, GitHub can be down, and a container can stop at any moment. So the website only saves a job and answers. The work runs on
[Distributed-Cloud-Scheduler](https://github.com/Erem32/Distributed-Cloud-Scheduler), my own project, which uses PostgreSQL as its queue.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/job-states-dark.svg">
  <img alt="A job goes from scheduled to pending to running, and ends as succeeded, failed or dead lettered, or waits and runs again" src="docs/images/job-states-light.svg" width="100%">
</picture>

If a worker dies, its lock on the job runs out and another worker takes over. A late result from the first one is refused, so it can't overwrite the new
one:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/crash-dark.svg">
  <img alt="Worker A dies, its lock runs out after 5 minutes, worker B does the job, and a late result from A is refused" src="docs/images/crash-light.svg" width="100%">
</picture>

- **No duplicates.** The job's key comes from the project and the commit, so a repeated message changes nothing.
- **No collisions.** `FOR UPDATE SKIP LOCKED` gives two workers two different jobs.
- **Lost messages are noticed.** If GitHub's message never arrives, a second program finds the newest commit within a few minutes.

## The AI repairs

The workflow could come from anybody and could even contain orders for the AI. So neither the file nor the answer is trusted.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/ai-repair-dark.svg">
  <img alt="Gemini suggests values, plain code writes them into the file and checks it. Refused answers go back with the reasons, at most three tries" src="docs/images/ai-repair-light.svg" width="100%">
</picture>

- **The AI never writes a file.** It returns a few named values as JSON, and plain code puts them in their place.
- **The check has no AI in it.** The problem must be gone, no new one may appear, and everything outside the allowed place must be the same, character by
  character.
- **Wrong answers are tested.** The tests hand it extra commands, new secrets, wider permissions and obeyed orders, and each one has to be refused.

## The cloud

Everything runs in Azure and is described in [Terraform](infra). The website and the worker stop when there is nothing to do, and the database starts the
worker again.

Each push to `main` goes online by itself. The new version gets its visitors step by step, and a failed test takes them back:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/deploy-dark.svg">
  <img alt="The new version gets 0, then 10, then 100 percent of the visitors, with a test at each step. If any test fails, it goes back to 0" src="docs/images/deploy-light.svg" width="100%">
</picture>

- **No stored password.** GitHub signs in to Azure with a short-lived identity that only exists for `main`.
- **Few rights.** Each program has its own identity and its own database user, and can read only its own secrets. The public website never gets the bot's key.

## Measured

| What | Result |
|---|---|
| From a push to the result on GitHub | 30 seconds, 53 if the website was asleep |
| If GitHub's message is lost | 2 minutes |
| Worker killed in the middle of a job | Finished by another one after 8 minutes, one result |
| Broken version deployed on purpose | Refused, the old version stayed online |
| Automatic tests | Over 1,600, about 150 of them against a real PostgreSQL |

The times are single measurements in Azure, not averages.

## Limits

- Six rules can't find everything. "No problems" doesn't prove that a workflow is safe.
- The script injection repair has run from push to merged pull request with the real AI. The repairs for permissions and artifacts are newer and so far only
  tested with prepared answers.
- The check proves what changed, not that the change is right. For example, no program can tell from a file alone whether smaller permissions are enough. That
  is why a person merges.

## Development

```bash
git clone https://github.com/Erem32/workflow-fixer && cd workflow-fixer
python -m venv .venv && source .venv/bin/activate    # on Windows: .venv\Scripts\activate
pip install -e ".[dev]"
ruff check . && mypy && pytest
```

| Folder | What is in it |
|---|---|
| [`rules`](src/workflow_fixer/rules) | The six security rules |
| [`repair`](src/workflow_fixer/repair) | The repairs and their checks |
| [`bot`](src/workflow_fixer/bot) | GitHub's messages, jobs, worker, pull requests |
| [`web`](src/workflow_fixer/web) | The public scanner |
| [`infra`](infra) | Azure in Terraform |
| [`tests`](tests) | Same folders as the code, plus example workflows |

Built with Python, FastAPI, PostgreSQL, Docker, Terraform, Azure Container Apps, KEDA, GitHub Actions and Google Gemini.

## License

[MIT](LICENSE)
