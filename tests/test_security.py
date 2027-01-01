import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aggregate import approved_package, filter_approved, load_approvals
from integrity import allowed_redirect, digest, record


class PolicyTests(unittest.TestCase):
    def test_policy_format(self):
        rules = load_approvals(ROOT)
        self.assertTrue(rules)
        for name, rule in rules.items():
            self.assertEqual(name, name.lower())
            self.assertTrue(rule["source"].startswith("https://"))
            self.assertIn("author", rule)
            self.assertTrue(rule.get("DownloadLinkInstall") or rule.get("DownloadLinkTesting"))

    def test_hold_unapproved_changes(self):
        rule = dict(source="feed", author="A", DownloadLinkInstall="https://example.org/{version}/a.zip")
        old = dict(Author="A", InternalName="a", AssemblyVersion="1.0",
                   DownloadLinkInstall="https://example.org/1.0/a.zip")
        new = dict(old, AssemblyVersion="2.0", DownloadLinkInstall="https://example.org/2.0/a.zip")
        self.assertTrue(approved_package(rule, "feed", new))
        self.assertFalse(approved_package(rule, "other", new))
        for change in [dict(Author="B"), dict(downloadlinkupdate="https://other.org/a"),
                       dict(DownloadLinkInstall="https://example.org/2.0/b.zip"),
                       dict(DownloadLinkInstall="https://example.org/2.0/a.zip?redirect=1")]:
            chosen = {"a": ("feed", dict(new, **change)), "unknown": ("feed", new)}
            previous = {"a": ("feed", old)}
            review = []
            filter_approved(chosen, previous, {"a": rule}, review)
            self.assertEqual(chosen, previous)
            self.assertEqual(len(review), 2)

    def test_puni_channel_additions_and_versions(self):
        base = "https://puni.sh/api/plugins/download/180/WahTools/versions/"
        source = "https://puni.sh/api/repository/wah"
        stable = dict(source=source, author="wah",
                      DownloadLinkInstall=base + "{version}/install/latest.zip",
                      DownloadLinkUpdate=base + "{version}/update/latest.zip")
        testing = dict(source=source, author="wah",
                       DownloadLinkTesting=base + "{version}/install/testing.zip")
        entry = dict(Author="wah", AssemblyVersion="20.0.0.133", TestingAssemblyVersion="20.0.0.134",
                     DownloadLinkInstall=base + "20.0.0.133/install/latest.zip",
                     DownloadLinkUpdate=base + "20.0.0.133/update/latest.zip",
                     DownloadLinkTesting=base + "20.0.0.134/install/testing.zip")
        for rule in (stable, testing):
            self.assertTrue(approved_package(rule, source, entry))
        for before, after in [("/180/", "/181/"), ("WahTools", "Other"), ("puni.sh", "other.org"),
                              ("134", "133"), ("testing.zip", "testing.zip?x=1"),
                              ("testing.zip", "other.zip"), ("install/", "../")]:
            url = entry["DownloadLinkTesting"].replace(before, after)
            self.assertFalse(approved_package(stable, source, dict(entry, DownloadLinkTesting=url)))
        self.assertFalse(approved_package(stable, "other", entry))
        self.assertFalse(approved_package(stable, source, dict(entry, Author="other")))

    def test_shared_asset_and_explicit_channel_pin(self):
        template = "https://github.com/org/repo/releases/download/v{version}/latest.zip"
        rule = dict(source="feed", author="A", DownloadLinkInstall=template)
        entry = dict(Author="A", AssemblyVersion="1.0", TestingAssemblyVersion="2.0",
                     DownloadLinkInstall=template.format(version="1.0"),
                     DownloadLinkTesting=template.format(version="2.0"))
        self.assertTrue(approved_package(rule, "feed", entry))
        entry["DownloadLinkTesting"] = entry["DownloadLinkTesting"].replace("latest.zip", "testing.zip")
        self.assertTrue(approved_package(rule, "feed", entry))
        self.assertFalse(approved_package(dict(rule, DownloadLinkTesting=template), "feed", entry))

    def test_integrity(self):
        ledger = {}
        today = dt.date.today()
        record(ledger, "plugin/install/1.0", "original", today)
        with self.assertRaisesRegex(ValueError, "same version"):
            record(ledger, "plugin/install/1.0", "changed", today)
        self.assertEqual(ledger["plugin/install/1.0"]["sha256"], "original")
        record(ledger, "plugin/install/2.0", "changed", today)

    def test_redirect_and_truncation(self):
        src = "https://puni.sh/api/plugins/download/80/A/versions/1.0/install/latest.zip"
        self.assertTrue(allowed_redirect(src, "https://s3.puni.sh/plugins/80/versions/1.zip"))
        self.assertFalse(allowed_redirect(src, "https://s3.puni.sh/plugins/81/versions/1.zip"))
        self.assertFalse(allowed_redirect(src, "https://example.org/a"))
        with patch("integrity.PinnedHTTPS") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.length = 10
            response.read1.side_effect = [b"PK\x03\x04abc", b""]
            with self.assertRaisesRegex(ValueError, "incomplete"):
                digest(src, None, {})
