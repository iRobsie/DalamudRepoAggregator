# Dalamud Repo Aggregator

I made this because I wanted to be lazy and add one URL in Dalamud instead of a million different repositories. It's for my personal setup, and you can use it too.

**Repo URL:** [pluginmaster.json](https://raw.githubusercontent.com/iRobsie/DalamudRepoAggregator/main/pluginmaster.json)

Add it under `/xlsettings → Experimental → Custom Plugin Repositories`. Keep the original repos enabled for plugins you already installed until you've verified a reinstall from the aggregate. Dalamud ties updates to the URL each plugin was installed from.

## Plugin approvals

Open [Pull requests](https://github.com/iRobsie/DalamudRepoAggregator/pulls) and
look for **Approve plugin**. Each automated request proposes one file in
`approvals/`. Review the untrusted metadata, publisher and every URL in Files
changed. A request is a snapshot. Check that the source is still current.
There is no automatic approval or package execution.

- **Merge** to approve the rule. A push to main triggers validation and publication.
- **Close without merging** to reject the case-insensitive internal name across
  versions and feeds. To reconsider, reopen the original request if possible or
  add a reviewed approval manually.
- **Leave open** to keep it pending. Syncs do not comment, refresh or reissue it.

The queue uses the repository's bot PR history, including closed requests, and
creates at most five requests per sync. Keep that history intact. Revoked or
previously published plugins, ambiguous sources and security changes to approved
plugins require separate review. Feed failures can still trigger Actions alerts.
GitHub's repository setting allowing Actions to create and approve pull requests
must stay enabled. The queue only creates requests.

The initial approved-plugins.json records the existing published set. Review a new
plugin independently before adding its lowercase InternalName, exact manifest URL
(source), author and each allowed download URL. Use {version} for the channel
version or {short} for one trailing .0 omitted. Check install, update and testing
separately. Run python scripts/manage.py sync --dry-run before committing.
For an approved plugin, new stable and testing versions publish automatically.
Missing channel rules can reuse the approved versioned asset, a matching sibling
ZIP (latest, install, update or testing) or the corresponding Puni.sh endpoint
under the same plugin ID and name. Explicit channel rules take precedence.
Source, author and unrelated path changes still require review. Adding a testing
channel does not enable testing in your client.

The management approval flag does not override this policy. Unapproved entries
are held for review. A previously approved entry can remain published while a
replacement is held. Remove the approval to revoke the plugin and verify the next
published index. Approve a migration destination only after checking the publisher.

## Package integrity

Monitor package integrity runs daily on GitHub and can be dispatched manually.
It streams public ZIPs without extracting or running them. It records first-seen
SHA-256 values per plugin, link type and version in .github/package-hashes.json.
New versions are sampled at the next run. Existing versions are rechecked after
seven days to limit transfer and upstream download counts. The monitor fails on
unavailable packages, unexpected redirects or changed bytes. It keeps the old hash
on mismatch. Investigate the publisher and independently verify the replacement
before manually approving a new hash. Revoke affected approvals if appropriate.
These observations are not signatures or install-time enforcement. Mutable URLs
may change between checks. The monitor does not stop active clients from downloading.

## Source changes

Every sync checks all eligible plugins, including pinned ones, for newer stable or testing
versions at competing feeds, retirement notices, missing entries and failed upstream checks.
Healthy updates publish before the workflow fails on unresolved source checks.

Publish changes from the previous official source first. On a subsequent sync the same
published changelog must still direct the move, for example with a line such as
"New repository: https://raw.githubusercontent.com/owner/project/main/repo.json".
Both feeds must pass fresh checks, retain plugin identity and publisher, and preserve
stable and testing versions and API levels without downgrade. Only the named plugin moves.
New feed discovery accepts raw GitHub JSON and Puni.sh repositories, up to five per run.
Existing disabled feeds and include filters are respected. Ambiguous moves require review.

Review the synchronization summary when a source is flagged. Verify the publisher's migration
notice or canonical repository redirect, plugin identity, API levels and download locations
before changing a feed. Update a renamed feed in place or select the confirmed destination
for just the moved plugin in `repositories.json`. Preserve unrelated publishers and include lists.
A higher version alone never authorizes a publisher change. Verify the next sync and the public index.

## Sources and credits

Thanks to [goatcorp and the Dalamud contributors](https://github.com/goatcorp/Dalamud), [Puni.sh](https://puni.sh/), [NightmareXIV](https://github.com/NightmareXIV), [OhKannaDuh](https://github.com/OhKannaDuh), and all the authors and maintainers behind the [upstream feeds](repositories.json).

The index also includes selected plugins from:

- [UnknownX7](https://github.com/UnknownX7/DalamudPluginRepo) for Cammy, NoClippy, and ReAction.
- [FFXIV Combat Reborn](https://github.com/FFXIV-CombatReborn/CombatRebornRepo) for BossMod Reborn, GatherBuddy Reborn, Passport Checker Reborn, and Rotation Solver Reborn.
- [anomalousgamer and contributors](https://github.com/anomalousgamer/FriendLoginNotifier) for Friend Activity, and [monstersghost and contributors](https://github.com/monstersghost/PenumbraOrganizerPlugin) for Penumbra Organizer.

Standalone feeds also come from [Aether Remote](https://github.com/aetherremote/AetherRemote), [Aspher0](https://github.com/Aspher0/BypassEmote), [Serifine](https://github.com/serifine/XIV-Chat-Tools), [xan_0](https://github.com/xanunderscore/CopeSeetheMeld), [Aireil](https://github.com/Aireil/FFLogsViewer), and [CandyApple](https://github.com/CandyAppleUwU/SlappyGrabby). Thanks also to the teams behind [Lightless Sync](https://git.lightless-sync.org/Lightless-Sync/LightlessClient), [PlayerSync](https://playersync.io/), [Project GagSpeak](https://github.com/Project-GagSpeak/client), and [Sundouleia](https://github.com/Sundouleia/client).

An optional per-feed `include` list in the registry limits what this index publishes from that feed. I maintain the index, not the plugins. The plugins belong to their respective creators; the index links to upstream downloads and does not host or modify their packages.

## Hosted sync watchdog

Cloudflare dispatches sync.yml at minutes 04, 19, 34 and 49 UTC. Three minutes
later it dispatches scheduled-sync.yml. GitHub also schedules that watchdog
independently at 11, 26, 41 and 56. GitHub may delay or skip scheduled runs.

Before automatic recovery the watchdog rechecks repository-wide successes and
workflow-specific successes and refreshes active runs.
The watchdog checks successful main syncs, including runs with no changes.
New or changed approval holds fail the sync once for GitHub notifications.
Unchanged holds stay in the summary and do not fail subsequent runs. The tracked
.github/approval-alerts.json stores fingerprints of the source, author, versions,
API levels, channel links, migration targets and approval rule. A clean resolution
clears the fingerprint so a recurrence can alert again. Download counts and timestamps
do not trigger alerts. Independent failures still fail the workflow. The watchdog
counts it as a completed publication only when synchronization, publication and
queue processing succeeded and the sole failure is the dedicated approval step.
This also applies to a running sync or a recovery that finishes with a hold.
After 30 minutes without a confirmed publication it monitors an active run or dispatches one
recovery with the workflow token. An unsuccessful recovery fails the watchdog
run. Enable GitHub Actions failure notifications to receive alerts. A total
Actions outage prevents both recovery and notification until service resumes.

Use Run workflow on Plugin sync watchdog with exercise enabled to verify a
real sync. Test locally with node hosted-sync/check.mjs and node hosted-sync/test.mjs.
Deploy hosted-sync/wrangler.toml to the existing Worker with its
GITHUB_DISPATCH_TOKEN secret preserved. No local task is required.
