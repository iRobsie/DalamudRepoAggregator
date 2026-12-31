import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from aggregate import approved_package, filter_approved, parse
from integrity import allowed_redirect, digest, record


class PolicyTests(unittest.TestCase):
    def test_policy_format(self):
        rules = parse((ROOT / "approved-plugins.json").read_bytes())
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
