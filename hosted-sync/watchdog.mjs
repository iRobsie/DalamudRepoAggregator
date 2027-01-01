import { setTimeout as sleep } from "node:timers/promises";
import { pathToFileURL } from "node:url";

async function github(path, method = "GET") {
  const url = "https://api.github.com/repos/" + process.env.GITHUB_REPOSITORY + "/actions/" + path;
  const response = await fetch(url, {
    method,
    headers: {
      Authorization: "Bearer " + process.env.GH_TOKEN,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2026-03-10",
      "Content-Type": "application/json",
    },
    body: method === "POST" ? JSON.stringify({ ref: "main" }) : undefined,
    signal: AbortSignal.timeout(20000),
    redirect: "error",
  });
  if (!response.ok) throw new Error(method + " " + path + " returned " + response.status);
  return response.json();
}

// Keep the Actions review alert while distinguishing it from a failed publication.
async function publishedWithHolds(api, run) {
  if (run.conclusion !== "failure" || !Number.isSafeInteger(run.id)) return false;
  const { jobs, total_count } = await api("runs/" + run.id + "/jobs?filter=latest");
  if (total_count !== 1 || jobs.length !== 1 || jobs[0].conclusion !== "failure") return false;
  const steps = jobs[0].steps ?? [];
  const failures = steps.filter(step => step.conclusion === "failure");
  const published = failures.length === 1 && failures[0].name === "Published with pending plugin approvals"
    && ["Manage and synchronize", "Publish changed index and registry", "Queue new plugins for human approval"]
      .every(name => steps.some(step => step.name === name && step.conclusion === "success"));
  if (published) console.log("Index synchronized with approvals pending " + run.html_url);
  return published;
}

export async function watchdog(api = github, wait = sleep, now = Date.now, observedId = null) {
  const workflow = "workflows/sync.yml/";
  const { workflow_runs: runs } = await api(workflow + "runs?branch=main&per_page=100");
  const minute = 60000;
  const age = date => (now() - Date.parse(date)) / minute;
  const checked = new Set();
  async function recentPublication(list) {
    for (const run of list) {
      if (age(run.updated_at) <= 30 && !checked.has(run.id)) {
        checked.add(run.id);
        if (await publishedWithHolds(api, run)) return true;
      }
    }
    return false;
  }
  const success = runs.find(run => run.conclusion === "success" && age(run.updated_at) <= 30);
  if (success && process.env.EXERCISE !== "true") {
    console.log("Healthy. Last successful sync " + success.html_url + " at " + success.updated_at);
    return "healthy";
  }

  if (process.env.EXERCISE !== "true") {
    if (await recentPublication(runs)) return "healthy";
    // A delayed or incomplete workflow listing is not evidence of an outage.
    await wait(10000);
    const recent = await api("runs?branch=main&status=success&per_page=100");
    const confirmed = recent.workflow_runs.find(run =>
      run.path === ".github/workflows/sync.yml" && age(run.updated_at) <= 30);
    if (confirmed) {
      console.log("Healthy on independent check " + confirmed.html_url);
      return "healthy";
    }
    const latest = await api(workflow + "runs?branch=main&status=success&per_page=5");
    if (!latest.workflow_runs.length || latest.workflow_runs.some(run => !Number.isFinite(age(run.updated_at)))) {
      throw new Error("Cannot confirm last successful sync");
    }
    if (latest.workflow_runs.some(run => age(run.updated_at) <= 30)) return "healthy";
    console.log("Confirmed stale sync. Last success " + latest.workflow_runs[0].updated_at);
    const refreshed = await api(workflow + "runs?branch=main&per_page=10");
    if (refreshed.workflow_runs.some(run => run.conclusion === "success" && age(run.updated_at) <= 30)) {
      return "healthy";
    }
    if (await recentPublication(refreshed.workflow_runs)) return "healthy";
    runs.unshift(...refreshed.workflow_runs);
  }

  const active = runs.find(run => run.id !== observedId && run.status !== "completed" && age(run.created_at) < 17);
  let id = active?.id;
  if (!active) {
    const result = await api(workflow + "dispatches", "POST");
    id = result.workflow_run_id;
  }
  if (!Number.isSafeInteger(id)) throw new Error("Missing sync run ID");
  console.log((active ? "Monitoring existing sync " : "Dispatched recovery ") + id);
  const deadline = now() + 18 * minute;
  while (now() < deadline) {
    await wait(15000);
    const run = await api("runs/" + id);
    if (run.status !== "completed") continue;
    if (run.conclusion === "success") {
      console.log("Verified successful sync " + run.html_url);
      return "recovered";
    }
    if (await publishedWithHolds(api, run)) return "healthy";
    if (active && observedId === null) {
      // Recheck for a concurrent success before making one recovery attempt.
      return watchdog(api, wait, now, id);
    }
    throw new Error("Recovery " + run.conclusion + " " + run.html_url);
  }
  throw new Error("Timed out verifying sync " + id);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  await watchdog();
}
