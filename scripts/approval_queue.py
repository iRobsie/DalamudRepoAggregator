"""Propose one reviewed policy file per new plugin. Never merge or reopen a PR."""
import hashlib
import json
from pathlib import Path
import os
import re
import subprocess
import sys

from aggregate import (IDENTITY, LINKS, approved_package, load_approvals,
                       manifest_entry, package_version, parse, read_json)

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "plugin-approval/"
BOT = "github-actions[bot]"


def api(path, data=None):
    args = ["gh", "api", "repos/{owner}/{repo}/" + path]
    if data is not None:
        args += ["--method", "POST", "--input", "-"]
    result = subprocess.run(args, input=json.dumps(data).encode() if data is not None else None,
                            stdout=subprocess.PIPE, check=True, timeout=45)
    return json.loads(result.stdout)


def history(request):
    known = set()
    page = 1
    while True:
        rows = request(f"pulls?state=all&per_page=100&page={page}")
        for row in rows:
            ref = row["head"]["ref"]
            repo = row["head"].get("repo") or {}
            if (row["user"]["login"] == BOT and ref.startswith(PREFIX)
                    and repo.get("full_name") == os.environ.get("GITHUB_REPOSITORY", "iRobsie/DalamudRepoAggregator")):
                known.add(ref)
        if len(rows) < 100:
            return known
        page += 1


def branch(name):
    return PREFIX + hashlib.sha256(name.lower().encode()).hexdigest()


def proposal(name, source, raw):
    entry = manifest_entry(raw, source)
    if not IDENTITY.fullmatch(name) or name != entry["InternalName"].lower():
        raise ValueError("invalid approval identity")
    rule = {"source": source, "author": entry.get("Author")}
    for field in LINKS:
        url = entry.get(field)
        if not url:
            continue
        if "{" in url or "}" in url:
            raise ValueError("unexpected URL template")
        version = re.escape(package_version(entry, field))
        prefix = r"(?<=/)((?:" + re.escape(entry["InternalName"]) + r"-[vV]|[vV]?))"
        rule[field] = re.sub(prefix + version + r"(?=/|\.zip$)", r"\g<1>{version}", url)
    if not approved_package(rule, source, entry):
        raise ValueError("unsupported download fields")
    content = json.dumps({name: rule}, indent=2) + "\n"
    details = {k: entry.get(k) for k in ("Name", "InternalName", "Author", "AssemblyVersion",
               "TestingAssemblyVersion", "DalamudApiLevel", "TestingDalamudApiLevel", *LINKS)}
    details["Description"] = (entry.get("Description") or entry.get("Punchline") or "")[:1000]
    details["Source"] = source
    # Keep upstream text inert in GitHub Markdown, including mentions and code fences.
    metadata = json.dumps(details, indent=2).replace(chr(96), r"\u0060").replace("@", r"\u0040")
    body = ("Review the publisher, source and download paths in Files changed. "
            "Merge to approve. Close without merging to reject this internal name across versions.\n\n"
            "Passed manifest validation, source selection, HTTPS URL checks and policy matching. "
            "Metadata is untrusted. Package contents and publisher identity have not been verified.\n\n"
            "Snapshot at discovery (future versions matching the rule are included)\n\n"
            + chr(96)*3 + "json\n" + metadata + "\n" + chr(96)*3)
    if len(body.encode()) > 60000:
        raise ValueError("approval metadata too large")
    return content, body


def enqueue(pending, approved, request=api):
    if not pending:
        return 0
    known = history(request)
    created = 0
    for name, (source, raw) in sorted(pending.items()):
        ref = branch(name)
        if name in approved or ref in known:
            continue
        content, body = proposal(name, source, raw)
        path = "approvals/" + name + ".json"
        refs = request("git/matching-refs/heads/" + ref)
        existing = next((r for r in refs if r["ref"] == "refs/heads/" + ref), None)
        if existing:
            # A previous attempt may have stopped between branch and PR creation.
            if ref in history(request):
                continue
            diff = request("compare/main..." + existing["object"]["sha"])
            files = diff["files"]
            expected = hashlib.sha1(f"blob {len(content.encode())}\0".encode() + content.encode()).hexdigest()
            if (len(files) != 1 or files[0]["filename"] != path or files[0]["status"] != "added"
                    or files[0]["sha"] != expected):
                raise ValueError("unexpected existing approval branch for " + name)
        else:
            base = request("commits/main")
            tree = request("git/trees", {"base_tree": base["commit"]["tree"]["sha"], "tree": [
                {"path": path, "mode": "100644", "type": "blob", "content": content}]})
            commit = request("git/commits", {"message": "feat: approve plugin " + name,
                             "tree": tree["sha"], "parents": [base["sha"]]})
            request("git/refs", {"ref": "refs/heads/" + ref, "sha": commit["sha"]})
        pr = request("pulls", {"title": "Approve plugin " + name, "head": ref,
                               "base": "main", "body": body})
        print(f"Opened approval #{pr['number']} for {name}")
        known.add(ref)
        created += 1
        if created == 5:
            break
    return created


if __name__ == "__main__":
    if sys.argv[1:] == ["--history"]:
        path = ROOT / ".state/known-approvals.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(sorted(history(api))))
        raise SystemExit(0)
    candidates = read_json(ROOT / ".state/pending-plugins.json", {})
    print("New approval requests:", enqueue(candidates, load_approvals(ROOT)))
