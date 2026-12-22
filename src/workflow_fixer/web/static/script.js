"use strict";

// Names and messages can contain text a stranger wrote. Everything goes through element(), which
// only uses textContent: the browser shows such text and never reads it as HTML.

// A made-up file can hold tens of thousands of problems, which would freeze the page.
const MAX_SHOWN_PER_FILE = 200;

const form = document.getElementById("form");
const input = document.getElementById("project");
const checkButton = document.getElementById("check");
const statusLine = document.getElementById("status");
const result = document.getElementById("result");

function element(tag, className, text = "", children = []) {
  const made = document.createElement(tag);
  made.className = className;
  made.textContent = visible(text);
  made.append(...children);
  return made;
}

// Invisible characters could turn a line around or hide a part of it. Line breaks stay.
function visible(text) {
  return text.replace(/(?!\n)\p{C}/gu, "?");
}

function count(number, thing) {
  return `${number} ${thing}${number === 1 ? "" : "s"}`;
}

// "script-injection" -> "Script injection"
function title(ruleId) {
  const words = ruleId.replaceAll("-", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function showProblem(finding) {
  const step = finding.step_index;
  const node =
    step === null
      ? element("span", "node whole")
      : element("span", "node", "", [element("span", "hidden-text", "Step "), String(step)]);
  const heading = element("p", "problem", title(finding.rule_id), [
    element("span", `severity ${finding.severity}`, finding.severity),
  ]);
  return element("li", "", "", [node, heading, element("p", "why", finding.message)]);
}

// One line per job, in the order of the file. Problems of the whole workflow have no job.
function showTracks(findings) {
  const jobs = new Map();
  for (const finding of findings) {
    jobs.set(finding.job_id, [...(jobs.get(finding.job_id) ?? []), finding]);
  }
  const wholeWorkflowFirst = [...jobs].sort(([a], [b]) => (b === null) - (a === null));
  return wholeWorkflowFirst.flatMap(([job, problems]) => {
    problems.sort((a, b) => (a.step_index ?? 0) - (b.step_index ?? 0));
    return [
      element("h3", "job", job === null ? "Whole workflow" : `Job ${job}`),
      element("ol", "track", "", problems.map(showProblem)),
    ];
  });
}

function showFile(workflow) {
  const total = workflow.findings.length;
  const summary = total === 0 ? "The six rules found nothing here." : count(total, "problem");
  const parts = [
    element("h2", "", workflow.path.replace(".github/workflows/", "")),
    element("p", "", summary),
    ...showTracks(workflow.findings.slice(0, MAX_SHOWN_PER_FILE)),
  ];
  if (total > MAX_SHOWN_PER_FILE) {
    parts.push(element("p", "", `Only the first ${MAX_SHOWN_PER_FILE} problems are shown.`));
  }
  return element("section", total === 0 ? "file clean" : "file", "", parts);
}

function showUnread(errors) {
  return element("section", "unread", "", [
    element("h2", "", "These files could not be read, so they were not checked:"),
    ...errors.map((error) => element("pre", "", error)),
  ]);
}

// The website remembers an answer for 10 minutes. `seconds` is how old this one is.
function age(seconds) {
  return seconds < 60 ? "" : `, checked ${count(Math.floor(seconds / 60), "minute")} ago`;
}

function showReport(project, report, seconds) {
  const checked = report.workflows.length;
  const problems = report.workflows.reduce((sum, workflow) => sum + workflow.findings.length, 0);
  const found = problems === 0 ? "No known problems" : count(problems, "problem");
  statusLine.textContent = visible(
    checked === 0
      ? `${project}: nothing could be checked`
      : `${project}: ${found} in ${count(checked, "checked file")}${age(seconds)}`,
  );
  const byProblems = [...report.workflows].sort((a, b) => b.findings.length - a.findings.length);
  result.replaceChildren(
    ...(report.errors.length > 0 ? [showUnread(report.errors)] : []),
    ...byProblems.map(showFile),
  );
}

function showMessage(message, heading = "No result") {
  statusLine.textContent = heading;
  result.replaceChildren(element("p", "message", message));
}

// "github.com/owner/name/tree/main" -> "owner/name". The server refuses what isn't a project.
function projectName(text) {
  const address = text.match(/^(?:https?:\/\/)?(?:www\.)?github\.com\/([^/?#]+\/[^/?#]+)/i);
  return (address ? address[1] : text).replace(/(?:\.git)?\/?$/, "");
}

async function check(project) {
  checkButton.disabled = true;
  statusLine.textContent = visible(`Checking ${project} …`);
  result.replaceChildren();
  try {
    const response = await fetch(`/api/scan?project=${encodeURIComponent(project)}`);
    const report = await response.json();
    if (response.ok) {
      showReport(project, report, Number(response.headers.get("Age")));
    } else if (response.status === 429) {
      showMessage(report.errors.join("\n"), "One moment, please");
    } else {
      showMessage(report.errors.join("\n"));
    }
  } catch {
    showMessage("This website didn't answer properly. Try again later.");
  } finally {
    checkButton.disabled = false;
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  if (!checkButton.disabled) {
    check(projectName(input.value.trim()));
  }
});

for (const button of document.querySelectorAll("[data-project]")) {
  button.addEventListener("click", () => {
    input.value = button.dataset.project;
    form.requestSubmit();
  });
}
