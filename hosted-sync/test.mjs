import assert from "node:assert/strict";
import { watchdog } from "./watchdog.mjs";

const now = Date.now();
const time = minutes => new Date(now - minutes * 60000).toISOString();
const success = minutes => ({ status: "completed", conclusion: "success", updated_at: time(minutes) });
const active = { id: 1, status: "queued", created_at: time(1) };
const failed = { status: "completed", conclusion: "failure" };
let posts = 0;
function check(runs, result = success(0), independent = [], filtered = [success(45)], steps = [], refreshed = runs) {
  let clock = now;
  return watchdog(async (path, method) => {
    if (path === "workflows/sync.yml/runs?branch=main&per_page=100") return { workflow_runs: runs };
    if (path.endsWith("/jobs?filter=latest")) {
      return { total_count: 1, jobs: [{ conclusion: "failure", steps }] };
    }
    if (path.startsWith("runs?")) return { workflow_runs: independent };
    if (path.includes("status=success")) return { workflow_runs: filtered };
    if (path.endsWith("per_page=10")) return { workflow_runs: refreshed };
    if (path === "runs/1") return runs[0] = result;
    if (path === "runs/2") return result;
    assert.equal(path, "workflows/sync.yml/dispatches");
    assert.equal(method, "POST");
    posts++;
    return { workflow_run_id: 2 };
  }, async ms => { clock += ms; }, () => clock);
}
assert.equal(await check([failed, success(30)]), "healthy");
assert.equal(await check([active]), "recovered");
assert.equal(await check([], null, [{ ...success(4), path: ".github/workflows/sync.yml" }]), "healthy");
assert.equal(await check([], null, [], [success(3)]), "healthy");
await assert.rejects(check([], null, [], []), /Cannot confirm/);
assert.equal(posts, 0);
assert.equal(await check([success(31)]), "recovered");
assert.equal(posts, 1);
await assert.rejects(check([active], failed), /Recovery failure/);
assert.equal(posts, 2);
await assert.rejects(check([], active), /Timed out/);
assert.equal(posts, 3);
await assert.rejects(watchdog(async () => { throw Error("Forbidden"); }), /Forbidden/);
const held = { ...failed, id: 17, updated_at: time(4) };
const published = ["Manage and synchronize", "Publish changed index and registry",
  "Queue new plugins for human approval"].map(name => ({ name, conclusion: "success" }));
const marker = { name: "Published with pending plugin approvals", conclusion: "failure" };
const steps = [...published, marker];
const checkHold = (runs, result = success(0), evidence = steps, refreshed = runs) =>
  check(runs, result, [], [success(45)], evidence, refreshed);
assert.equal(await checkHold([held]), "healthy");
assert.equal(await checkHold([active], { ...held, id: 1 }), "healthy");
assert.equal(await checkHold([], null, steps, [held]), "healthy");
assert.equal(posts, 3);
assert.equal(await checkHold([], { ...held, id: 2 }), "healthy");
assert.equal(posts, 4);
assert.equal(await checkHold([{ ...held, updated_at: time(31) }]), "recovered");
assert.equal(await checkHold([held], success(0), [marker]), "recovered");
assert.equal(await checkHold([held], success(0), [...steps, { name: "Other", conclusion: "failure" }]), "recovered");
assert.equal(posts, 7);
console.log("Watchdog checks passed");
