"""Read the existing run store and local daily archive through a small, public schema."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
import re
from urllib.parse import parse_qsl, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
import markdown

from ..common.links import http_link
from ..models import SOURCE_REGISTRY
from .run_store import RUN_ID_RE, STAGES, RunStore

PAGE_SIZE = 25
LANG = r"[A-Za-z]{2,8}(?:[-_][A-Za-z0-9]{1,8})*"
SUMMARY = re.compile(rf"summary-({LANG})\.md")
ARCHIVE = re.compile(rf"horizon-(\d{{4}}-\d{{2}}-\d{{2}})-({LANG})\.md")
COUNT_KEYS = {"raw": "raw_count", "scored": "scored_count", "filtered": "filtered_count", "enriched": "enriched_count"}
OUTCOMES = {"success", "empty", "partial_failure", "failure"}
NAMES = {"GitHub", "Hacker News", "RSS Feeds", "Reddit", "Telegram", "Twitter", "Bluesky", "Mastodon",
         "OpenBB", "GDELT", "Google News"}
PRIVATE_KEYS = re.compile(r"(?:token|api[-_]?key|passw(?:or)?d|secret|auth|signature|credential|session)", re.I)
ANCHOR = re.compile(r"item-[\w-]{1,128}")
TAGS = frozenset("p br hr h1 h2 h3 h4 h5 h6 strong em b i del code pre a ul ol li blockquote details summary table thead tbody tr th td".split())


def text(value, limit=300):
    return value.strip()[:limit] if isinstance(value, str) else ""


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        return stamp.isoformat() if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def count(value):
    return value if type(value) is int and value >= 0 else None


def link(value):
    """No embedded credentials, file links, environment placeholders or unsafe URL schemes."""
    url = http_link(value)
    if not url or len(url) > 8192 or "\\" in url or "$" + "{" in url:
        return None
    parsed = urlsplit(url)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or any(PRIVATE_KEYS.search(key) for key, _ in parse_qsl(parsed.query, keep_blank_values=True))):
        return None
    return url


def digest_nodes(content: str) -> list:
    """Return typed nodes. Neither source HTML nor model-written markup runs in the page."""
    # The native outline has no blank line between each section label and its ordered list.
    content = re.sub(r"(?m)^(\*\*[^*\n]+\*\*)\n(?=\d+\. \[)", r"\1\n\n", content)
    html = markdown.markdown(content, extensions=["sane_lists", "tables", "fenced_code"])
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.find_all(["script", "style", "template", "iframe", "svg", "math", "object", "noscript", "form"]):
        el.decompose()

    def children(tag, depth=0):
        result = []
        if depth > 36:
            return result
        for el in tag.children:
            if isinstance(el, Comment):
                continue
            if isinstance(el, NavigableString):
                result.append(str(el))
                continue
            if not isinstance(el, Tag):
                continue
            inner = children(el, depth + 1)
            if el.name not in TAGS:
                result.extend(inner)
                continue
            node = {"tag": el.name, "children": inner}
            if el.name == "a":
                anchor, href = text(el.get("id")), text(el.get("href"), 8193)
                if ANCHOR.fullmatch(anchor):
                    node["anchor"] = anchor
                if href.startswith("#") and ANCHOR.fullmatch(href[1:]):
                    node["href"] = href
                elif link(href):
                    node["href"] = href
            result.append(node)
        return result

    return children(soup)


def as_map(value):
    return value if isinstance(value, dict) else {}


def objects(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def item_view(row: dict, full=False) -> dict:
    """Keep original, machine-generated and discussion text separate."""
    meta = as_map(row.get("metadata"))
    processing = as_map(row.get("processing"))
    analysis = as_map(processing.get("analysis"))
    artifacts = as_map(processing.get("artifacts"))
    artifact = as_map(artifacts.get("zh") or next(iter(artifacts.values()), None))
    source = row.get("source_type")
    if not isinstance(source, str) or source not in SOURCE_REGISTRY:
        source = "other"
    fallback = source == "google_news" and meta.get("provider") == "google_news_index" and meta.get("watchlist")
    if fallback:
        source = "openbb"
    label = text(meta.get("feed_name") or meta.get("repo") or meta.get("watchlist") or meta.get("source_name"), 90)
    if text(meta.get("subreddit")):
        label = "r/" + text(meta["subreddit"], 50)
    if text(meta.get("channel")):
        label = "@" + text(meta["channel"], 50).lstrip("@")
    if source == "bluesky":
        if query := text(meta.get("query")):
            label = "搜索 · " + query
        elif handle := text(meta.get("handle")):
            label = "@" + handle.lstrip("@")
    if source == "mastodon":
        instance = text(meta.get("instance"))
        if tag := text(meta.get("hashtag")):
            label = "#" + tag.lstrip("#") + (" · " + instance if instance else "")
        elif acct := text(meta.get("acct")).lstrip("@"):
            label = "@" + acct + ("@" + instance if instance and "@" not in acct else "")
    author = text(row.get("author"), 120)
    if author and source == "twitter":
        author = "@" + author.lstrip("@")
        queries = meta.get("search_queries")
        if isinstance(queries, list) and queries:
            label = "搜索 · " + "、".join(text(q, 512) for q in queries)
    score = analysis.get("score")
    content = text(row.get("content"), 200000)
    summary = text(analysis.get("summary"), 5000)
    title = text(row.get("title"), 1800) or "无标题"
    item = {
        "title": title, "source": source, "label": label, "author": author,
        "published": timestamp(row.get("published_at")), "url": link(row.get("url")),
        "score": score if type(score) in (int, float) and 0 <= score <= 10 else None,
        "snippet": " ".join((summary or content).split())[:160],
        "localized": text(artifact.get("title"), 1000),
        "indexOnly": meta.get("via") == "google_news_index", "fallback": bool(fallback),
        "truncated": meta.get("truncated") is True or len(text(row.get("content"), 200001)) > 200000,
    }
    if full:
        tags = analysis.get("tags")
        item.update(
            content=content, summary=summary, reason=text(analysis.get("reason"), 4000),
            tags=[text(t, 80) for t in tags[:24] if text(t)] if isinstance(tags, list) else [],
            discussion=link(meta.get("discussion_url")), original=link(meta.get("original_url")),
            originalAuthor=text(meta.get("original_author"), 40),
            blocks=[{"title": text(b.get("title")), "body": text(b.get("content"), 30000)}
                    for b in objects(artifact.get("blocks"))[:32]],
            references=[{"title": text(s.get("title")), "url": link(s.get("url"))}
                        for s in objects(artifact.get("sources"))[:64] if link(s.get("url"))],
            comments=[{"author": text(c.get("author"), 100), "text": text(c.get("text"), 10000)}
                      for c in objects(row.get("comments"))[:100] if text(c.get("text"))],
        )
    return item


def plain_file(path: Path, limit: int) -> bool:
    try:
        return not path.is_symlink() and path.is_file() and path.stat().st_size <= limit
    except OSError:
        return False


def safe_id(value):
    return isinstance(value, str) and 1 <= len(value) <= 128 and ".." not in value and RUN_ID_RE.fullmatch(value)


class ReadingRoom:
    """The release links its data directory; never follow further links from that directory."""

    def __init__(self, root: Path):
        self.data = (root / "data").resolve()
        self.runs = self.data / "mcp-runs"
        self.archive = self.data / "summaries"

    def folder(self, run_id: str):
        if not safe_id(run_id) or self.runs.is_symlink():
            raise ValueError("Invalid run")
        folder = self.runs / run_id
        if folder.is_symlink() or not folder.is_dir():
            raise FileNotFoundError("Missing run")
        return folder

    def run_info(self, run_id: str):
        folder = self.folder(run_id)
        if not plain_file(folder / "meta.json", 2_000_000):
            raise FileNotFoundError("Missing metadata")
        meta = RunStore(self.runs).load_meta(run_id)
        if not isinstance(meta, dict) or meta.get("run_id", run_id) != run_id:
            raise ValueError("Invalid metadata")
        stages = {name: count(meta.get(COUNT_KEYS[name])) for name, filename in STAGES.items()
                  if plain_file(folder / filename, 128_000_000)}
        outcomes = []
        for record in objects(as_map(meta.get("fetch_report")).get("sources")):
            name, status = record.get("source"), record.get("status")
            if isinstance(name, str) and name in NAMES and isinstance(status, str) and status in OUTCOMES:
                outcomes.append({"name": name, "status": status, "count": count(record.get("item_count"))})
        briefs = []
        for path in folder.glob("summary-*.md"):
            match = SUMMARY.fullmatch(path.name)
            if match and plain_file(path, 4_000_000):
                generated = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
                day = generated[:10]
                if match[1] == meta.get("summary_language"):
                    generated = timestamp(meta.get("summary_generated_at")) or generated
                    day = generated[:10]
                    try:
                        day = date.fromisoformat(text(meta.get("summary_date"))).isoformat()
                    except ValueError:
                        pass  # Legacy batches only record the UTC generation time.
                briefs.append({"run": run_id, "language": match[1], "date": day, "generated": generated})
        return {"id": run_id, "created": timestamp(meta.get("created_at")), "hours": count(meta.get("hours")),
                "stages": stages, "outcomes": outcomes, "digests": briefs,
                "enrichmentPartial": meta.get("enrichment_status") == "partial_failure"}

    def catalog(self):
        runs, digests, skipped = [], [], 0
        if self.runs.is_dir() and not self.runs.is_symlink():
            for folder in self.runs.iterdir():
                if not folder.is_dir() or folder.is_symlink():
                    continue
                try:
                    run = self.run_info(folder.name)
                except (OSError, ValueError, TypeError, RecursionError, OverflowError):
                    skipped += 1
                    continue
                runs.append(run)
                digests.extend(run["digests"])
        if self.archive.is_dir() and not self.archive.is_symlink():
            for file in self.archive.glob("horizon-*.md"):
                match = ARCHIVE.fullmatch(file.name)
                if not match or not plain_file(file, 4_000_000):
                    continue
                try:
                    date.fromisoformat(match[1])
                    generated = datetime.fromtimestamp(file.stat().st_mtime, timezone.utc).isoformat()
                except (ValueError, OSError):
                    continue
                digests.append({"archive": match[1], "date": match[1], "language": match[2], "generated": generated})
        runs.sort(key=lambda run: (run["created"] or "", run["id"]), reverse=True)
        digests.sort(key=lambda entry: (entry["date"], entry["generated"]), reverse=True)
        return {"runs": runs, "digests": digests, "skipped": skipped}

    def stage(self, run: str, stage: str):
        if stage not in STAGES:
            raise ValueError("Unknown stage")
        folder = self.folder(run)
        if not plain_file(folder / STAGES[stage], 128_000_000):
            raise FileNotFoundError("Stage unavailable")
        rows = RunStore(self.runs).load_items(run, stage)
        if not isinstance(rows, list):
            raise ValueError("Unreadable run")
        return rows

    def results(self, run: str, stage="raw", source="", q="", page="1"):
        if (source and source not in {*SOURCE_REGISTRY, "other"}) or len(q) > 200 or not re.fullmatch(r"[1-9]\d{0,5}", page):
            raise ValueError("Invalid filter")
        rows = self.stage(run, stage)
        counts, found = Counter(), []
        term = q.strip().casefold()
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                continue
            item = item_view(row)
            counts[item["source"]] += 1
            if source and item["source"] != source:
                continue
            if term:
                analysis = as_map(as_map(row.get("processing")).get("analysis"))
                values = [item["title"], item["localized"], item["author"], item["label"],
                          text(row.get("content"), 200000), text(analysis.get("summary"), 5000)]
                if not any(term in value.casefold() for value in values):
                    continue
            found.append({"index": index, **item})
        found.sort(key=lambda i: i["published"] or "", reverse=True)
        start = (int(page) - 1) * PAGE_SIZE
        return {"page": int(page), "pageSize": PAGE_SIZE, "total": len(found), "sources": dict(counts),
                "items": found[start:start + PAGE_SIZE]}

    def item(self, run: str, stage: str, index: str):
        if not re.fullmatch(r"\d{1,7}", index):
            raise ValueError("Invalid index")
        rows = self.stage(run, stage)
        position = int(index)
        if position >= len(rows) or not isinstance(rows[position], dict):
            raise FileNotFoundError("Item unavailable")
        return item_view(rows[position], full=True)

    def digest(self, language: str, run="", archive=""):
        if not re.fullmatch(LANG, language) or bool(run) == bool(archive):
            raise ValueError("Choose one local summary")
        if run:
            path = self.folder(run) / f"summary-{language}.md"
        else:
            if self.archive.is_symlink() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", archive):
                raise ValueError("Invalid archive date")
            date.fromisoformat(archive)
            path = self.archive / f"horizon-{archive}-{language}.md"
        if not plain_file(path, 4_000_000):
            raise FileNotFoundError("Digest unavailable")
        return {"nodes": digest_nodes(path.read_text(encoding="utf-8"))}
