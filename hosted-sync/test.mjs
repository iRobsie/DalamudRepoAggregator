import assert from "node:assert/strict";
import { watchdog } from "./watchdog.mjs";

const now = Date.now();
const time = minutes => new Date(now - minutes * 60000).toISOString();
const success = minutes => ({ status: "completed", conclusion: "success", updated_at: time(minutes) });
const active = { id: 1, status: "queued", created_at: time(1) };
const failed = { status: "completed", conclusion: "failure" };
let posts = 0;
function check(runs, result = success(0), independent = [], filtered = [success(45)]) {
  let clock = now;
  return watchdog(async (path, method) => {
    if (path === "workflows/sync.yml/runs?branch=main&per_page=100") return { workflow_runs: runs };
    if (path.startsWith("runs?")) return { workflow_runs: independent };
    if (path.includes("status=success")) return { workflow_runs: filtered };
    if (path.endsWith("per_page=10")) return { workflow_runs: runs };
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
console.log("Watchdog checks passed");
