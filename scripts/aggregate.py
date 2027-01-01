
import concurrent.futures
import copy
import datetime as dt
import email.utils
import http.client
import hashlib
import gzip
import ipaddress
import math
import json
import os
from pathlib import Path
import re
import socket
import ssl
import tempfile
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import urljoin, urlsplit, urlunsplit

LIMIT = 8 * 1024 * 1024
MAX_MANIFEST = 40 * 1024 * 1024
IDENTITY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
LINKS = ("DownloadLinkInstall", "DownloadLinkUpdate", "DownloadLinkTesting")
RETRY = {408, 429, 500, 502, 503, 504}


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def bad_constant(_):
    raise ValueError("non-finite JSON value")


def finite_float(value):
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("non-finite JSON value")
    return parsed


def parse(data):
    return json.loads(data, object_pairs_hook=unique_keys, parse_constant=bad_constant,
                      parse_float=finite_float)


def read_json(path, default):
    return parse(path.read_bytes()) if path.exists() else default


def encode(value):
    return (json.dumps(value, ensure_ascii=True, allow_nan=False, sort_keys=True,
                       separators=(",", ":")) + "\n").encode()


def atomic(path, data):
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    return True


def public_ip(address):
    ip = ipaddress.ip_address(address)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_site_local
                                 if ip.version == 6 else ip.is_multicast or ip.is_reserved)


def url_parts(url):
    if len(url) > 4096 or re.search(r"[\s\\\x00-\x1f\x7f]", url):
        raise ValueError("invalid URL characters")
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or not host or parts.username is not None
            or parts.password is not None or parts.port not in (443, None)):
        raise ValueError("requires public HTTPS on port 443 without credentials")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if (not re.fullmatch(r"[A-Za-z0-9.-]+", host) or "." not in host.rstrip(".")
                or re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:\.(?:0x[0-9a-f]+|[0-9]+))*\.?",
                                host, re.I)):
            raise ValueError("invalid public hostname") from None
        if host.rstrip(".").endswith((".localhost", ".local", ".internal", ".test", ".onion")):
            raise ValueError("restricted hostname")
    else:
        if not public_ip(str(literal)):
            raise ValueError("restricted address")
    return parts


def normalize(url):
    p = url_parts(url)
    host = p.hostname.rstrip(".")
    path = p.path or "/"
    segments = path.strip("/").split("/")
    query = p.query
    if host == "github.com" and len(segments) >= 5 and segments[2] in ("blob", "raw"):
        host = "raw.githubusercontent.com"
        rest = segments[3:]
        if rest[:2] == ["refs", "heads"]:
            rest = rest[2:]
        path = "/" + "/".join(segments[:2] + rest)
        if query == "raw=true":
            query = ""
    elif host == "raw.githubusercontent.com" and segments[2:4] == ["refs", "heads"]:
        path = "/" + "/".join(segments[:2] + segments[4:])
    if ":" in host:
        host = f"[{host}]"
    return urlunsplit(("https", host, path, query, ""))


class PinnedHTTPS(http.client.HTTPSConnection):
    def connect(self):
        addresses = socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM)
        if not addresses or any(not public_ip(item[4][0]) for item in addresses):
            raise ValueError("restricted DNS destination")
        last = None
        for family, kind, protocol, _, address in addresses[:4]:
            stream = socket.socket(family, kind, protocol)
            try:
                stream.settimeout(self.timeout)
                stream.connect(address)
                self.sock = self._context.wrap_socket(stream, server_hostname=self.host)
                return
            except OSError as exc:
                stream.close()
                last = exc
        raise last or OSError("no usable address")


def retry_delay(value, attempt, now=None):
    if value:
        try:
            return max(0, int(value))
        except ValueError:
            try:
                target = email.utils.parsedate_to_datetime(value)
                return max(0, (target - (now or dt.datetime.now(dt.UTC))).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return 2 ** attempt


class Fetcher:
    def __init__(self, per_host=3):
        self.per_host = per_host
        self.hosts = {}
        self.cooldowns = {}
        self.lock = threading.Lock()
        self.tls = ssl.create_default_context()

    def get(self, url, previous=None):
        previous = previous or {}
        for attempt in range(3):
            try:
                status, headers, body, final = self.request(url, previous)
            except ssl.SSLCertVerificationError:
                raise ValueError("TLS certificate verification failed") from None
            except (OSError, http.client.HTTPException):
                if attempt == 2:
                    raise ValueError("network failure or timeout") from None
                time.sleep(2 ** attempt)
                continue
            if status not in RETRY:
                if status not in (200, 304):
                    raise ValueError(f"HTTP {status}")
                return status, headers, body, final
            delay = retry_delay(headers.get("retry-after"), attempt)
            if status in (429, 503):
                with self.lock:
                    host = urlsplit(final).hostname
                    self.cooldowns[host] = max(self.cooldowns.get(host, 0),
                                               time.monotonic() + delay)
            if delay > 15 or attempt == 2:
                raise ValueError(f"HTTP {status}, retry deferred")
            time.sleep(delay)
        raise AssertionError("unreachable")

    def request(self, url, previous):
        deadline = time.monotonic() + 30
        for _ in range(6):
            parts = url_parts(url)
            host = parts.hostname
            headers = {"User-Agent": "DalamudRepoAggregator/1", "Accept": "application/json, text/html;q=0.5",
                       "Accept-Encoding": "identity"}
            if url == previous.get("final"):
                for key, field in (("etag", "If-None-Match"), ("last-modified", "If-Modified-Since")):
                    if previous.get(key):
                        headers[field] = previous[key]
            with self.lock:
                if host not in self.hosts:
                    self.hosts[host] = threading.BoundedSemaphore(self.per_host)
                slot = self.hosts[host]
            with slot:
                with self.lock:
                    if self.cooldowns.get(host, 0) > time.monotonic():
                        raise ValueError("provider retry window in effect")
                connection = PinnedHTTPS(host, timeout=8, context=self.tls)
                try:
                    connection.request("GET", urlunsplit(("", "", parts.path or "/", parts.query, "")),
                                       headers=headers)
                    response = connection.getresponse()
                    fields = {key.lower(): value for key, value in response.getheaders()}
                    if response.status in (301, 302, 303, 307, 308):
                        if not fields.get("location"):
                            raise ValueError("redirect missing location")
                        url = urljoin(url, fields["location"])
                        continue
                    body = bytearray()
                    if response.status == 200:
                        while chunk := response.read1(65536):
                            body.extend(chunk)
                            if len(body) > LIMIT or time.monotonic() > deadline:
                                raise ValueError("response exceeded time or size limit")
                    return response.status, fields, bytes(body), url
                finally:
                    connection.close()
        raise ValueError("redirect limit exceeded")


def version(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,10}){1,3}", value):
        raise ValueError("invalid assembly version")
    parts = tuple(map(int, value.split(".")))
    if max(parts) > 2147483647:
        raise ValueError("assembly version overflow")
    return parts + (-1,) * (4 - len(parts))


def manifest_entry(entry, base):
    if not isinstance(entry, dict):
        raise ValueError("plugin entry must be an object")
    entry = dict(entry)
    if len(entry) != len({key.casefold() for key in entry}):
        raise ValueError("ambiguous case-insensitive manifest property")
    for key in ("Author", "Punchline", "Description", "Changelog", "TestingChangelog",
                "FeedbackMessage", "_Dip17Channel", "IconUrl", "RepoUrl"):
        if entry.get(key) is not None and not isinstance(entry[key], str):
            raise ValueError(f"invalid {key}")
    for key in ("Tags", "CategoryTags"):
        if entry.get(key) is not None and (not isinstance(entry[key], list) or
                                          any(not isinstance(item, str) for item in entry[key])):
            raise ValueError(f"invalid {key}")
    for key in ("LoadRequiredState", "LoadPriority", "DownloadCount", "LastUpdate"):
        if key not in entry:
            continue
        value = entry[key]
        if isinstance(value, str) and re.fullmatch(r"-?[0-9]{1,19}", value):
            entry[key] = value = int(value)
        bits = 64 if key in ("DownloadCount", "LastUpdate") else 32
        if type(value) is not int or not -(2 ** (bits - 1)) <= value < 2 ** (bits - 1):
            raise ValueError(f"invalid {key}")
    applicable = entry.get("ApplicableVersion")
    if applicable is not None and (not isinstance(applicable, str) or
            not re.fullmatch(r"any|[0-9]{4}(?:\.[0-9]{2}){4}", applicable, re.I)):
        raise ValueError("invalid ApplicableVersion")
    name = entry.get("InternalName")
    if not isinstance(name, str) or not IDENTITY.fullmatch(name) or name.endswith("."):
        raise ValueError("unsafe InternalName")
    if name.split(".")[0].upper() in {"CON", "NUL", "PRN", "AUX", *(f"COM{i}" for i in range(1, 10)),
                                     *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("reserved InternalName")
    if not isinstance(entry.get("Name"), str) or not entry["Name"].strip():
        raise ValueError("missing display name")
    for key in ("IsHide", "IsTestingExclusive", "SupportsProfiles", "CanUnloadAsync",
                "LoadSync", "AcceptsFeedback"):
        value = entry.get(key)
        if key in ("IsHide", "IsTestingExclusive") and isinstance(value, str):
            if value.casefold() in {"true", "false"}:
                entry[key] = value.casefold() == "true"
        if key in entry and type(entry[key]) is not bool:
            raise ValueError(f"invalid {key}")
    testing_only = entry.get("IsTestingExclusive", False)
    for key in ("AssemblyVersion", "TestingAssemblyVersion", "MinimumDalamudVersion"):
        if entry.get(key) is not None:
            version(entry[key])
    if not entry.get("AssemblyVersion"):
        raise ValueError("missing stable version")
    if testing_only and not entry.get("TestingAssemblyVersion"):
        raise ValueError("missing testing version")
    for key in ("DalamudApiLevel", "TestingDalamudApiLevel"):
        value = entry.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}", value):
            entry[key] = value = int(value)
        if key == "DalamudApiLevel" or value is not None:
            if type(value) is not int or not 0 <= value <= 2147483647:
                raise ValueError(f"invalid {key}")
    for key in (*LINKS, "IconUrl", "RepoUrl"):
        if entry.get(key):
            if not isinstance(entry[key], str):
                raise ValueError(f"invalid {key}")
            absolute = urljoin(base, entry[key])
            if key in LINKS:
                url_parts(absolute)
            entry[key] = absolute
        elif key in LINKS and entry.get(key) not in ("", None):
            raise ValueError(f"invalid {key}")
    if not testing_only and not entry.get("DownloadLinkInstall"):
        raise ValueError("missing stable download")
    if entry.get("TestingAssemblyVersion") and not entry.get("DownloadLinkTesting"):
        raise ValueError("missing testing download")
    if entry.get("ImageUrls") is not None:
        images = entry["ImageUrls"]
        if not isinstance(images, list) or any(not isinstance(item, str) for item in images):
            raise ValueError("invalid image URLs")
        entry["ImageUrls"] = [urljoin(base, item) for item in images]
    return entry


def load_manifest(body, base, allow_empty=False):
    data = parse(body)
    if isinstance(data, dict):
        data = next((data[key] for key in ("plugins", "Plugins", "entries") if key in data), None)
    if not isinstance(data, list) or (not data and not allow_empty):
        raise ValueError("expected a nonempty plugin array")
    entries = {}
    rejected = Counter()
    for raw in data:
        try:
            entry = manifest_entry(raw, base)
            name = entry["InternalName"].lower()
            if name in entries and entry != entries[name]:
                raise ValueError("conflicting identity within upstream")
            entries[name] = entry
        except ValueError as exc:
            rejected[str(exc)] += 1
    if "conflicting identity within upstream" in rejected or (data and not entries):
        raise ValueError("upstream has conflicting or no valid entries: " + str(dict(rejected)))
    return entries, rejected


def publisher(url):
    parts = urlsplit(url)
    path = parts.path.strip("/").split("/")
    if parts.hostname in {"github.com", "raw.githubusercontent.com"} and len(path) >= 2:
        return parts.hostname, tuple(path[:2])
    if parts.hostname == "puni.sh" and path[:3] == ["api", "plugins", "download"]:
        return parts.hostname, tuple(path[3:5])
    return parts.hostname, ()


def origin(entry):
    author = str(entry.get("Author", "")).strip().casefold()
    names = [name.strip() for name in author.split(",")]
    # Preserve duplicates and compare malformed lists as opaque strings.
    authors = tuple(sorted(names)) if all(names) else (author,)
    return (authors,
            tuple(publisher(entry[field]) for field in LINKS if entry.get(field)))


def ownership_changed(before, after):
    a, hosts_a = origin(before)
    b, hosts_b = origin(after)
    return a != b or bool(set(hosts_b) - set(hosts_a))


def retain_count(entry, previous):
    if previous and "DownloadCount" in previous and "DownloadCount" in entry:
        if {**entry, "DownloadCount": previous["DownloadCount"]} == previous:
            return previous
    return entry


def utc_day():
    return dt.datetime.now(dt.UTC).date().isoformat()


def update_source(url, old, client, today, approve, ignored=None):
    try:
        status, headers, body, final = client.get(url, old)
        if status == 304:
            if old is None:
                raise ValueError("unexpected conditional response")
            return {**old, "seen": today}, "unchanged", Counter(), None
        if old and publisher(old["final"]) != publisher(final) and not approve:
            raise ValueError("manifest redirected to a different host")
        entries, invalid = load_manifest(body, final, allow_empty=True)
        if old:
            previous = old["entries"]
            removed = previous.keys() - entries.keys()
            if ignored:
                removed = {name for name in removed if not ignored(name)}
            if (len(removed) > max(1, len(previous) / 2) or (removed and not entries)) and not approve:
                fingerprint = hashlib.sha256(encode(sorted(removed))).hexdigest()
                pending = old.get("pending") or {}
                if pending.get("fingerprint") != fingerprint or pending.get("day") == today:
                    pending = pending if pending.get("fingerprint") == fingerprint else {
                        "fingerprint": fingerprint, "day": today}
                    held = {key: value for key, value in old.items()
                            if key not in ("etag", "last-modified")}
                    return {**held, "pending": pending}, "cached", invalid, "large removal awaiting confirmation"
            if removed and invalid and not approve:
                raise ValueError("invalid entries coincided with removals")
            if not approve and any(ownership_changed(previous[k], entries[k])
                                   for k in previous.keys() & entries.keys() if not ignored or not ignored(k)):
                raise ValueError("plugin author or download host changed")
        if old:
            entries = {name: retain_count(entry, old["entries"].get(name))
                       for name, entry in entries.items()}
        snapshot = {"entries": entries, "final": final, "seen": today}
        for key in ("etag", "last-modified"):
            if headers.get(key):
                snapshot[key] = headers[key]
        return snapshot, "fetched", invalid, None
    except (ValueError, RecursionError) as exc:
        return old, "cached" if old else "failed", Counter(), str(exc)


def fingerprint(entry):
    return hashlib.sha256(encode({key: value for key, value in entry.items()
                                  if key != "DownloadCount"})).hexdigest()


def announced_feeds(entry):
    # Only a directive from the existing publisher can nominate a successor.
    text = entry.get("Changelog") or ""
    targets = set()
    for line in text.splitlines():
        match = re.fullmatch(
            r"(?i)[\s*-]*(?:new (?:official )?(?:repository|repo|feed)(?: url)?\s*:|"
            r"(?:repository |repo |feed )?(?:moved|migrated|moving|switch) to:?)[ \t]+"
            r"(https://[A-Za-z0-9._/-]+)[ \t]*", line)
        if match:
            targets.add(match[1])
        elif re.fullmatch(r"(?i)[\s*-]*(?:moved|migrated|moving|switch) to (?:the )?main "
                          r"puni\.sh repo(?:sitory)?[.!]?\s*", line):
            targets.add("https://love.puni.sh/ment.json")
    return targets


def compatible_move(current, candidate):
    if (not candidate or candidate["InternalName"] != current["InternalName"]
            or not (current.get("Author") or "").strip() or ownership_changed(current, candidate)
            or candidate.get("IsHide") or retirement_notice(candidate)
            or current.get("IsTestingExclusive", False) != candidate.get("IsTestingExclusive", False)):
        return False
    for key in ("AssemblyVersion", "TestingAssemblyVersion"):
        if current.get(key) and (not candidate.get(key) or version(candidate[key]) < version(current[key])):
            return False
    return all((candidate.get(key) or 0) >= (current.get(key) or 0)
               for key in ("DalamudApiLevel", "TestingDalamudApiLevel"))


def migrate_sources(registry, previous, entries, snapshots, fresh, client, today, counts):
    settings = {item["url"]: item for item in registry["repositories"]}
    pins = registry.setdefault("overrides", {})
    keys = {name.lower(): name for name in pins}
    discovered = {}
    moves = []
    for name, (source, prior) in previous.items():
        targets = announced_feeds(prior)
        if len(targets) != 1:
            continue
        try:
            target = normalize(targets.pop())
        except ValueError:
            continue
        if target == source or source not in fresh or source not in entries:
            continue
        current = entries[source].get(name)
        if not current or fingerprint(current) != fingerprint(prior):
            continue  # Publish changes from the original feed before moving.
        key = keys.get(name, prior["InternalName"])
        if pins.get(key, source) != source:
            continue
        if target in settings:
            allowed = settings[target].get("include")
            if target not in fresh or target not in entries:
                continue
            if allowed and name not in {x.lower() for x in allowed}:
                continue
            candidate = entries[target].get(name)
        else:
            # Bound discovery to public manifest paths. Never import sibling plugins.
            if not re.fullmatch(r"https://(?:raw\.githubusercontent\.com/[\w.-]+/[\w.-]+/[\w./-]+\.json"
                                r"|puni\.sh/api/repository/[\w-]+|love\.puni\.sh/ment\.json)", target):
                continue
            if "/irobsie/dalamudrepoaggregator/" in target.lower() or "/../" in target:
                continue
            if target not in discovered:
                if len(discovered) >= 5:
                    continue
                snapshot, status, invalid, error = update_source(target, None, client, today, False)
                discovered[target] = snapshot if status == "fetched" and not invalid and not error else None
            snapshot = discovered[target]
            if not snapshot or publisher(snapshot["final"]) != publisher(target):
                continue
            candidate = snapshot["entries"].get(name)
        if not compatible_move(current, candidate):
            continue
        if target not in settings:
            if target not in snapshots:
                registry["repositories"].append({"url": target, "include": []})
                snapshots[target] = snapshot
                entries[target] = snapshot["entries"]
                counts["fetched"] += 1
            row = next(item for item in registry["repositories"] if item["url"] == target)
            row["include"].append(prior["InternalName"])
        pins[key] = target
        moves.append(f"{name}: {source} -> {target}")
    return moves


def retirement_notice(entry):
    if announced_feeds(entry):
        return True
    text = " ".join(entry.get(key) or "" for key in ("Changelog", "Punchline", "Description"))
    return bool(re.search(
        r"\b(?:don['’]t install this|do not install this|only update from (?:it|this)|"
        r"(?:moved|moving|migrated|relocated|switch) to (?:the )?[^!?\n]{0,50}repo(?:sitory)?|"
        r"(?:repo(?:sitory)?|feed|plugin) (?:has moved|is retired|is deprecated|is no longer updated)|"
        r"new (?:repo(?:sitory)?|feed) (?:url|location))\b", text, re.I))


def source_reviews(candidates, chosen, overrides, migration_reviews=None):
    issues = []
    for name in sorted((candidates.keys() | overrides.keys()) - chosen.keys()):
        issues.append(f"{name}: no verified source selected")
    for name, (selected, current) in chosen.items():
        if migration_reviews is not None and announced_feeds(current):
            migration_reviews[name] = (selected, current)
        elif retirement_notice(current):
            issues.append(f"{name}: selected source announces a move or retirement")
        for url, candidate in candidates[name]:
            if url == selected:
                continue
            for key in ("AssemblyVersion", "TestingAssemblyVersion"):
                if candidate.get(key) and (not current.get(key)
                                           or version(candidate[key]) > version(current[key])):
                    issues.append(f"{name}: newer {key} {candidate[key]} at {url} than {selected}")
    return issues


def select(entries_by_url, registry, previous, *, review=None, migration_reviews=None):
    candidates = defaultdict(list)
    settings = {item["url"]: item for item in registry["repositories"]}
    for url, entries in entries_by_url.items():
        only = settings[url].get("include")
        allowed = None if only is None else {name.lower() for name in only}
        for key, entry in entries.items():
            if allowed is None or key in allowed:
                candidates[key].append((url, entry))
    overrides = {name.lower(): url for name, url in registry.get("overrides", {}).items()}
    chosen, conflicts = {}, []
    duplicate = sum(len(items) - 1 for items in candidates.values())
    for name, items in sorted(candidates.items()):
        items.sort(key=lambda pair: (-settings[pair[0]].get("priority", 0), pair[0]))
        by_url = dict(items)
        hashes = {url: fingerprint(entry) for url, entry in items}
        pin = overrides.get(name)
        trusted = previous.get(name)
        if pin:
            if pin in by_url:
                chosen[name] = (pin, by_url[pin])
            else:
                conflicts.append(f"{name}: override source unavailable")
            continue
        if trusted:
            trusted_url, trusted_hash = trusted
            safe = [(url, entry) for url, entry in items
                    if url == trusted_url or hashes[url] == trusted_hash]
            if safe:
                chosen[name] = next((pair for pair in safe if pair[0] == trusted_url), safe[0])
            else:
                conflicts.append(f"{name}: prior source unavailable; explicit override required")
            if len(set(hashes.values())) > 1:
                conflicts.append(f"{name}: retained prior source where available")
            continue
        if len(set(hashes.values())) == 1:
            chosen[name] = items[0]
            continue
        # A version number, display author, or shared hosting domain cannot establish ownership.
        conflicts.append(f"{name}: multiple nonidentical publishers; explicit override required")
    if review is not None:
        review.extend(source_reviews(candidates, chosen, overrides, migration_reviews))
    return chosen, duplicate, conflicts


def published_entry(url, entry):
    # PlayerSync's stable update.zip returns 404 for this verified release.
    base = "https://delivery-enam.playersync.io/download/plugin/"
    if (url == "https://playersync.io/download/plugin/repo.json"
            and entry["InternalName"] == "MareSempiterne"
            and entry["AssemblyVersion"] == "1.15.6.4"
            and entry.get("Author") == "The PlayerSync Team"
            and entry["DalamudApiLevel"] == 15
            and entry.get("DownloadLinkInstall") == base + "install.zip"
            and entry.get("DownloadLinkUpdate") == base + "update.zip"):
        return {**entry, "DownloadLinkUpdate": entry["DownloadLinkInstall"]}
    return entry


def package_version(entry, field):
    return (entry.get("TestingAssemblyVersion") if field == "DownloadLinkTesting" else None) or entry["AssemblyVersion"]


def channel_templates(rule, field):
    """Derive only missing channels from an approved package location."""
    if rule.get(field):
        return {rule[field]}
    testing = field == "DownloadLinkTesting"
    targets = set()
    for key in LINKS:
        template = rule.get(key)
        if not template:
            continue
        # Puni.sh separates install and update endpoints for the same package.
        puni = re.fullmatch(
            r"(https://puni\.sh/api/plugins/download/[0-9]+/[^/?#]+/versions/\{version\}/)"
            r"(?:install|update)/(?:latest|testing)\.zip", template)
        if puni:
            suffix = {"DownloadLinkInstall": "install/latest.zip",
                      "DownloadLinkUpdate": "update/latest.zip",
                      "DownloadLinkTesting": "install/testing.zip"}
            targets.add(puni[1] + suffix[field])
            continue
        # Other feeds reuse a release asset or put named ZIPs side by side.
        targets.add(template)
        if template.endswith(("/latest.zip", "/install.zip", "/update.zip", "/testing.zip")):
            directory = template.rsplit("/", 1)[0]
            filenames = ("testing",) if testing else ("latest", "update" if field == "DownloadLinkUpdate" else "install")
            targets.update(f"{directory}/{name}.zip" for name in filenames)
    return targets


def approved_package(rule, source, entry):
    if not rule or rule["source"] != source or rule["author"] != entry.get("Author"):
        return False
    if any(key.casefold().startswith("downloadlink") and key not in LINKS for key in entry):
        return False
    for field in LINKS:
        url = entry.get(field)
        if not url:
            continue
        release = package_version(entry, field)
        expected = {template.replace("{version}", release).replace("{short}", release.removesuffix(".0"))
                    for template in channel_templates(rule, field)}
        if url not in expected:
            return False
    return True


def load_approvals(root):
    rules = parse((root / "approved-plugins.json").read_bytes())
    if not isinstance(rules, dict) or not rules:
        raise ValueError("missing plugin approvals")
    for path in sorted((root / "approvals").glob("*.json")):
        document = parse(path.read_bytes())
        if not isinstance(document, dict) or len(document) != 1:
            raise ValueError("expected one approval per file")
        name, rule = next(iter(document.items()))
        if name in rules or name != name.lower() or not IDENTITY.fullmatch(name):
            raise ValueError("duplicate or invalid plugin approval")
        rules[name] = rule
    return rules


def approval_signature(source, entry, rule):
    # Ignore volatile metadata such as counters, timestamps and descriptions.
    fields = {key: value for key, value in entry.items()
              if key in ("Author", "AssemblyVersion", "TestingAssemblyVersion",
                         "DalamudApiLevel", "TestingDalamudApiLevel", "IsTestingExclusive")
              or key.casefold().startswith("downloadlink")}
    return hashlib.sha256(encode([source, fields, sorted(announced_feeds(entry)), rule])).hexdigest()


def filter_approved(chosen, previous, approvals, review, *, pending=None, fresh=(), anchors=(), alerts=None):
    for name, (source, raw) in list(chosen.items()):
        rule = approvals.get(name)
        if approved_package(rule, source, published_entry(source, raw)):
            continue
        if (pending is not None and name not in approvals and name not in previous
                and name not in anchors):
            if source in fresh and not raw.get("IsHide") and not retirement_notice(raw):
                pending[name] = [source, raw]
            del chosen[name]
            continue
        if alerts is not None:
            alerts[name + "/package"] = approval_signature(source, raw, rule)
        review.append(f"{name}: plugin, publisher or package path needs approval")
        old = previous.get(name)
        if old and approved_package(rule, *old):
            chosen[name] = old
        else:
            del chosen[name]


def sync(root, registry, client, workers=12, today=None, approve=False, dry_run=False):
    started = time.monotonic()
    today = today or utc_day()
    cache_path = root / ".state" / "snapshots.json"
    manifest_path = root / "pluginmaster.json"
    fallback = root / ".github" / "publication-state.json.gz"
    state = read_json(cache_path, None)
    if state is None or (state.get("manifest_sha256") and manifest_path.exists() and
                         state["manifest_sha256"] != hashlib.sha256(manifest_path.read_bytes()).hexdigest()):
        state = parse(gzip.decompress(fallback.read_bytes())) if fallback.exists() else {}
    cached = state.get("sources", {})
    prior = read_json(manifest_path, [])
    if prior and not state.get("selected"):
        raise ValueError("published manifest exists without source state; restore state before syncing")
    previous = {item["InternalName"].lower(): (state["selected"].get(item["InternalName"].lower()), item)
                for item in prior}
    enabled = [item["url"] for item in registry["repositories"] if item.get("enabled", True)]
    snapshots, entries = {}, {}
    fresh = set()
    review = []
    counts, diagnostics = Counter(), []

    policy = root / "approved-plugins.json"
    approvals = None
    if policy.exists() or root.resolve() == Path(__file__).resolve().parents[1]:
        approvals = load_approvals(root)
    known = set(read_json(root / ".state/known-approvals.json", [])) if os.getenv("APPROVAL_QUEUE") else set()

    def ignored(name):
        # History can suppress only unpublished candidates, never active security checks.
        return (known and approvals is not None and name not in approvals and name not in previous
                and name not in state.get("anchors", {})
                and "plugin-approval/" + hashlib.sha256(name.encode()).hexdigest() in known)

    def update(url):
        return update_source(url, cached.get(url), client, today, approve, ignored if known else None)

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for url, (snapshot, status, invalid, error) in zip(enabled, pool.map(update, enabled)):
            counts[status] += 1
            if status in ("cached", "failed") or invalid:
                review.append(f"{url}: {error or 'invalid entries skipped'}")
            if status in ("fetched", "unchanged") and not invalid and not error:
                fresh.add(url)
            counts["invalid"] += sum(invalid.values())
            if error or invalid:
                diagnostics.append(f"{url}: {error or 'invalid entries skipped'}; {dict(invalid)}")
            if snapshot:
                snapshots[url] = snapshot
                age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(snapshot["seen"])).days
                if age <= 7:
                    entries[url] = {name: entry for name, entry in snapshot["entries"].items()
                                    if not ignored(name)} if known else snapshot["entries"]
                else:
                    diagnostics.append(f"{url}: expired snapshot excluded")
                    counts["expired"] += 1
    anchors = state.get("anchors", {})
    for name, (url, entry) in previous.items():
        anchors.setdefault(name, [url, fingerprint(entry)])
    original_registry = registry
    registry = copy.deepcopy(registry)
    approval_reviews = []
    alerts = {}
    movable = previous
    if approvals is not None:
        movable = {}
        for name, pair in previous.items():
            targets = announced_feeds(pair[1])
            if not targets or approvals.get(name, {}).get("source") in targets:
                movable[name] = pair
    moves = migrate_sources(registry, movable, entries, snapshots, fresh, client, today, counts)
    enabled = [item["url"] for item in registry["repositories"] if item.get("enabled", True)]
    migration_reviews = {} if approvals is not None else None
    chosen, duplicates, conflicts = select(entries, registry, anchors, review=review,
                                           migration_reviews=migration_reviews)
    queue = os.getenv("APPROVAL_QUEUE") if not dry_run else None
    pending = {} if queue else None
    if approvals is not None:
        for name, pair in migration_reviews.items():
            alerts[name + "/migration"] = approval_signature(*pair, approvals.get(name))
            approval_reviews.append(f"{name}: source migration requires approval")
        filter_approved(chosen, previous, approvals, approval_reviews, pending=pending,
                        fresh=fresh, anchors=anchors, alerts=alerts)
        review.extend(approval_reviews)
    pins = {key.lower(): url for key, url in registry["overrides"].items()}
    for item in registry["repositories"]:
        if item["url"] in enabled:
            for name in item.get("include", []):
                if (not ignored(name.lower()) and pins.get(name.lower(), item["url"]) == item["url"]
                        and name.lower() not in entries.get(item["url"], {})):
                    review.append(f"{name}: missing from configured include source")
    output = [retain_count(published_entry(url, entry), previous.get(name, (None, None))[1])
              for name, (url, entry) in chosen.items()]
    written = (json.dumps(output, ensure_ascii=True, allow_nan=False, sort_keys=True,
                          indent=2) + "\n").encode()
    if len(written) > MAX_MANIFEST:
        raise ValueError("aggregate exceeded size limit")
    load_manifest(written, "https://raw.githubusercontent.com/", allow_empty=True)
    success = counts["fetched"] + counts["unchanged"]
    configured = {item["url"] for item in registry["repositories"]}
    explicitly_disabled = {item["url"] for item in registry["repositories"] if not item.get("enabled", True)}
    intentional = not enabled or (bool(prior) and all(previous[name][0] not in enabled for name in previous))
    failed = len(enabled) > success
    unintended_removals = set(previous) - set(chosen)
    unintended_removals = {key for key in unintended_removals if previous[key][0] in enabled}
    preserve = (bool(enabled) and not success and not intentional) or (
        failed and prior and len(unintended_removals) > len(prior) / 3) or (
        not output and prior and not intentional and (failed or any(entries.values())))
    review.extend(f"{name}: previously published plugin disappeared" for name in sorted(unintended_removals))
    for message in diagnostics + conflicts + review + moves:
        print(message)
    current = {entry["InternalName"].lower(): entry for entry in output}
    report = dict(configured=len(configured), enabled=len(enabled), disabled=len(explicitly_disabled),
                  fetched=counts["fetched"], unchanged=counts["unchanged"], failed=len(enabled)-success,
                  cached=counts["cached"], expired=counts["expired"], invalid=counts["invalid"],
                  discovered=sum(map(len, entries.values())), unique=len(chosen), duplicates=duplicates,
                  source_reviews=len(review), migrations=len(moves), conflicts=len(conflicts),
                  added=len(current.keys()-previous.keys()),
                  updated=sum(current[k] != previous[k][1] for k in current.keys() & previous.keys()),
                  removed=len(previous.keys()-current.keys()), published=False, changed=False)
    if not preserve and not dry_run:
        report["changed"] = atomic(manifest_path, written)
        anchors.update({name: [url, fingerprint(current[name])] for name, (url, _) in chosen.items()})
        state_bytes = encode({"sources": snapshots, "selected": {k: v[0] for k, v in chosen.items()},
                              "anchors": anchors, "manifest_sha256": hashlib.sha256(written).hexdigest()})
        atomic(cache_path, state_bytes)
        if (report["changed"] or not fallback.exists()
                or state.get("selected") != {k: v[0] for k, v in chosen.items()}):
            atomic(fallback, gzip.compress(state_bytes, mtime=0))
        if moves:
            original_registry.update(registry)
            atomic(root / "repositories.json", (json.dumps(registry, indent=2) + "\n").encode())
        report["published"] = True
    repeated = False
    if queue and report["published"]:
        atomic(Path(queue), encode(pending))
        alert_path = root / ".github" / "approval-alerts.json"
        prior_alerts = read_json(alert_path, {})
        changed = sorted(key for key, value in alerts.items() if prior_alerts.get(key) != value)
        repeated = bool(alerts) and not changed
        # A failed feed is not evidence that a hold has cleared.
        if failed or counts["invalid"]:
            alerts = {**prior_alerts, **alerts}
        atomic(alert_path, (json.dumps(alerts, indent=2, sort_keys=True) + "\n").encode())
        report["new_approval_alerts"] = len(changed)
        for key in changed:
            print(f"New or changed approval: {key}")
    report["seconds"] = round(time.monotonic()-started, 2)
    print(json.dumps(report, sort_keys=True))
    if os.getenv("SOURCE_CHECK_OUTPUT"):
        with open(os.environ["SOURCE_CHECK_OUTPUT"], "a", encoding="utf-8") as stream:
            stream.write(f"source_reviews={len(review)}\n")
            if report["published"] and approval_reviews and len(approval_reviews) == len(review) and not failed:
                stream.write("approval_unchanged=true\n" if repeated else "approval_only=true\n")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("### Synchronization\n\n" + "\n".join(
                f"- {key}: {value}" for key, value in report.items()) + "\n")
            for move in moves:
                stream.write(f"- Verified source move: {move}\n")
            for issue in review:
                stream.write(f"- Source review: {issue}\n")
    if preserve:
        if not dry_run and state and snapshots:
            atomic(cache_path, encode({**state, "sources": {**cached, **snapshots}}))
        raise ValueError("publication held to preserve last-known-good manifest")
    return report
