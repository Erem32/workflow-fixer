# Architecture

How workflow-fixer works, from a push to a merged repair. The [README](../README.md) has the short version, and
[decisions.md](decisions.md) explains why it is built this way.

## Components

| Component | Runs as | Job |
|---|---|---|
| **Website** | Azure Container App, 0 to 1 copies | Public scanner, and `POST /github` for GitHub's push messages |
| **Worker** | Container Apps job, started by KEDA | Scans commits, writes checks, repairs files, opens pull requests |
| **Lookout** | Container Apps job, every 5 minutes | Finds pushes whose message got lost |
| **Setup** | Container Apps job, during a deploy | Creates tables and database users |
| **Database** | Azure Database for PostgreSQL 17 | Jobs, attempts, reports, saved AI answers, the daily AI limit |

All four programs share one container image. Only the command differs.

## The path of a push

### 1. GitHub's message arrives

GitHub signs every message with a shared secret. `bot/messages.py` checks the signature (HMAC SHA-256) before it reads the content, and compares it
in constant time. The size is counted while the bytes arrive, with a limit of 1 MB.

Only a push to the default branch of an allowed project counts. Other branches, tags and deleted branches are ignored, so the bot never reacts to
its own branches.

### 2. One job per commit

The job's key is a hash of the project and the commit. If GitHub reports the same push twice, even at the same moment, the database accepts only
the first one. If the database can't be reached, the answer is 503.

GitHub doesn't repeat a failed message. For that case the lookout asks GitHub every 5 minutes for the newest commit and saves the job with the same
key. It only sees the newest commit, so if two messages are lost within 5 minutes, only the second push is checked.

### 3. The database starts the worker

KEDA runs [one SQL query](../infra/bot/due_jobs.sql) every 30 seconds. It counts jobs that are ready now: new ones, retries whose time has come, and
jobs whose worker died. If there are any, Azure starts the worker. The worker does everything that is waiting, then stops.

The query ignores jobs that have been ready for more than an hour. Without that, a worker that can't start would be started every 30 seconds forever.

### 4. The scan

The worker signs in as a GitHub App and gets a token for this one project, valid for at most an hour. It downloads only the workflow files of
exactly this commit. Six independent rules read them. No workflow is ever run.

The result becomes a check on the commit, with a note next to each affected line. GitHub accepts 50 notes per request. If a worker dies in
between, the next attempt adds only the missing ones.

### 5. The repair

For each file and kind of problem, the scan saves one `repair_file` job. One failing repair therefore doesn't repeat the others.

The worker repairs the newest version of the file on the default branch. After its own check it writes a commit to a separate branch and opens a pull
request. The branch name is made from the file and the problem, so the same repair never appears twice.

The bot keeps no memory of its own about pull requests. Each run asks GitHub what is there and does only what is missing:

| What GitHub says | What the bot does |
|---|---|
| A pull request is open, the file hasn't changed | Nothing |
| One is open, the file has changed | A new commit on the same branch |
| Somebody closed it without merging | Doesn't suggest this repair again |
| A person has committed to the branch | Nothing. Somebody is working there |
| A branch without a pull request | Finishes the interrupted run |

## Jobs and failures

The jobs run on [Distributed-Cloud-Scheduler](https://github.com/Erem32/Distributed-Cloud-Scheduler), installed as a package at one exact commit.

- **Claiming:** `SELECT … FOR UPDATE SKIP LOCKED`, so two workers never get the same job.
- **Lease:** a job belongs to a worker for 5 minutes. After that, another one may take it.
- **Fencing token:** every claim gets its own token. A worker that was only slow, not dead, can't overwrite a newer result.

| What happened | Another attempt? |
|---|---|
| GitHub doesn't answer, or its hourly limit is used up | Yes, up to 20 attempts, about 68 minutes together |
| GitHub doesn't know the commit | No |
| An unexpected error, or a scan that is too slow | Twice more at most |
| The AI service is busy | After about 2 minutes, 30 minutes and 3 hours |
| Today's AI limit is used up | The next day |

Errors are saved as short codes such as `github_unreachable`. The full text could contain something private.

## Repairs

### Pinning actions, without AI

`unpinned-action` has exactly one right answer: the commit that the tag points to now. Plain code asks GitHub for it and changes only this place.

### The AI repairs

`script-injection`, `excessive-permissions` and `unsafe-artifact-transfer` need judgement. They share one loop (`repair/ai_repair.py`):

1. **Can it be repaired safely at all?** If the code can't tell for sure how a script behaves, the problem is only reported.
2. **Ask.** The question holds only the part that has to change, without the project's or the file's name. The workflow's text stands inside a fence
   whose name is a hash of that text, so the text can't close it. If something looks like a password or a key, nothing is sent.
3. **Answer.** Gemini returns JSON with a few named values. It never writes YAML.
4. **Write.** Plain code puts the values into the file.
5. **Check.** If the check says no, the next question contains the answer and the reasons. There are at most 3 tries.

### The check

It trusts neither the AI nor the code that wrote the file. Every point has to pass:

- The file is still a readable workflow.
- The problem is gone, and there is no new one.
- Only the allowed place has changed. Everything else is the same, character by character.

Each kind adds its own:

| Problem | Extra check |
|---|---|
| `script-injection` | The new script is the old one, with only the outside values replaced by variables. Each variable holds exactly the expression that stood there |
| `excessive-permissions` | Only names and levels that GitHub knows, never `write-all`. If no permissions were set, `write` is never added |
| `unsafe-artifact-transfer` | The download goes to a new folder below `${{ runner.temp }}`. In later scripts, only this folder may appear in front of a file's name. A downloaded file may be read, never run |

Some things can't be proven by reading a file, for example that smaller permissions are enough. Every pull request says what to look at.

### Limits for the AI

A switch and a daily limit are in the database, and a deploy never changes them. Counting a call is a single SQL statement, so two workers can't
both take the last one. Answers are saved, so the same question is not sent twice.

## Security model

| Component | In the database | Secrets it can read |
|---|---|---|
| Website | Read and add jobs | Its database password, the webhook secret |
| Lookout | Read and add jobs | Its database password, the App's key |
| Worker | Read, add and change jobs | Its database password, KEDA's password, the App's key, the Gemini key |
| KEDA | Read 4 columns of one table | Its own password |
| Setup | Everything. It creates the tables | The five database passwords |

- The website is the only part strangers can reach, and it never gets the App's key.
- Terraform creates the database passwords and puts them into the Key Vault. They are not in its state.
- The bot asks GitHub for a token with write access only when there is something to write.

| Who | What they can reach |
|---|---|
| A visitor of the website | The scanner for public projects, with limits. No AI and no bot |
| Somebody who sends messages to the bot | Nothing without the right signature |
| Somebody who opens a pull request in a watched project | Nothing. Only pushes to the default branch count |
| Somebody who hides orders for the AI in a workflow | At worst, a refused repair |

**Known limits of this model:**

- GitHub's write access is valid for all branches. That the bot never writes to the default branch and never merges is ensured by its own code, in
  [one file](../src/workflow_fixer/bot/repository.py).
- The database accepts connections from inside Azure, because KEDA has no fixed address. Its protection is encryption and a random password of 48
  characters per user.
- Whoever may push to `main` can deploy, and could reach the secrets that way.

## The public scanner

Each visitor may check 10 projects per minute, and all together 300 per hour. Behind Azure's proxy, only the last address in `X-Forwarded-For` counts,
because a visitor can invent the others. Results are remembered for 10 minutes, and many requests for the same project lead to one scan.

A scan takes at most 100 files, 1 MB together and 10 seconds for the download. Scans run in their own threads, so a large one doesn't block the
website.

## Tests

`tests/` has the same folders as `src/`. No test uses the internet, the real AI or Azure: small stand-ins for GitHub and Gemini give the answers. The
tests around jobs use a real PostgreSQL, because only that shows how locks behave.

`tests/examples` holds 11 cases, each as a `bad` and a `good` workflow. Every bad one must give exactly one finding, every good one none.
