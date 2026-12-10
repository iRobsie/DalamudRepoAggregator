# Dalamud Repo Aggregator

I made this because I wanted to be lazy and add one URL in Dalamud instead of a million different repositories. It's for my personal setup, and you can use it too.

**Repo URL:** [pluginmaster.json](https://raw.githubusercontent.com/iRobsie/DalamudRepoAggregator/main/pluginmaster.json)

Add it under `/xlsettings → Experimental → Custom Plugin Repositories`. Keep the original repos enabled for plugins you already installed until you've verified a reinstall from the aggregate. Dalamud ties updates to the URL each plugin was installed from.

**Use the original feeds for [Customize+](https://raw.githubusercontent.com/Ottermandias/SeaOfStars/main/repo.json) and [Loporrit Sync](https://plugin.lop-sync.com/repo.json).** Customize+ checks its install source, and Loporrit Sync can remove the feed it was installed from when it switches to its official feed. These two entries are intentionally not indexed here.

## Sources and credits

Thanks to [goatcorp and the Dalamud contributors](https://github.com/goatcorp/Dalamud), [Puni.sh](https://puni.sh/), [NightmareXIV](https://github.com/NightmareXIV), [OhKannaDuh](https://github.com/OhKannaDuh), and all the authors and maintainers behind the [upstream feeds](repositories.json).

The index also includes selected plugins from:

- [Sea of Stars](https://github.com/Ottermandias/SeaOfStars) and the maintainers of Penumbra, Glamourer, Simple Heels, Heliosphere, Brio, and Moodles.
- [UnknownX7](https://github.com/UnknownX7/DalamudPluginRepo) for Cammy, NoClippy, and ReAction.
- [FFXIV Combat Reborn](https://github.com/FFXIV-CombatReborn/CombatRebornRepo) for BossMod Reborn, GatherBuddy Reborn, Passport Checker Reborn, and Rotation Solver Reborn.
- [anomalousgamer and contributors](https://github.com/anomalousgamer/FriendLoginNotifier) for Friend Activity, and [monstersghost and contributors](https://github.com/monstersghost/PenumbraOrganizerPlugin) for Penumbra Organizer.

Standalone feeds also come from [Aether Remote](https://github.com/aetherremote/AetherRemote), [Aspher0](https://github.com/Aspher0/BypassEmote), [Serifine](https://github.com/serifine/XIV-Chat-Tools), [xan_0](https://github.com/xanunderscore/CopeSeetheMeld), [Aireil](https://github.com/Aireil/FFLogsViewer), and [CandyApple](https://github.com/CandyAppleUwU/SlappyGrabby). Thanks also to the teams behind [Lightless Sync](https://git.lightless-sync.org/Lightless-Sync/LightlessClient), [PlayerSync](https://playersync.io/), [Project GagSpeak](https://github.com/Project-GagSpeak/client), and [Sundouleia](https://github.com/Sundouleia/client).

An optional per-feed `include` list in the registry limits what this index publishes from that feed. I maintain the index, not the plugins. The plugins belong to their respective creators; the index links to upstream downloads and does not host or modify their packages.
