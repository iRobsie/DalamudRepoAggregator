"""Stream approved packages without extracting, loading or storing their contents."""
from contextlib import closing
import datetime as dt
import hashlib
import http.client
import json
from pathlib import Path
import ssl
import time
from urllib.parse import urljoin

from aggregate import (LINKS, PinnedHTTPS, approved_package, atomic, package_version,
                       parse, url_parts)

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 256 * 1024 * 1024


def allowed_redirect(original, target):
    src, dst = url_parts(original), url_parts(target)
    if src.hostname == "puni.sh":
        plugin = src.path.split("/")[4]
        return dst.hostname == "s3.puni.sh" and dst.path.startswith(f"/plugins/{plugin}/versions/")
    if src.hostname != "github.com":
        return False
    repo = "/".join(src.path.split("/")[:3]) + "/"
    if dst.hostname == "release-assets.githubusercontent.com":
        return dst.path.startswith("/github-production-release-asset/")
    if dst.hostname in {"github.com", "raw.githubusercontent.com"}:
        return dst.path.casefold().startswith(repo.casefold())
    return False


def digest(url, tls, seen):
    target = url
    deadline = time.monotonic() + 120
    for _ in range(5):
        if target in seen:
            return seen[target]
        parts = url_parts(target)
        with closing(PinnedHTTPS(parts.hostname, timeout=20, context=tls)) as conn:
            path = parts.path + ("?" + parts.query if parts.query else "")
            conn.request("GET", path, headers={"User-Agent": "DalamudRepoAggregator-integrity/1"})
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                target = urljoin(target, response.getheader("Location") or "")
                if not allowed_redirect(url, target):
                    raise ValueError("unapproved redirect")
                continue
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            size = 0
            h = hashlib.sha256()
            while chunk := response.read1(65536):
                if size < 4 and chunk[:4-size] != b"PK\x03\x04"[size:size+len(chunk)]:
                    raise ValueError("missing ZIP header")
                size += len(chunk)
                if size > LIMIT or time.monotonic() > deadline:
                    raise ValueError("package exceeded limits")
                h.update(chunk)
            if size < 4 or (response.length is not None and response.length != 0):
                raise ValueError("incomplete package")
            seen[target] = h.hexdigest()
            return seen[target]
    raise ValueError("too many redirects")


def record(ledger, key, sha, today):
    prior = ledger.get(key)
    if prior and prior["sha256"] != sha:
        raise ValueError("same version changed SHA-256 from " + prior["sha256"] + " to " + sha)
    ledger[key] = {"sha256": sha, "checked": today.isoformat()}


def main():
    policy = parse((ROOT / "approved-plugins.json").read_bytes())
    manifest = parse((ROOT / "pluginmaster.json").read_bytes())
    path = ROOT / ".github/package-hashes.json"
    ledger = parse(path.read_bytes())
    today = dt.datetime.now(dt.UTC).date()
    tls = ssl.create_default_context()
    seen, issues, checked = {}, 0, 0
    for entry in manifest:
        name = entry["InternalName"].lower()
        rule = policy[name]
        if not approved_package(rule, rule["source"], entry):
            raise ValueError(f"{name}: unapproved download")
        for field in LINKS:
            url = entry.get(field)
            if not url:
                continue
            key = "/".join((name, field, package_version(entry, field)))
            prior = ledger.get(key)
            if prior and (today - dt.date.fromisoformat(prior["checked"])).days < 7:
                continue
            try:
                if url not in seen:
                    seen[url] = digest(url, tls, seen)
                record(ledger, key, seen[url], today)
                checked += 1
            except (ValueError, OSError, http.client.HTTPException) as exc:
                issues += 1
                reason = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                print(f"::error::{key}: {reason}")
    atomic(path, (json.dumps(ledger, sort_keys=True, indent=2) + "\n").encode())
    print(f"Checked {checked} package links, {issues} issues")
    return int(bool(issues))


if __name__ == "__main__":
    raise SystemExit(main())
