const endpoint = "https://api.github.com/repos/iRobsie/DalamudRepoAggregator/actions/workflows/sync.yml/dispatches";

export default {
  async scheduled(controller, env) {
    if (!env.GITHUB_DISPATCH_TOKEN) throw new Error("Missing GitHub dispatch credential");
    const watchdog = controller.cron === "7,22,37,52 * * * *";
    const url = watchdog ? endpoint.replace("/sync.yml/", "/scheduled-sync.yml/") : endpoint;
    const response = await fetch(url, {
      method: "POST",
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${env.GITHUB_DISPATCH_TOKEN}`,
        "Content-Type": "application/json",
        "User-Agent": "dalamud-aggregator-hosted-sync",
        "X-GitHub-Api-Version": "2026-03-10",
      },
      body: JSON.stringify({ ref: "main" }),
      redirect: "manual",
      signal: AbortSignal.timeout(20000),
    });
    if (!response.ok) throw new Error(`GitHub dispatch failed with HTTP ${response.status}`);
    const run = await response.json();
    if (!Number.isSafeInteger(run.workflow_run_id)) throw new Error("GitHub did not return a run ID");
    console.log(`GitHub accepted ${watchdog ? "watchdog" : "sync"} requested by the hosted timer at ${new Date(controller.scheduledTime).toISOString()}: run ${run.workflow_run_id}`);
  },
};
