# Running it yourself

The commands are for PowerShell on Windows. On Linux and macOS, use `.venv/bin/` instead of `.venv\Scripts\`.

## Install

You need Python 3.12 or newer and Git.

```powershell
git clone https://github.com/Erem32/workflow-fixer
cd workflow-fixer
py -m venv .venv
.venv\Scripts\python -m pip install -e ".[dev]"
```

## The command line

| Command | What it does |
|---|---|
| `wg scan <folder or file>` | Reads workflows and prints the problems. `--format json` is for other programs |
| `wg fix <file>` | Shows how it would pin each action to its exact commit. `--write` changes the file |

`wg scan` ends with exit code 0 for no problems, 1 for problems and 2 for an error, so it can stop a CI run. `wg fix` only repairs `unpinned-action`. The
other repairs need the bot.

## The website

```powershell
.venv\Scripts\uvicorn workflow_fixer.web.app:app
```

Then open <http://localhost:8000>. `/api/scan?project=actions/checkout` gives the same JSON as `wg scan --format json`.

GitHub allows 60 requests per hour without a token. A token that can only read public data, in `WORKFLOW_FIXER_GITHUB_TOKEN`, raises that to 5,000.

## The bot on your computer

This needs Docker:

```powershell
docker compose up --detach
```

It starts PostgreSQL, the website with the bot on <http://localhost:8010>, and the worker. Only your computer can reach them, and the passwords in
`compose.yaml` are examples. GitHub can't reach your computer, so send a signed push message yourself:

```powershell
$env:PORT = "8010"
$env:WORKFLOW_FIXER_WEBHOOK_SECRET = "example-only-for-this-computer"
.venv\Scripts\python tools/send_push.py actions/checkout f548e57e544e1ff5a4c46bf1e1b8685f8e4a348a
docker compose exec database psql -U fixer -c "select status, attempt_count from jobs"
```

The first answer is `202 {"result":"saved"}`. A moment later, the job says `SUCCEEDED`. `docker compose down` stops everything and keeps the jobs.
`--volumes` deletes them too.

## The bot for your own projects

### 1. Create a GitHub App

At GitHub, open Settings, Developer settings, GitHub Apps, New GitHub App.

| Field | Value |
|---|---|
| Webhook URL | The address of your website, with `/github` at the end |
| Webhook secret | A long random text |
| Permissions, to show problems | Contents: read-only. Checks: read and write |
| Permissions, to open pull requests too | Contents, Checks, Pull requests and Workflows: read and write |
| Subscribe to events | Push |

Create a private key, keep it outside this folder, and install the App only on the projects the bot should watch.

### 2. Settings

| Setting | Needed by | Meaning |
|---|---|---|
| `DATABASE_URL` | Website, worker, lookout | For example `postgresql+psycopg://user:password@host/name` |
| `WORKFLOW_FIXER_WEBHOOK_SECRET` | Website | The webhook secret from above |
| `ALLOWED_PROJECTS` | Website, lookout | The projects the bot works for, for example `octo/app,octo/other`. Without it, every push is ignored |
| `WORKFLOW_FIXER_APP_ID` | Worker, lookout | The App's ID, a number |
| `WORKFLOW_FIXER_APP_KEY_FILE` | Worker, lookout | Where the App's private key lies |
| `REPAIR_PROJECTS` | Worker | Where the bot may open pull requests. Without it, there are only checks |
| `GEMINI_KEY_FILE` | Worker | Where the Gemini key lies. Without it, there are no AI repairs |
| `AI_REPAIRS` | Worker | Which problems the AI may repair, for example `script-injection`. Not set means all three, `none` means none |

### 3. Programs

| Command | What it does |
|---|---|
| `python -m workflow_fixer.bot.database` | Creates the tables and one database user per program |
| `python -m workflow_fixer.bot.worker` | Does the jobs. With `--drain`, it stops when nothing is left |
| `python -m workflow_fixer.bot.lookout` | Finds pushes whose message got lost. Run it every few minutes |
| `python -m workflow_fixer.bot.ai_limits on 20` | Allows 20 AI calls a day. `off` stops them, `show` shows the state |

The AI is off until you switch it on. Google may use what is sent on Gemini's free plan, so only use it for workflows that may be read by others.

[deployment.md](deployment.md) shows how to run all of this in Azure.

## Checks

```powershell
.venv\Scripts\ruff check .
.venv\Scripts\ruff format --check .
.venv\Scripts\mypy
.venv\Scripts\pytest
```

The tests that save jobs need PostgreSQL. Without one they are skipped, and `pytest` says so. To run them too, start an empty database first:

```powershell
docker run -d --name fixer-test-db -p 127.0.0.1:55432:5432 -e POSTGRES_USER=fixer -e POSTGRES_PASSWORD=local_only -e POSTGRES_DB=fixer_test postgres:17
$env:TEST_DATABASE_URL = "postgresql+psycopg://fixer:local_only@127.0.0.1:55432/fixer_test"
```

After a change to the dependencies in `pyproject.toml`, this writes the exact versions for the Docker image:

```powershell
docker run --rm -v "${PWD}:/project" -w /project python:3.12-slim python tools/lock_requirements.py
```
