# Design decisions

Each decision with its reason, and what it costs.

| Decision | Why | The price |
|---|---|---|
| **The AI never writes a file.** It returns a few named values, and plain code writes them | It can't change anything else, because there is no way to say it | Only problems that fit into such values can be repaired |
| **The check doesn't use AI** | A second model can make the same mistake or follow the same hidden order | Unusual but correct repairs are refused |
| **Unclear means report, not repair** | A wrong repair is worse than none | Some repairable workflows are left to a person |
| **Only a person merges** | Reading a file can't prove that a repair is right | Every repair waits for somebody |
| **Workflows are read, never run** | A stranger's file is untrusted | Some problems only show while running |
| **PostgreSQL is the queue** | A job, its attempts and its result change in one transaction. No second system to run | Fewer jobs per second than a dedicated queue, far more than this needs |
| **The scheduler is a separate project** | It has its own tests and can be used elsewhere | Its version has to be raised by hand |
| **The worker sleeps** | It only uses resources while there is work | About 20 to 30 seconds until it starts |
| **Deploys with 0%, 10%, 100%** | A broken version is found before everybody sees it | A deploy takes about 7 minutes |
| **GitHub signs in to Azure without a password** | There is no stored key that could leak | It only works from `main` |

## What is repaired, and what is only reported

| Problem | Repair | Why |
|---|---|---|
| `unpinned-action` | Plain code | There is one right answer. An AI could invent one |
| `script-injection` | AI | Names and quoting need judgement |
| `excessive-permissions` | AI | Somebody has to read what the job does |
| `unsafe-artifact-transfer` | AI | Later steps have to use the new folder |
| `secret-exposure` | Report only | The fix often needs a new secret, which only the owner can create |
| `dangerous-pull-request-target` | Report only | The fix changes what gets tested. That is the owner's decision |

## Things that turned out differently

**A cancelled deploy caused 28 seconds of errors.** In a test, "Cancel" only stopped the shell, while the deploy program went on and gave the visitors
to a version that was already switched off. Now the program receives the signal itself, and going back only counts after the split has stayed right for
about 25 seconds.

**A message to a sleeping website isn't lost.** GitHub gives up after 10 seconds, but Azure delivered the message once the website was awake. That was
seen twice and isn't promised by Azure, so the lookout stays.

**Merging needs a merge commit.** The bot's commits carry `[skip ci]`, so that a changed workflow doesn't start before somebody has read it. With squash or
rebase, these words reach `main` and the checks don't run there. Every pull request says so.

**The AI service is often busy.** At first a repair gave up after three attempts within minutes. Now the job waits, up to 3 hours, without a running
worker. If there was a newer push meanwhile, the job stops, because that push has its own.
