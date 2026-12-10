
import argparse
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
import html
import io
import json
import os
from pathlib import Path
import re
import sys
from collections import Counter
from urllib.parse import urlsplit

from aggregate import Fetcher, atomic, load_manifest, normalize, read_json, sync

ROOT = Path(__file__).resolve().parents[1]
IMPORT_LIMIT = 32 * 1024 * 1024
URL_PATTERN = re.compile(r"""https?://[^\s<>"'|,\x60]+""", re.I)
MANIFEST_NAMES = ("pluginmaster.json", "PluginMaster.json", "plugins.json",
                  "pluginrepo.json", "plugin_repository.json", "repo.json")


@contextmanager
def registry_lock(root):
    path = root / ".state" / "registry.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def load_registry(root):
    registry = read_json(root / "repositories.json", {"repositories": [], "overrides": {}})
    known = set()
    for item in registry["repositories"]:
        item["url"] = source_url(item["url"])
        if item["url"] in known:
            raise ValueError("duplicate configured source")
        if type(item.get("enabled", True)) is not bool or type(item.get("priority", 0)) is not int:
            raise ValueError("invalid repository settings")
        if "include" in item:
            only = item["include"]
            if (not isinstance(only, list) or not only
                    or any(not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name)
                           for name in only)
                    or len({name.lower() for name in only}) != len(only)):
                raise ValueError("invalid repository include list")
        known.add(item["url"])
    for name, url in registry.get("overrides", {}).items():
        if not name or source_url(url) not in known:
            raise ValueError("override references an unconfigured source")
        registry["overrides"][name] = source_url(url)
    return registry


def source_url(raw):
    url = normalize(raw)
    p = urlsplit(url)
    if p.query:
        raise ValueError("repository URLs with query parameters require review")
    if (p.hostname == "raw.githubusercontent.com"
            and p.path.lower().startswith("/irobsie/dalamudrepoaggregator/")):
        raise ValueError("aggregate cannot import itself")
    return url


def extract(data):
    data = html.unescape(data.replace(r"\/", "/"))
    return [value.rstrip(").]}!?:;") for value in URL_PATTERN.findall(data)]


def read_input(path):
    with (Path(path).open("rb") if path != "-" else io.BytesIO(
            sys.stdin.buffer.read(IMPORT_LIMIT + 1))) as stream:
        data = stream.read(IMPORT_LIMIT + 1)
    if len(data) > IMPORT_LIMIT:
        raise ValueError("input exceeded size limit")
    if data.startswith(b"\x28\xb5\x2f\xfd") or path.lower().endswith(".zst"):
        try:
            import zstandard
        except ImportError:
            raise ValueError("compressed imports require: python -m pip install zstandard") from None
        with zstandard.ZstdDecompressor(max_window_size=IMPORT_LIMIT).stream_reader(data) as reader:
            data = reader.read(IMPORT_LIMIT + 1)
        if len(data) > IMPORT_LIMIT:
            raise ValueError("decompressed input exceeded size limit")
    return data.decode("utf-8-sig", errors="replace")


def resolve(raw, client, allow_empty=False):
    url = source_url(raw)
    p = urlsplit(url)
    if p.hostname in {"discord.com", "discordapp.com", "discord.gg", "canary.discord.com",
                      "ptb.discord.com"}:
        raise ValueError("unresolved Discord reference")
    probes = [url]
    segments = p.path.strip("/").split("/")
    if p.hostname == "github.com" and len(segments) == 2:
        owner, repo = segments
        repo = repo.removesuffix(".git")
        probes = [f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/{name}"
                  for name in MANIFEST_NAMES]
    if p.hostname == "github.com" and len(segments) > 2 and segments[2] == "tree":
        owner, repo, _, *ref = segments
        probes = [f"https://raw.githubusercontent.com/{owner}/{repo}/{'/'.join(ref)}/{name}"
                  for name in MANIFEST_NAMES]
    for probe in probes:
        try:
            _, _, body, final = client.get(probe)
            canonical = source_url(final)
            load_manifest(body, final, allow_empty=allow_empty)
            return canonical
        except (ValueError, RecursionError) as exc:
            reason = str(exc)
    raise ValueError(reason)


def import_sources(values, registry, client, add, workers=12):
    counts = Counter(extracted=len(values))
    known = {item["url"] for item in registry["repositories"]}
    seen, pending = set(), []

    def rejected(index, error):
        category = "unresolved" if "Discord" in str(error) else "rejected"
        counts[category] += 1
        # Candidate text can contain private messages, identifiers, or secrets.
        print(f"Candidate {index}: {category} ({error})")

    for index, raw in enumerate(values, 1):
        try:
            url = source_url(raw)
        except ValueError as exc:
            rejected(index, exc)
            continue
        if url in seen:
            counts["duplicates"] += 1
        elif url in known:
            counts["existing"] += 1
        else:
            pending.append((index, url))
        seen.add(url)

    def probe(item):
        try:
            return item[0], resolve(item[1], client), None
        except (ValueError, RecursionError) as exc:
            return item[0], None, exc

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, endpoint, error in pool.map(probe, pending):
            if error:
                rejected(index, error)
                continue
            if endpoint in known:
                counts["existing"] += 1
                continue
            known.add(endpoint)
            counts["eligible"] += 1
            print(f"Eligible public manifest {index}: {endpoint}")
            if add:
                registry["repositories"].append({"url": endpoint})
                counts["imported"] += 1
    print(json.dumps(counts, sort_keys=True))
    if summary := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("### Import\n\n" + "\n".join(
                f"- {key}: {value}" for key, value in sorted(counts.items())) + "\n")
    return counts["eligible"]


def edit(registry, operation, values):
    urls = {source_url(value) for value in values}
    rows = {item["url"]: item for item in registry["repositories"]}
    if missing := urls - rows.keys():
        raise ValueError(f"{len(missing)} requested sources were not configured")
    if not urls:
        raise ValueError("provide one or more configured repository URLs")
    if operation == "remove":
        registry["repositories"] = [item for url, item in rows.items() if url not in urls]
        registry["overrides"] = {key: url for key, url in registry["overrides"].items()
                                 if url not in urls}
    else:
        for url in urls:
            rows[url]["enabled"] = operation == "enable"


def run(args):
    client = Fetcher(args.per_host)
    with registry_lock(args.root):
        registry = load_registry(args.root)
        op = args.operation
        if op == "list":
            for item in registry["repositories"]:
                print(f"{item['url']}  enabled={item.get('enabled', True)}  priority={item.get('priority', 0)}")
            return
        if op in {"validate", "sync"}:
            sync(args.root, registry, client, args.workers, approve=args.approve_changes,
                 dry_run=args.dry_run or op == "validate")
            return
        if op == "import" and args.items:
            values = extract("\n".join(read_input(path) for path in args.items))
        else:
            raw = "\n".join(args.items)
            if args.stdin or (not args.items and not args.collection):
                raw = read_input("-")
            values = extract(raw)
        if op in {"add", "import", "discover"}:
            if args.collection:
                collection = source_url(args.collection)
                if urlsplit(collection).hostname in {"discord.com", "discordapp.com", "discord.gg"}:
                    raise ValueError("unresolved Discord collection")
                _, _, body, _ = client.get(collection)
                values += extract(body.decode("utf-8", errors="replace"))
            if not values:
                raise ValueError("no URLs found in import")
            if not import_sources(values, registry, client, op != "discover" and not args.dry_run,
                                  args.workers):
                return
        else:
            edit(registry, op, values)
        if args.dry_run or op == "discover":
            return
        sync(args.root, registry, client, args.workers, approve=args.approve_changes)
        contents = json.dumps(registry, indent=2, ensure_ascii=True) + "\n"
        atomic(args.root / "repositories.json", contents.encode())


def main():
    parser = argparse.ArgumentParser(description="Manage the Dalamud repository index")
    parser.add_argument("operation", choices=("add", "import", "discover", "list", "validate",
                                             "disable", "enable", "remove", "sync"))
    parser.add_argument("items", nargs="*")
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--collection", help="inspect links in a public collection")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--approve-changes", action="store_true",
                        help="accept reviewed ownership, redirect or removal changes")
    parser.add_argument("--workers", type=int, choices=range(1, 33), default=12, metavar="1-32")
    parser.add_argument("--per-host", type=int, choices=range(1, 9), default=3, metavar="1-8")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_intermixed_args()
    try:
        run(args)
    except (ValueError, OSError, KeyError, TypeError, RecursionError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
