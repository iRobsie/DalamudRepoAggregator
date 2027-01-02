import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from aggregate import encode, load_approvals, sync
from approval_queue import BOT, branch, enqueue, proposal
from test_aggregator import ONE, TWO, Responses, entry, registry


def candidate(version="1.0"):
    return entry("Example", AssemblyVersion=version, Description="@everyone " + chr(96)*3,
                 DownloadLinkInstall=f"https://example.org/releases/v{version}/latest.zip")


def row(state="open", name="example"):
    return {"state": state, "user": {"login": BOT}, "head": {
        "ref": branch(name), "repo": {"full_name": "iRobsie/DalamudRepoAggregator"}}}


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.pending = {"example": [ONE, candidate()]}
        self.rows = []
        self.calls = []
        self.orphan = False

    def request(self, path, data=None):
        self.calls.append((path, data))
        if path.startswith("pulls?"):
            return self.rows[:100] if path.endswith("page=1") else self.rows[100:]
        if path.startswith("git/matching-refs/"):
            if not self.orphan:
                return []
            return [{"ref": "refs/heads/" + branch("example"), "object": {"sha": "abc"}}]
        if path.startswith("compare/"):
            return {"files": self.files}
        if path == "commits/main":
            return {"sha": "def", "commit": {"tree": {"sha": "base"}}}
        if path in ("git/trees", "git/commits", "git/refs"):
            return {"sha": "abc"}
        self.assertEqual(path, "pulls")
        self.rows.append(row())
        return {"number": 1}

    def test_plugin_prefixed_release_tag(self):
        for tag, expected in [("Example-v1.0", "Example-v{version}"), ("Other-v1.0", "Other-v1.0")]:
            url = "https://github.com/org/repo/releases/download/{}/Example.zip"
            raw = dict(candidate(), DownloadLinkInstall=url.format(tag))
            rule = json.loads(proposal("example", ONE, raw)[0])["example"]
            self.assertEqual(rule["DownloadLinkInstall"], url.format(expected))

    def test_no_duplicate_or_rejected_version(self):
        self.assertEqual(enqueue(self.pending, {}, self.request), 1)
        self.assertEqual(enqueue(self.pending, {}, self.request), 0)
        self.rows[0]["state"] = "closed"
        self.assertEqual(enqueue({"example": ["https://different.example/repo", candidate("2.0")]},
                                 {}, self.request), 0)
        self.assertEqual(sum(p == "pulls" for p, _ in self.calls), 1)
        self.assertNotIn("@everyone", next(d["body"] for p, d in self.calls if p == "pulls"))

    def test_paginated_deleted_branch_and_fork(self):
        self.rows = [row(name="other")] * 100 + [row("closed")]
        self.assertEqual(enqueue(self.pending, {}, self.request), 0)
        self.rows[-1]["head"]["repo"]["full_name"] = "someone/fork"
        self.assertEqual(enqueue(self.pending, {}, self.request), 1)

    def test_interrupted_creation_never_overwrites_branch(self):
        self.orphan = True
        self.files = []
        with self.assertRaises(ValueError):
            enqueue(self.pending, {}, self.request)
        data = proposal("example", ONE, candidate())[0].encode()
        sha = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        self.files = [{"filename": "approvals/example.json", "status": "added", "sha": sha}]
        self.assertEqual(enqueue(self.pending, {}, self.request), 1)
        self.assertFalse(any(p == "git/refs" for p, _ in self.calls))

    def test_held_until_merge_and_existing_changes_still_alert(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            queue = root / "queue.json"
            (root / "approved-plugins.json").write_bytes(encode({"other": {}}))
            with patch.dict(os.environ, {"APPROVAL_QUEUE": str(queue)}):
                result = sync(root, registry(ONE), Responses(**{ONE: [candidate()]}))
                self.assertEqual((result["unique"], result["source_reviews"]), (0, 0))
                self.assertEqual(json.loads(queue.read_bytes()), self.pending)
                (root / ".state/known-approvals.json").write_bytes(encode([branch("example")]))
                rejected = dict(candidate("1.1"), Author="Changed")
                result = sync(root, registry(ONE), Responses(**{ONE: [rejected]}))
                self.assertEqual((result["unique"], result["source_reviews"]), (0, 0))
                self.assertEqual(json.loads(queue.read_bytes()), {})
                sync(root, registry(ONE), Responses(**{ONE: [candidate()]}))
                (root / "approvals").mkdir()
                (root / "approvals/example.json").write_text(proposal("example", ONE, candidate())[0])
                self.assertIn("example", load_approvals(root))
                result = sync(root, registry(ONE), Responses(**{ONE: [candidate("1.1")]}))
                self.assertEqual((result["unique"], result["source_reviews"]), (1, 0))
                self.assertEqual(json.loads(queue.read_bytes()), {})
                changed = dict(candidate(), DownloadLinkInstall="https://example.org/unexpected.zip")
                audit = root / "audit.txt"
                with patch.dict(os.environ, {"SOURCE_CHECK_OUTPUT": str(audit)}):
                    result = sync(root, registry(ONE), Responses(**{ONE: [changed]}))
                    self.assertEqual(result["source_reviews"], 1)
                    self.assertEqual(audit.read_text(), "source_reviews=1\napproval_only=true\n")
                    def run_hold(plugin):
                        audit.write_text("")
                        sync(root, registry(ONE), Responses(**{ONE: [plugin]}))
                        return audit.read_text()

                    unchanged = "source_reviews=1\napproval_unchanged=true\n"
                    initial = "source_reviews=1\napproval_only=true\n"
                    self.assertEqual(run_hold(dict(changed, DownloadCount=55, LastUpdate=99)), unchanged)
                    modified = dict(changed, DownloadLinkInstall="https://example.org/another.zip")
                    self.assertEqual(run_hold(modified), initial)
                    self.assertEqual(run_hold(modified), unchanged)
                    self.assertEqual(run_hold(candidate()), "source_reviews=0\n")
                    self.assertEqual(run_hold(changed), initial)
                    self.assertEqual(run_hold(changed), unchanged)
                    audit.write_text("")
                    mixed = Responses(**{ONE: [changed], TWO: ValueError("unavailable")})
                    result = sync(root, registry(ONE, TWO), mixed)
                    self.assertEqual(result["source_reviews"], 2)
                    self.assertNotIn("approval_only", audit.read_text())
                    self.assertNotIn("approval_unchanged", audit.read_text())
                    self.assertEqual(run_hold(changed), unchanged)
                    moving = dict(candidate(), Changelog="New repository: " + TWO)
                    self.assertEqual(run_hold(moving), initial)
                    self.assertEqual(run_hold(moving), unchanged)
                    self.assertEqual(run_hold(dict(moving, Changelog="New repository: " + TWO + "/v2")), initial)
                    self.assertEqual(run_hold(candidate()), "source_reviews=0\n")
                self.assertEqual(json.loads(queue.read_bytes()), {})
