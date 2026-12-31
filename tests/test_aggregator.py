
import datetime as dt
import gzip
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import (Fetcher, PinnedHTTPS, atomic, encode, load_manifest, retry_delay,
                       select, sync, version)
from manage import edit, extract, import_sources, load_registry, read_input, registry_lock, resolve
from aggregate import normalize

ONE = "https://one.example/index"
TWO = "https://two.example/index"
DAY = "2026-12-09"


def entry(name="Example", **fields):
    return {"InternalName": name, "Name": name, "Author": "Author", "AssemblyVersion": "1.9",
            "DalamudApiLevel": 15, "DownloadLinkInstall": "/release.zip", **fields}


def registry(*urls):
    return {"repositories": [{"url": url} for url in urls], "overrides": {}}


class Responses:
    def __init__(self, **responses):
        self.responses = responses
        self.previous = {}

    def get(self, url, previous=None):
        self.previous[url] = previous
        data = self.responses[url]
        if isinstance(data, Exception):
            raise data
        if data == 304:
            return 304, {}, b"", url
        return 200, {"etag": '"tag"'}, encode(data), url


class ManifestTests(unittest.TestCase):
    def test_supported_shapes_and_channels(self):
        plugin = entry(TestingAssemblyVersion="1.10", DownloadLinkTesting="testing.zip",
                       TestingDalamudApiLevel="16", FutureField={"example": True})
        for value in ([plugin], {"plugins": [plugin]}, {"Plugins": [plugin]}, {"entries": [plugin]}):
            with self.subTest(shape=value):
                entries, invalid = load_manifest(encode(value), ONE)
                got = entries["example"]
                self.assertEqual(got["DownloadLinkInstall"], "https://one.example/release.zip")
                self.assertEqual(got["DownloadLinkTesting"], "https://one.example/testing.zip")
                self.assertEqual(got["TestingDalamudApiLevel"], 16)
                self.assertEqual(got["FutureField"], {"example": True})
                self.assertFalse(invalid)

    def test_legacy_flags_are_normalized_without_truthiness(self):
        rows = [
            entry("Stable", IsHide="False", IsTestingExclusive="FALSE"),
            entry("Testing", IsTestingExclusive="True", TestingAssemblyVersion="1.10",
                  DownloadLinkTesting="/test.zip"),
            entry("Malformed", IsHide="0"),
            entry("OtherFlag", LoadSync="False"),
        ]
        got, invalid = load_manifest(encode(rows), ONE)
        self.assertIs(got["stable"]["IsHide"], False)
        self.assertIs(got["stable"]["IsTestingExclusive"], False)
        self.assertIs(got["testing"]["IsTestingExclusive"], True)
        self.assertEqual(sum(invalid.values()), 2)

    def test_source_include_does_not_claim_excluded_identities(self):
        cfg = registry(ONE, TWO)
        cfg["repositories"][0]["include"] = ["Wanted"]
        manifests = {ONE: {"wanted": entry("Wanted"), "excluded": entry("Excluded")},
                     TWO: {"excluded": entry("Excluded", Author="Other")}}
        chosen, duplicates, conflicts = select(manifests, cfg, {})
        self.assertEqual({name: result[0] for name, result in chosen.items()},
                         {"wanted": ONE, "excluded": TWO})
        self.assertEqual((duplicates, conflicts), (0, []))

    def test_version_matches_numeric_order(self):
        self.assertGreater(version("1.10"), version("1.9"))
        self.assertGreater(version("1.2.0.0"), version("1.2"))
        for bad in ("1", "1.2-alpha", "1.2.3.4.5"):
            with self.assertRaises(ValueError):
                version(bad)

    def test_strict_json_and_bad_entries(self):
        for bad in (b'{"plugins":[],"plugins":[]}', b"[NaN]", b"<html>", b"null", b"[]"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                load_manifest(bad, ONE)
        good, invalid = load_manifest(encode([entry(), entry("../x"), entry("NUL")]), ONE)
        self.assertEqual(list(good), ["example"])
        self.assertEqual(sum(invalid.values()), 2)

    def test_distinct_developers_and_precedence(self):
        one = entry()
        two = entry(Author="Other", AssemblyVersion="99.1")
        setup = registry(ONE, TWO)
        setup["repositories"][1]["priority"] = 2
        chosen, dups, conflicts = select({ONE: {"example": one}, TWO: {"example": one}}, setup, {})
        self.assertEqual(chosen["example"][0], TWO)
        self.assertEqual((dups, conflicts), (1, []))
        chosen, dups, conflicts = select({ONE: {"example": one}, TWO: {"example": two}}, setup, {})
        self.assertEqual((chosen, dups, len(conflicts)), ({}, 1, 1))
        setup["overrides"]["Example"] = ONE
        self.assertEqual(select({ONE: {"example": one}, TWO: {"example": two}}, setup, {})[0]
                         ["example"][0], ONE)


class ImportTests(unittest.TestCase):
    def test_invalid_source_include_lists(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for only in ([], None, "Example", ["Example", "example"], ["../x"], [7]):
                with self.subTest(only=only), self.assertRaisesRegex(ValueError, "include"):
                    (root / "repositories.json").write_bytes(encode(
                        {"repositories": [{"url": ONE, "include": only}]}))
                    load_registry(root)

    def test_formats(self):
        for sample in (ONE, f"random {ONE}, {TWO}!", f"[first]({ONE})\n<{TWO}>",
                       json.dumps({"PluginRepos": [{"Url": ONE}]}), f'<a href="{ONE}">repo</a>'):
            self.assertEqual(extract(sample)[0], ONE)
        self.assertEqual(len(extract(" ".join(f"{ONE}/{i}" for i in range(600)))), 600)

    def test_normalization_and_github_resolution(self):
        raw = "https://raw.githubusercontent.com/user/repo/main/plugins.json"
        self.assertEqual(normalize("https://GitHub.com:443/user/repo/blob/main/plugins.json?raw=true#x"), raw)
        self.assertEqual(normalize(raw.replace("/main/", "/refs/heads/main/")), raw)
        probes = {}
        for name in ("pluginmaster.json", "PluginMaster.json"):
            probes[f"https://raw.githubusercontent.com/user/repo/HEAD/{name}"] = ValueError("HTTP 404")
        found = "https://raw.githubusercontent.com/user/repo/HEAD/plugins.json"
        probes[found] = [entry()]
        self.assertEqual(resolve("https://github.com/user/repo", Responses(**probes)), found)

    def test_import_validation_and_deduplication(self):
        setup = registry(ONE)
        client = Responses(**{TWO: [entry()], TWO + "/bad": []})
        values = [ONE, TWO, TWO, TWO + "/bad", "https://discord.com/channels/1/2/3"]
        self.assertEqual(import_sources(values, setup, client, True), 1)
        self.assertEqual(setup, registry(ONE, TWO))

    def test_registry_operations(self):
        setup = registry(ONE, TWO)
        edit(setup, "disable", [ONE])
        self.assertFalse(setup["repositories"][0]["enabled"])
        edit(setup, "enable", [ONE])
        self.assertTrue(setup["repositories"][0]["enabled"])
        setup["overrides"]["x"] = ONE
        edit(setup, "remove", [ONE])
        self.assertEqual(setup, registry(TWO))

    def test_zstd_input(self):
        try:
            import zstandard
        except ImportError:
            self.skipTest("optional zstandard not installed")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "input.zst"
            path.write_bytes(zstandard.ZstdCompressor().compress(f"[repo]({ONE})".encode()))
            self.assertEqual(extract(read_input(str(path))), [ONE])
            path.write_bytes(zstandard.ZstdCompressor().compress(b"a" * (32 * 1024 * 1024 + 1)))
            with self.assertRaisesRegex(ValueError, "decompressed input"):
                read_input(str(path))

    def test_concurrent_registry_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            with registry_lock(Path(directory)):
                child = subprocess.run(
                    [sys.executable, "-c", "from manage import registry_lock; from pathlib import Path;"
                     f"\nwith registry_lock(Path({directory!r})): pass"],
                    cwd=Path(__file__).resolve().parents[1] / "scripts", capture_output=True)
                self.assertNotEqual(child.returncode, 0)
                self.assertIn(b"locking", child.stderr.lower().replace(b"resource temporarily unavailable", b"locking"))


class NetworkTests(unittest.TestCase):
    def test_retry_after_and_timeouts(self):
        date = dt.datetime(2026, 12, 9, tzinfo=dt.UTC)
        self.assertEqual(retry_delay("Wed, 09 Dec 2026 00:00:05 GMT", 0, date), 5)
        client = Fetcher()
        with patch.object(client, "request", side_effect=TimeoutError), patch("aggregate.time.sleep"):
            with self.assertRaisesRegex(ValueError, "timeout"):
                client.get(ONE)
        with patch.object(client, "request", return_value=(429, {"retry-after": "3600"}, b"", ONE)):
            with self.assertRaisesRegex(ValueError, "retry deferred"):
                client.get(ONE)

    def test_restricted_destinations_and_redirect(self):
        for url in ("http://one.example/a", "https://127.0.0.1/a", "https://[::1]/a",
                    "https://x.local/a", "https://user@one.example/a", "https://169.254.169.254/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                normalize(url)
        with patch("aggregate.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("10.1.2.3", 443))]):
            with self.assertRaisesRegex(ValueError, "restricted DNS"):
                PinnedHTTPS("one.example").connect()
        with patch("aggregate.PinnedHTTPS") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 302
            response.getheaders.return_value = [("Location", "https://[::1]/index")]
            with self.assertRaisesRegex(ValueError, "restricted address"):
                Fetcher().get(ONE)

    def test_conditional_request(self):
        with patch("aggregate.PinnedHTTPS") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 304
            response.getheaders.return_value = []
            self.assertEqual(Fetcher().get(ONE, {"final": ONE, "etag": '"tag"',
                                                 "last-modified": "Wed, 09 Dec 2026 00:00:00 GMT"})[0], 304)
            headers = connection.return_value.request.call_args.kwargs["headers"]
            self.assertEqual(headers["If-None-Match"], '"tag"')
            self.assertIn("If-Modified-Since", headers)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.manifest = self.root / "pluginmaster.json"
        self.config = registry(ONE, TWO)

    def run_sync(self, responses, today=DAY, **kwargs):
        return sync(self.root, self.config, Responses(**responses), today=today, **kwargs)

    def test_aggregate_identity_and_noop(self):
        first = self.run_sync({ONE: [entry("Bee")], TWO: [entry("Aye")]})
        self.assertEqual(first["unique"], 2)
        stamp = self.manifest.stat().st_mtime_ns
        second = self.run_sync({ONE: 304, TWO: [entry("Aye")]})
        self.assertEqual(second["unchanged"], 1)
        self.assertFalse(second["changed"])
        self.assertEqual(stamp, self.manifest.stat().st_mtime_ns)
        self.assertEqual([item["InternalName"] for item in json.loads(self.manifest.read_bytes())],
                         ["Aye", "Bee"])

    def test_download_count_churn_does_not_publish(self):
        self.run_sync({ONE: [entry(DownloadCount=10)], TWO: []})
        result = self.run_sync({ONE: [entry(DownloadCount=11)], TWO: 304})
        self.assertFalse(result["changed"])
        self.assertEqual(result["updated"], 0)
        current = self.run_sync({ONE: [entry(DownloadCount=12, AssemblyVersion="2.0")], TWO: 304})
        self.assertEqual(current["updated"], 1)
        self.assertEqual(json.loads(self.manifest.read_bytes())[0]["DownloadCount"], 12)

    def test_outages_and_recovery(self):
        self.run_sync({ONE: [entry("A")], TWO: [entry("B"), entry("C"), entry("D")]})
        baseline = self.manifest.read_bytes()
        partial = self.run_sync({ONE: ValueError("timeout"), TWO: 304})
        self.assertEqual(partial["cached"], 1)
        self.assertEqual(self.manifest.read_bytes(), baseline)
        with self.assertRaisesRegex(ValueError, "held"):
            self.run_sync({ONE: ValueError("rate"), TWO: ValueError("invalid JSON")})
        self.assertEqual(self.manifest.read_bytes(), baseline)
        recovered = self.run_sync({ONE: [entry("A", AssemblyVersion="1.10")], TWO: 304})
        self.assertEqual(recovered["updated"], 1)

    def test_stale_expiration(self):
        self.run_sync({ONE: [entry("A")], TWO: [entry("B"), entry("C"), entry("D")]})
        end = self.run_sync({ONE: ValueError("timeout"), TWO: 304}, today="2026-12-17")
        self.assertEqual((end["expired"], end["removed"]), (1, 1))

    def test_removal_and_confirmed_empty(self):
        self.run_sync({ONE: [entry("A")], TWO: [entry("B")]})
        held = self.run_sync({ONE: [], TWO: 304})
        self.assertEqual(held["unique"], 2)
        empty = self.run_sync({ONE: [], TWO: 304}, today="2026-12-10")
        self.assertEqual(empty["removed"], 1)
        edit(self.config, "disable", [TWO])
        self.assertEqual(self.run_sync({ONE: 304}, today="2026-12-10")["unique"], 0)
        self.assertEqual(json.loads(self.manifest.read_bytes()), [])

    def test_sole_source_mass_removal_can_confirm(self):
        self.config = registry(ONE)
        self.run_sync({ONE: [entry()]})
        with self.assertRaises(ValueError):
            self.run_sync({ONE: []})
        self.assertEqual(self.run_sync({ONE: []}, today="2026-12-10")["removed"], 1)

    def test_handoff_publishes_old_source_changes_first_and_persists_pin(self):
        link = "https://github.com/owner/project/releases/download/v1/plugin.zip"
        old = entry(DownloadLinkInstall=link)
        announcement = {**old, "Changelog": "New repository: " + TWO, "AssemblyVersion": "1.10"}
        new = entry(DownloadLinkInstall=link.replace("v1", "v2"), AssemblyVersion="2.0")
        self.config["overrides"]["Example"] = ONE
        self.run_sync({ONE: [old], TWO: []})
        first = self.run_sync({ONE: [announcement], TWO: [new]})
        self.assertEqual(first["migrations"], 0)
        self.assertEqual(json.loads(self.manifest.read_bytes())[0]["AssemblyVersion"], "1.10")
        self.assertGreater(first["source_reviews"], 0)
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304}, dry_run=True)["migrations"], 1)
        self.assertEqual(self.config["overrides"]["Example"], ONE)
        result = self.run_sync({ONE: 304, TWO: 304})
        self.assertEqual((result["migrations"], result["source_reviews"]), (1, 0))
        self.assertEqual(load_registry(self.root)["overrides"], {"Example": TWO})
        self.assertEqual(json.loads(self.manifest.read_bytes())[0]["AssemblyVersion"], "2.0")
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304})["migrations"], 0)

    def test_discovered_feed_only_adds_announced_plugin(self):
        url = "https://raw.githubusercontent.com/org/project/main/repo.json"
        old = entry(Changelog="Moved to " + url, DownloadLinkInstall=ONE)
        self.config = registry(ONE)
        self.run_sync({ONE: [old]})
        result = self.run_sync({ONE: 304, url: [entry(DownloadLinkInstall=ONE), entry("Sibling")]})
        self.assertEqual((result["migrations"], result["unique"]), (1, 1))
        self.assertEqual(load_registry(self.root)["repositories"][-1], {"url": url, "include": ["Example"]})

    def test_handoff_respects_disabled_and_filtered_targets(self):
        old = entry(Changelog="New feed: " + TWO, DownloadLinkInstall=ONE)
        self.config["repositories"][1]["enabled"] = False
        self.run_sync({ONE: [old]})
        self.assertEqual(self.run_sync({ONE: 304})["migrations"], 0)
        self.config["repositories"][1].update(enabled=True, include=["Other"])
        result = self.run_sync({ONE: 304, TWO: [entry(DownloadLinkInstall=ONE), entry("Other")]})
        self.assertEqual(result["migrations"], 0)
        self.assertGreater(result["source_reviews"], 0)

    def test_handoff_requires_unambiguous_source_and_preserves_testing(self):
        old = entry(Changelog="New feed: " + TWO, DownloadLinkInstall=ONE,
                    TestingAssemblyVersion="2.0", DownloadLinkTesting=ONE)
        self.run_sync({ONE: [old], TWO: [entry(DownloadLinkInstall=ONE)]})
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304})["migrations"], 0)
        old["Changelog"] += "\nNew feed: https://other.example/repo.json"
        self.run_sync({ONE: [old], TWO: [{**old, "Changelog": ""}]})
        result = self.run_sync({ONE: 304, TWO: 304})
        self.assertEqual(result["migrations"], 0)
        self.assertGreater(result["source_reviews"], 0)

    def test_handoff_rejects_stale_conflicting_or_downgraded_sources(self):
        old = entry(Changelog="New feed: " + TWO, DownloadLinkInstall=ONE)
        self.run_sync({ONE: [old], TWO: []})
        for changes in ({"Author": "Other"}, {"DownloadLinkInstall": TWO},
                        {"AssemblyVersion": "1.8"}, {"DalamudApiLevel": 14}, {"IsHide": True}):
            with self.subTest(changes=changes):
                new = {**entry(DownloadLinkInstall=ONE), **changes}
                result = self.run_sync({ONE: 304, TWO: [new]}, dry_run=True)
                self.assertEqual(result["migrations"], 0)
                self.assertGreater(result["source_reviews"], 0)
        stale = self.run_sync({ONE: ValueError("offline"), TWO: [entry(DownloadLinkInstall=ONE)]})
        self.assertEqual(stale["migrations"], 0)
        self.assertEqual(self.run_sync({ONE: 304, TWO: ValueError("offline")})["migrations"], 0)

    def test_playersync_repair_only_affects_verified_release(self):
        url = "https://playersync.io/download/plugin/repo.json"
        base = "https://delivery-enam.playersync.io/download/plugin/"
        old = entry("MareSempiterne", AssemblyVersion="1.15.6.4", Author="The PlayerSync Team",
                    DownloadLinkInstall=base + "install.zip", DownloadLinkUpdate=base + "update.zip",
                    TestingAssemblyVersion="1.15.6.12", DownloadLinkTesting=base + "testing.zip")
        self.config = registry(url)
        self.run_sync({url: [old]})
        actual = json.loads(self.manifest.read_bytes())[0]
        self.assertEqual(actual, {**old, "DownloadLinkUpdate": old["DownloadLinkInstall"]})
        with gzip.open(self.root / ".github/publication-state.json.gz") as stream:
            self.assertEqual(json.load(stream)["sources"][url]["entries"]["maresempiterne"], old)
        self.assertFalse(self.run_sync({url: 304})["changed"])
        new = {**old, "AssemblyVersion": "1.15.6.5"}
        self.run_sync({url: [new]})
        self.assertEqual(json.loads(self.manifest.read_bytes())[0], new)

    def test_healthy_updates_publish_before_failed_source_check(self):
        self.run_sync({ONE: [entry()], TWO: [entry("B")]})
        output = self.root / "step-output"
        with patch.dict("os.environ", SOURCE_CHECK_OUTPUT=str(output)):
            self.run_sync({ONE: ValueError("offline"), TWO: [entry("B", AssemblyVersion="2.0")]})
        self.assertEqual(output.read_text(), "source_reviews=1\n")
        current = {item["InternalName"]: item for item in json.loads(self.manifest.read_bytes())}
        self.assertEqual(current["B"]["AssemblyVersion"], "2.0")
        self.assertEqual(current["Example"]["AssemblyVersion"], "1.9")

    def test_source_review_keeps_owner_until_verified_move(self):
        old = entry(Changelog="DON'T INSTALL THIS! ONLY UPDATE FROM IT!")
        new = entry(Author="Other", AssemblyVersion="1.10")
        self.run_sync({ONE: [old], TWO: []})
        result = self.run_sync({ONE: 304, TWO: [new]})
        self.assertEqual(result["source_reviews"], 2)
        self.assertEqual(json.loads(self.manifest.read_bytes())[0]["AssemblyVersion"], "1.9")
        self.config["overrides"]["Example"] = TWO
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304})["source_reviews"], 0)
        self.assertEqual(json.loads(self.manifest.read_bytes())[0]["AssemblyVersion"], "1.10")

    def test_source_review_checks_pinned_testing_and_include_filter(self):
        self.config["overrides"]["Example"] = ONE
        self.config["repositories"][1]["include"] = ["B"]
        other = entry(TestingAssemblyVersion="2.0", DownloadLinkTesting="/test.zip")
        result = self.run_sync({ONE: [entry()], TWO: [entry("B"), other]})
        self.assertEqual(result["source_reviews"], 0)
        self.config["repositories"][1]["include"].append("Example")
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304})["source_reviews"], 1)
        self.config["repositories"][1]["include"] = ["B", "Missing"]
        self.assertEqual(self.run_sync({ONE: 304, TWO: 304})["source_reviews"], 1)

    def test_source_rename_persists_even_when_manifest_is_identical(self):
        same = entry(DownloadLinkInstall="https://one.example/release.zip")
        self.config = registry(ONE)
        self.run_sync({ONE: [same]})
        self.config = registry(TWO)
        result = self.run_sync({TWO: [same]})
        self.assertFalse(result["changed"])
        self.assertEqual(result["source_reviews"], 0)
        with gzip.open(self.root / ".github/publication-state.json.gz") as stream:
            self.assertEqual(json.load(stream)["selected"], {"example": TWO})

    def test_author_reordering_allows_other_plugin_updates(self):
        old = entry("Saucy", Author="Taurenkey, Kage, NightmareXIV")
        new = entry("Saucy", Author="Taurenkey, NightmareXIV, Kage")
        self.run_sync({ONE: [old, entry("Questionable", AssemblyVersion="15.756.3.65")], TWO: []})
        result = self.run_sync({ONE: [new, entry("Questionable", AssemblyVersion="16.1.0.10")],
                                TWO: 304})
        self.assertEqual(result["failed"], 0)
        published = {item["InternalName"]: item for item in json.loads(self.manifest.read_bytes())}
        self.assertEqual(published["Questionable"]["AssemblyVersion"], "16.1.0.10")
        self.assertEqual(published["Saucy"]["Author"], new["Author"])

    def test_author_changes_and_new_publishers_still_require_approval(self):
        url = "https://puni.sh/api/plugins/download/7/Saucy/latest.zip"
        old = entry(Author="A, B", DownloadLinkInstall=url)
        self.run_sync({ONE: [old], TWO: []})
        original = self.manifest.read_bytes()
        for authors in ("A", "B, A, C", "B, C", "B, A, A", "B,,A", ""):
            with self.subTest(authors=authors):
                result = self.run_sync({ONE: [{**old, "Author": authors}], TWO: 304})
                self.assertEqual(result["cached"], 1)
                self.assertEqual(self.manifest.read_bytes(), original)
        for link in (url.replace("/7/", "/8/"), url.replace("puni.sh", "other.example")):
            with self.subTest(link=link):
                changed = entry(Author="B, A", DownloadLinkInstall=link)
                self.assertEqual(self.run_sync({ONE: [changed], TWO: 304})["cached"], 1)
                self.assertEqual(self.manifest.read_bytes(), original)

    def test_ownership_and_host_changes_are_held(self):
        self.run_sync({ONE: [entry()], TWO: [entry("B")]})
        response = [entry(DownloadLinkInstall="https://other.example/release.zip")]
        self.assertEqual(self.run_sync({ONE: response, TWO: 304})["cached"], 1)
        self.assertEqual(self.run_sync({ONE: response, TWO: 304}, approve=True)["updated"], 1)

    def test_prior_source_survives_conflict_and_source_removal(self):
        self.run_sync({ONE: [entry()], TWO: [entry("B")]})
        responses = {ONE: 304, TWO: [entry("B"), entry(Author="Different")]}
        self.assertEqual(self.run_sync(responses)["unique"], 2)
        edit(self.config, "remove", [ONE])
        self.assertEqual(self.run_sync({TWO: 304})["unique"], 1)
        self.assertEqual(self.run_sync({TWO: 304})["unique"], 1)

    def test_atomic_failure_and_invalid_initial_publication(self):
        with self.assertRaises(ValueError):
            self.run_sync({ONE: [entry("../escape")], TWO: ValueError("HTTP 404")})
        self.assertFalse(self.manifest.exists())
        self.manifest.write_bytes(b"original")
        with patch("aggregate.os.replace", side_effect=OSError), self.assertRaises(OSError):
            atomic(self.manifest, b"new")
        self.assertEqual(self.manifest.read_bytes(), b"original")
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_fallback_when_cache_is_missing(self):
        self.run_sync({ONE: [entry("A")], TWO: [entry("B")]})
        (self.root / ".state" / "snapshots.json").unlink()
        self.assertEqual(self.run_sync({ONE: ValueError("timeout"), TWO: 304})["unique"], 2)

    def test_scalability(self):
        urls = [f"https://example.com/index/{n}" for n in range(350)]
        self.config = registry(*urls)
        responses = {url: [entry(f"Plugin_{n}_{i}") for i in range(20)]
                     for n, url in enumerate(urls)}
        first = self.run_sync(responses)
        self.assertEqual((first["fetched"], first["unique"]), (350, 7000))
        self.assertFalse(self.run_sync({url: 304 for url in urls})["changed"])


if __name__ == "__main__":
    unittest.main()
