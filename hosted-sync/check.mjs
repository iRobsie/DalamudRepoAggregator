import assert from "node:assert/strict";
import worker from "./worker.mjs";

const controller = { scheduledTime: Date.UTC(2026, 11, 11) };
await assert.rejects(worker.scheduled(controller, {}), /Missing GitHub/);
globalThis.fetch = async (url, request) => {
  assert.equal(url, "https://api.github.com/repos/iRobsie/DalamudRepoAggregator/actions/workflows/sync.yml/dispatches");
  assert.equal(request.method, "POST");
  assert.equal(request.redirect, "manual");
  assert.equal(request.headers.Authorization, "Bearer mock-token");
  assert.deepEqual(JSON.parse(request.body), { ref: "main" });
  return Response.json({ workflow_run_id: 123 });
};
await worker.scheduled(controller, { GITHUB_DISPATCH_TOKEN: "mock-token" });
globalThis.fetch = async () => new Response(null, { status: 403 });
await assert.rejects(worker.scheduled(controller, { GITHUB_DISPATCH_TOKEN: "mock-token" }), /HTTP 403/);
globalThis.fetch = async () => new Response(null, { status: 302, headers: { Location: "https://example.com" } });
await assert.rejects(worker.scheduled(controller, { GITHUB_DISPATCH_TOKEN: "mock-token" }), /HTTP 302/);
assert.equal(worker.fetch, undefined);
console.log("Hosted worker dispatch checks passed.");
globalThis.fetch = async (url, request) => {
  assert.equal(url, "https://api.github.com/repos/iRobsie/DalamudRepoAggregator/actions/workflows/scheduled-sync.yml/dispatches");
  assert.deepEqual(JSON.parse(request.body), { ref: "main" });
  return Response.json({ workflow_run_id: 456 });
};
await worker.scheduled({ ...controller, cron: "7,22,37,52 * * * *" }, { GITHUB_DISPATCH_TOKEN: "mock-token" });
