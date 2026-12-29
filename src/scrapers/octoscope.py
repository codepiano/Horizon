"""Merge OctoScope's account timelines and keyword searches by X post ID."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import signal

from ..models import ContentItem, SourceType, TwitterConfig
from .base import BaseScraper, FetchResult
from .octoscope_search import fetch_searches

ERROR_CODES = frozenset({
    "X_SEARCH_TIMEOUT", "X_PREVIEW_TIMEOUT",
    "INVALID_QUERY", "X_SEARCH_FAILED", "VAULT_GRANT_REQUIRED", "VAULT_SCOPE_CHANGED", "VAULT_UNAVAILABLE",
    "X_LOGIN_REQUIRED", "X_VERIFICATION_REQUIRED", "X_RATE_LIMITED", "X_PROFILE_UNAVAILABLE",
    "X_PARSE_FAILED", "X_UNAVAILABLE", "READER_UNAVAILABLE", "READER_TIMEOUT",
})


def reader_path() -> Path:
    return Path.home() / ".local/share/octoscope/horizon-x/current/reader.mjs"


def safe_code(code: object) -> str:
    return code if isinstance(code, str) and code in ERROR_CODES else "READER_UNAVAILABLE"


async def query_reader(payload: dict) -> dict:
    """Use only a local installation. A source or MCP argument can never select an executable."""
    script = reader_path()
    if not script.is_file():
        raise RuntimeError("READER_UNAVAILABLE")
    env = {name: os.environ[name] for name in ("HOME", "PATH", "TMPDIR", "LANG", "LC_ALL") if name in os.environ}
    try:
        proc = await asyncio.create_subprocess_exec(
            "node", str(script), cwd=script.parent, env=env, start_new_session=True,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        raise RuntimeError("READER_UNAVAILABLE") from None
    try:
        timeout = 10 if payload.get("action") == "status" else 155
        raw, _ = await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                await asyncio.wait_for(proc.wait(), 4)
            except ProcessLookupError:
                pass
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        raise RuntimeError("READER_TIMEOUT") from None
    try:
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get("version") != 1:
            raise ValueError()
    except (ValueError, UnicodeError):
        raise RuntimeError("READER_UNAVAILABLE") from None
    if proc.returncode != 0 or result.get("ok") is not True:
        raise RuntimeError(safe_code(result.get("code")))
    return result


async def reader_status() -> dict:
    try:
        result = await query_reader({"action": "status"})
        return {"authorized": result.get("authorized") is True, "permanent": result.get("permanent") is True}
    except (RuntimeError, OSError) as exc:
        return {"authorized": False, "code": safe_code(str(exc))}


class OctoScopeScraper(BaseScraper):
    def __init__(self, config: TwitterConfig, http_client, *, preview_deadline: float | None = None):
        super().__init__(config.model_dump(), http_client)
        self.settings = config
        self.preview_deadline = preview_deadline

    async def fetch(self, since: datetime) -> FetchResult:
        if not self.settings.enabled:
            return FetchResult()
        since = since if since.tzinfo else since.replace(tzinfo=timezone.utc)
        limit = min(max(self.settings.fetch_limit, 1), 30)
        profiles, searches = await asyncio.gather(
            self._profiles(since, limit),
            fetch_searches(self.settings, since, limit, preview_deadline=self.preview_deadline),
        )
        # Prefer the account reader's full text and verified repost attribution.
        by_id = {item.id: item for item in profiles.items}
        for hit in searches.items:
            if hit.id not in by_id:
                by_id[hit.id] = hit
                profiles.items.append(hit)
                continue
            queries = by_id[hit.id].metadata.setdefault("search_queries", [])
            query = hit.metadata["search_queries"][0]
            # Each distinct query contributes a contiguous group of hits.
            if not queries or queries[-1] != query:
                queries.append(query)
        profiles.failures.update(searches.failures)
        profiles.successful += searches.successful
        return profiles

    async def _profiles(self, since: datetime, limit: int) -> FetchResult:
        result = FetchResult()
        users = list(dict.fromkeys(name.strip().lstrip("@").lower() for name in self.settings.users))
        if not users:
            return result
        if len(users) > 20 or any(not re.fullmatch(r"[a-z0-9_]{1,15}", name) for name in users):
            result.fail("profiles", ValueError("INVALID_QUERY"))
            return result
        try:
            async with asyncio.timeout_at(self.preview_deadline):
                reply = await query_reader({"action": "posts", "users": users, "limit": limit,
                                            "since": int(since.timestamp() * 1000)})
        except TimeoutError:
            result.fail("octoscope", TimeoutError("READER_TIMEOUT"))
            return result
        except (RuntimeError, OSError) as exc:
            result.fail("octoscope", RuntimeError(safe_code(str(exc))))
            return result

        failed = set()
        for failure in reply.get("failures", []):
            if isinstance(failure, dict) and failure.get("user") in users:
                name = failure["user"]
                result.fail(name, RuntimeError(safe_code(failure.get("code"))))
                failed.add(name)
        if any(code in error for error in result.failures.values()
               for code in ("X_LOGIN_REQUIRED", "X_VERIFICATION_REQUIRED", "X_RATE_LIMITED", "VAULT_SCOPE_CHANGED")):
            # The reader stopped at this point, so don't count unvisited profiles as successes.
            users = users[:max(users.index(name) for name in failed) + 1]
        result.successful = len(users) - len(failed)

        seen: set[str] = set()
        remaining = dict.fromkeys(users, limit)
        for post in reply.get("posts", []):
            if not isinstance(post, dict) or post.get("user") not in users:
                continue
            user, post_id, text = post["user"], post.get("id"), post.get("text")
            if not isinstance(post_id, str) or not re.fullmatch(r"[0-9]{1,24}", post_id):
                continue
            if post_id in seen or not remaining[user] or not isinstance(text, str) or not text.strip():
                continue
            try:
                published = datetime.fromisoformat(post["publishedAt"])
                if not published.tzinfo or published < since:
                    continue
            except (KeyError, ValueError, TypeError):
                continue
            seen.add(post_id)
            remaining[user] -= 1
            text = text.strip()[:24000]
            original_user, original_id = post.get("originalUser"), post.get("originalId")
            original = {}
            if (isinstance(original_user, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,15}", original_user)
                    and isinstance(original_id, str) and re.fullmatch(r"[0-9]{1,24}", original_id)):
                original = {"original_author": original_user,
                            "original_url": f"https://x.com/{original_user}/status/{original_id}"}
            result.items.append(ContentItem(
                id=self._generate_id("twitter", "tweet", post_id), source_type=SourceType.TWITTER,
                title=f"@{user}: {' '.join(text.split())[:90]}", url=f"https://x.com/{user}/status/{post_id}",
                content=text, author=user, published_at=published, profile=self.settings.profile,
                metadata={"tweet_id": post_id, "backend": "octoscope", "category": self.settings.category,
                          "truncated": post.get("truncated") is True, **original},
            ))
        return result
