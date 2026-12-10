# Dalamud Repository Aggregator

**Dalamud manifest:** [pluginmaster.json](https://raw.githubusercontent.com/iRobsie/DalamudRepoAggregator/main/pluginmaster.json)

I made this because I wanted to be lazy and add one URL in Dalamud instead of a million different repositories. I maintain this index. The upstream plugins and repositories belong to their respective developers, and Dalamud still downloads each plugin from its publisher.

## Install and migrate

1. In FFXIV, open `/xlsettings` → **Experimental** → **Custom Plugin Repositories**.
2. Paste `https://raw.githubusercontent.com/iRobsie/DalamudRepoAggregator/main/pluginmaster.json`, click **+**, enable it, and save. Open `/xlplugins` to check the available entries.
3. Keep each old repository enabled while any installed plugin still needs it. Dalamud records the exact third-party source URL on installation, checks it for updates, and can treat plugins as orphaned when the source is removed. Adding the aggregate does not reassign existing installations.
4. To migrate an existing plugin, first back up its settings and note its profile and testing selection. Compare its author and download source with the aggregate, then reinstall a representative plugin from the aggregate using Dalamud's installer. Verify its settings, profile, launch, and updates before migrating others. If an entry is missing or a plugin currently works only from its original source, keep that source enabled. Skip migration entirely if you want to keep the current installs as they are.

> Dalamud custom repo: open `/xlsettings → Experimental → Custom Plugin Repositories`, add `https://raw.githubusercontent.com/iRobsie/DalamudRepoAggregator/main/pluginmaster.json`, and save. Keep existing plugin sources enabled until you verify migration.

## Manage upstreams

Maintainers can open [Manage upstream repositories](https://github.com/iRobsie/DalamudRepoAggregator/actions/workflows/manage.yml), choose **add** or **import**, paste URLs or text containing them, and run it on `main`. Start with **Preview only** if reviewing a new collection. The same workflow provides **remove**, **disable**, **enable**, **validate**, **discover**, and **sync**. GitHub limits the size of manual dispatch input, so use the CLI for large files.

`repositories.json` is the upstream registry. A row needs only a URL. `enabled` defaults to true and `priority` to zero. Edit the registry to set a higher priority or to pin an internal name to a configured URL in `overrides`. Use only public URLs whose manifests the publisher makes available for indexing. Edit and push the registry locally for manual priority and override changes.

```sh
python scripts/manage.py list
python scripts/manage.py add 'https://example.org/plugins.json' --dry-run
python scripts/manage.py import repositories.txt dalamudConfig.json
python scripts/manage.py import -
python scripts/manage.py discover --collection 'https://example.org/public-list.html'
python scripts/manage.py disable 'https://example.org/plugins.json'
python scripts/manage.py sync
```

Python 3.12 or later is sufficient for regular use. For Zstandard input, install the optional `zstandard` package and run `python scripts/manage.py import export.zst --dry-run`. Inputs can contain plain URLs, JSON config, Markdown, HTML, or Discord excerpts. Public HTML collection URLs are an explicit discovery operation. GitHub repository links probe conventional manifest names at the default branch or a supplied tree path. Use a direct manifest URL for unconventional filenames. Discord message links are reported as unresolved. Authenticated collections and URLs with query parameters require separate review. File contents are read locally and never committed by the tooling.

## Synchronization and trust

[GitHub Actions](https://github.com/iRobsie/DalamudRepoAggregator/actions/workflows/sync.yml) targets every 15 minutes at :04, :19, :34, and :49 UTC, and also runs manually and after registry or aggregator code pushes. GitHub may delay the schedule or disable it after 60 days of inactivity. Check recent runs and the job summary if the index looks stale. The raw GitHub URL can briefly serve a cached response after a push.

- A case-insensitive `InternalName` identifies a conflict. Identical manifests use registry priority and then URL ordering on first selection. Existing plugin identities remain anchored to their previously selected source. Nonidentical first-time collisions require an override. Version numbers and shared download hosts alone are insufficient to establish publisher identity.
- The engine retains each upstream snapshot for seven UTC days after its last successful observation. Complete outages and partial failures that would drop over a third of the published index hold publication. Review persistent holds and disable a withdrawn source explicitly. A large clean removal requires the same removal set on a later UTC day or explicit approval. A new publisher, download host, or known hosting project requires approval while retained state is available.
- The runner uses HTTPS, bounds fetches, checks redirect destinations and pins connections to validated public DNS addresses. It uses conditional requests when provided. Trust decisions are stored with the publication and the Actions cache keeps freshness and conditional headers between changes. Timestamp-only runs and download-counter changes alone do not create publication commits. Published counters refresh when the same plugin's other metadata changes.
- Aggregation is neither a plugin security audit nor an endorsement. Third-party binaries retain their original publishers, guarantees, and terms. Client filtering for API version, testing eligibility, hidden entries, bans, and collisions with the official repository still applies. A plugin's optional integration or runtime dependency may require separate configuration or installation.

For implementation details on source tracking and update selection, see [Dalamud's plugin manager](https://github.com/goatcorp/Dalamud/blob/2f9bd33961e590f42de00913b9a62fd148888d2d/Dalamud/Plugin/Internal/PluginManager.cs) and [repository parser](https://github.com/goatcorp/Dalamud/blob/2f9bd33961e590f42de00913b9a62fd148888d2d/Dalamud/Plugin/Internal/Types/PluginRepository.cs).
