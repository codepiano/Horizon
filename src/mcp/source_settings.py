"""The editable subset of a managed Horizon configuration.

The browser never receives the full config. Only typed, allowlisted fields can
round-trip. Unmanaged settings survive an edit and model defaults are not dumped
back over the user's file.
"""

from __future__ import annotations

from copy import deepcopy
import re

from ..models import BlueskyConfig, CollectionConfig, Config, normalize_mastodon_instance
from ..scrapers.octoscope_search import validate_queries
from ..scrapers.public_feed import public_feed_url


class InvalidSettings(ValueError):
    """A fixed, user-facing validation message. Do not include submitted values."""


PROFILES = {
    "": "使用默认方案", "tech-news": "科技新闻", "tech-blog": "技术博客",
    "finance-news": "财经新闻", "ai-creator": "AI 创作者", "flightsim-news": "模拟飞行",
    "science-news": "科学新闻",
}
EDITIONS = {
    "CN:zh-Hans": ("zh-CN", "中国大陆 · 简体中文"),
    "TW:zh-Hant": ("zh-TW", "中国台湾 · 繁体中文"),
    "HK:zh-Hant": ("zh-HK", "中国香港 · 繁体中文"),
    "US:en": ("en", "美国 · 英语"),
    "GB:en": ("en-GB", "英国 · 英语"),
    "JP:ja": ("ja", "日本 · 日语"),
    "FR:fr": ("fr", "法国 · 法语"),
    "DE:de": ("de", "德国 · 德语"),
}
LISTS = {"github", "rss"}
NESTED = {"telegram": "channels", "openbb": "watchlists", "reddit": "subreddits", "twitter": "users"}
SOCIAL = {"bluesky": {"users": "handle", "keywords": "query"},
          "mastodon": {"accounts": "acct", "hashtags": "tag"}}
RESERVED_X = {"compose", "explore", "home", "i", "jobs", "messages", "notifications", "search",
              "settings", "login", "logout", "account"}


def number(label, default, low=1, high=100):
    return dict(label=label, type="number", default=default, min=low, max=high)


def text(label, placeholder, limit=80, *, optional=False):
    return dict(label=label, type="text", default="", placeholder=placeholder, max=limit, optional=optional)


def select(label, options, default=""):
    return dict(label=label, type="select", default=default, options=options)


def toggle(label, default=True):
    return dict(label=label, type="checkbox", default=default)


POOL_FIELDS = {
    "concurrency": number("共享并发数", CollectionConfig().concurrency, 1, 32),
    "start_interval_ms": number("启动间隔（毫秒）", CollectionConfig().start_interval_ms, 0, 3_600_000),
}
PROFILE = select("处理方案", PROFILES)
ON = toggle("启用此来源")
ENTRY = {"profile": PROFILE, "enabled": toggle("启用此订阅")}
QUERY = text("检索内容", "关键词或检索表达式", 300)
# These descriptions also drive labels, form defaults and native constraints.
FIELDS = {
    "hackernews": {"fetch_top_stories": number("读取榜单前几条", 8),
                   "min_score": number("最低得分", 80, 0, 50000), "profile": PROFILE, "enabled": ON},
    "rss": {},
    "github": {},
    "reddit": {"enabled": ON},
    "telegram": {"enabled": ON},
    "bluesky": {"enabled": ON, "profile": PROFILE},
    "mastodon": {"default_instance": text("默认实例域名", "mastodon.social", 253), "enabled": ON},
    "twitter": {"fetch_limit": number("每个账号或关键词最多读取", 5, 1, 30), "profile": PROFILE,
                "keywords": dict(type="lines", label="关键词搜索（每行一条）",
                                 default=[], placeholder='人工智能 lang:zh\n"open source" from:OpenAI'),
                "enabled": ON},
    "google_news": {"query": QUERY,
                    "ceid": select("新闻版本", {key: label for key, (_, label) in EDITIONS.items()}, "CN:zh-Hans"),
                    "max_results": number("最多读取", 5), "profile": PROFILE, "enabled": ON},
    "gdelt": {"query": QUERY, "max_records": number("最多读取", 5, 1, 250),
              "language": select("报道语言", {"": "全部语言", "english": "英语", "chinese": "中文",
                                              "japanese": "日语", "french": "法语", "german": "德语",
                                              "spanish": "西班牙语"}),
              "profile": PROFILE, "enabled": ON},
    "openbb": {"fetch_filings": toggle("同时获取 SEC 公告", False),
               "news_fallback": toggle("Yahoo 新闻为空或限流时，用 Google 新闻检索股票代码", False),
               "enabled": ON},
}
ROWS = {
    "rss": {"name": text("订阅名称", "技术博客"),
            "url": {**text("公开 RSS 或 Atom 地址", "https://example.org/feed.xml", 1500), "type": "url"},
            **ENTRY},
    "github": {"type": select("订阅类型", {"repo_releases": "仓库发布", "user_events": "用户公开动态",
                                           "trending": "GitHub Trending 趋势榜"}, "repo_releases"),
               "target": text("仓库", "owner/repo", 150),
               "since": select("榜单周期", {"daily": "今日", "weekly": "本周", "monthly": "本月"}, "daily"),
               **ENTRY},
    "reddit": {"subreddit": text("社区", "LocalLLaMA", 24), "fetch_limit": number("最多读取", 5), **ENTRY},
    "telegram": {"channel": text("公开频道", "@channel", 33), "fetch_limit": number("最多读取", 6, 1, 20), **ENTRY},
    "twitter": {"user": text("X 账号", "@username", 16)},
    "bluesky": {"type": select("订阅类型", {"users": "公开账号", "keywords": "关键词搜索"}, "users"),
                "target": text("Bluesky 账号", "@bsky.app", 300),
                "fetch_limit": number("最多读取", 30), "min_likes": number("最低点赞数", 0, 0, 1000000),
                **ENTRY},
    "mastodon": {"type": select("订阅类型", {"accounts": "公开账号", "hashtags": "话题标签"}, "accounts"),
                 "target": text("Mastodon 账号", "@name@mastodon.social", 320),
                 "instance": text("实例域名（可选）", "留空使用账号域名或默认实例", 253, optional=True),
                 "fetch_limit": number("最多读取", 40, 1, 40),
                 "min_favourites": number("最低收藏数", 0, 0, 1000000), **ENTRY},
    "openbb": {"name": text("观察列表名称", "科技公司"),
               "symbols": text("股票代码，用逗号分隔", "NVDA, MSFT", 160),
               "fetch_limit": number("最多读取", 4, 1, 30), **ENTRY},
}


def check_field(spec, value, *, optional=False):
    label = spec["label"]
    match spec["type"]:
        case "lines":
            if not isinstance(value, list):
                raise InvalidSettings("请按行填写关键词。")
            try:
                return validate_queries(value)
            except ValueError:
                raise InvalidSettings("每行填写一条不同的搜索式，每条 1–512 个字符，不能以减号开头或含环境变量。") from None
        case "checkbox":
            if type(value) is not bool:
                raise InvalidSettings("开关值无效。")
        case "number":
            if type(value) is not int or not spec["min"] <= value <= spec["max"]:
                raise InvalidSettings(f"{label}须为 {spec['min']} 到 {spec['max']} 之间的整数。")
        case "select":
            if not isinstance(value, str) or value not in spec["options"]:
                raise InvalidSettings(f"请选择有效的{label}。")
        case "text" | "url":
            if not isinstance(value, str) or len(value) > spec["max"] or re.search(r"[\x00-\x1f\x7f]|\$\{", value):
                raise InvalidSettings(f"请检查{label}，不要包含环境变量或换行。")
            value = value.strip()
            if not value and not (optional or spec["optional"]):
                raise InvalidSettings(f"请填写{label}。")
            if spec["type"] == "url":
                try:
                    public_feed_url(value)
                except (ValueError, UnicodeError):
                    raise InvalidSettings("请使用公开的 HTTP 或 HTTPS 订阅地址，不含内网地址、凭据或私密参数。") from None
    return value


def checked(specs: dict, values: dict) -> dict:
    if not isinstance(values, dict) or values.keys() != specs.keys():
        raise InvalidSettings("配置字段不完整，请重新载入。")
    return {key: check_field(spec, values[key], optional=key == "target" and values.get("type") == "trending")
            for key, spec in specs.items()}


def project(specs: dict, source: dict) -> dict:
    return checked(specs, {key: source.get(key) if source.get(key) is not None else spec["default"]
                           for key, spec in specs.items()})


def originals(kind, raw):
    if kind in LISTS:
        return raw
    if kind in SOCIAL:
        return [(group, row) for group in SOCIAL[kind] for row in raw.get(group, [])]
    return raw.get(NESTED[kind], []) if kind in NESTED else []


def row_view(kind: str, index: int, row) -> dict:
    if kind in SOCIAL:
        group, row = row
        row = {**row, "type": group, "target": row[SOCIAL[kind][group]]}
        if kind == "mastodon":
            if row.get("instance"):
                public_instance(row["instance"])
            if group == "accounts" and "@" in row["acct"]:
                public_instance(row["acct"].rsplit("@", 1)[1])
    elif kind == "twitter":
        row = {"user": row}
    elif kind == "github":
        match row["type"]:
            case "repo_releases":
                target = f"{row['owner']}/{row['repo']}"
            case "user_events":
                target = row["username"]
            case _:
                target = row.get("language") or ""
        row = {**row, "target": target}
    elif kind == "openbb":
        if row.get("provider", "yfinance") != "yfinance":
            raise InvalidSettings("此提供商使用高级配置。")
        row = {**row, "symbols": ", ".join(row["symbols"])}
    elif kind == "rss" and row.get("content_extractor"):
        raise InvalidSettings("此订阅使用独立的正文提取器。")
    return {"id": index, **project(ROWS[kind], row)}


def settings_view(kind: str, config: Config, present: bool) -> dict:
    model = getattr(config.sources, kind)
    if model is None:
        return {**{key: spec["default"] for key, spec in FIELDS[kind].items()},
                **({"entries": []} if kind in ROWS else {}), "enabled": False}
    raw = [m.model_dump(mode="json") for m in model] if kind in LISTS else model.model_dump(mode="json")
    if ((kind == "twitter" and raw["mode"] != "octoscope")
            or (kind == "bluesky" and raw["api_base"].rstrip("/") != BlueskyConfig().api_base)
            or (kind == "reddit" and (raw["users"] or (raw["subreddits"] and raw["mode"] != "public_index")))
            or (kind == "openbb" and raw["filings_provider"] != "sec")):
        raise InvalidSettings("此来源使用高级配置。")
    if kind == "mastodon":
        public_instance(raw["default_instance"])
    if kind == "google_news" and not raw["ceid"]:
        raw["ceid"] = f"{raw['country']}:{raw['language']}"
    values = project(FIELDS[kind], raw)
    if kind in ROWS:
        rows = originals(kind, raw)
        if len(rows) > limit_for(kind):
            raise InvalidSettings("订阅过多，请通过文件管理。")
        values["entries"] = [row_view(kind, index, row) for index, row in enumerate(rows)]
    if not present and kind not in LISTS and kind != "hackernews":
        values["enabled"] = False
    return values


def limit_for(kind):
    return {"twitter": 20, "openbb": 8}.get(kind, 50)


def source_list(payload: dict) -> list[dict]:
    config = Config.model_validate(payload)
    counts = config.sources.enabled_target_counts()
    groups = []
    for kind, specs in FIELDS.items():
        group = {"kind": kind, "active": counts.get(kind, 0)}
        try:
            group.update(fields=specs, rowFields=ROWS.get(kind), maxEntries=limit_for(kind),
                         settings=settings_view(kind, config, kind in payload.get("sources", {})))
        except (ValueError, TypeError, KeyError):
            # Protect e.g. a CLI-only feed containing credentials. Never fall
            # back to echoing an unsafe URL or a validation exception.
            group["locked"] = True
        groups.append(group)
    return groups


def username(value: str, pattern: str, label: str) -> str:
    name = value.removeprefix("@")
    if not re.fullmatch(pattern, name):
        raise InvalidSettings(f"请检查{label}格式。")
    return name


def apply_fields(raw: dict, fields: dict) -> dict:
    new = {**raw, **fields}
    for key in ("profile", "language"):
        if key in fields and fields[key] == "":
            new.pop(key, None)
    return new


def public_instance(value: str) -> str:
    try:
        host = normalize_mastodon_instance(value).removesuffix(":443")
        public_feed_url("https://" + host)
        return host
    except ValueError:
        raise InvalidSettings("请填写公开的 Mastodon 实例域名，如 mastodon.social。") from None


def social_row(kind, original, fields, default_instance):
    """Keep per-target advanced filters only when the target type is unchanged."""
    group, target = fields.pop("type"), fields.pop("target")
    raw = original[1].copy() if original and original[0] == group else {}
    instance = ""
    if kind == "bluesky" and group == "users":
        target = target.removeprefix("@").lower()
        try:
            if not re.fullmatch(r"[a-z0-9.-]+", target):
                raise ValueError
            public_feed_url("https://" + target)
        except ValueError:
            raise InvalidSettings("请填写 Bluesky 账号，如 @bsky.app。") from None
    elif kind == "mastodon":
        raw.pop("instance", None)
        selected = fields.pop("instance")
        instance = public_instance(selected) if selected else ""
        if group == "accounts":
            name, sep, host = target.removeprefix("@").partition("@")
            if not re.fullmatch(r"[a-zA-Z0-9_]+", name):
                raise InvalidSettings("请填写 Mastodon 账号，如 @name@mastodon.social。")
            target = name
            if sep:
                host = public_instance(host)
                instance = instance or host
                if host != instance:
                    target += "@" + host
        else:
            target = target.removeprefix("#")
            if not re.fullmatch(r"\w+", target):
                raise InvalidSettings("请填写单个话题标签，如 #opensource。")
        if instance:
            fields["instance"] = instance
        else:
            instance = default_instance
    fields[SOCIAL[kind][group]] = target
    return (group, apply_fields(raw, fields)), f"{group}/{instance}/{target}"


def merge_row(kind, raw, values, default_instance):
    fields = checked(ROWS[kind], values)
    if kind in SOCIAL:
        return social_row(kind, raw, fields, default_instance)
    if kind == "twitter":
        name = username(fields["user"], r"[a-zA-Z0-9_]{1,15}", "X 账号")
        if name.lower() in RESERVED_X:
            raise InvalidSettings("请填写 X 账号，不要填写网站路径。")
        return name, name
    if kind == "github":
        target = fields.pop("target")
        period = fields.pop("since")
        raw = {key: value for key, value in raw.items()
               if key not in ("owner", "repo", "username", "language", "since")}
        if fields["type"] != "trending":
            raw.pop("spoken_language", None)
        if fields["type"] == "repo_releases":
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}", target) or target.split("/")[1] in (".", ".."):
                raise InvalidSettings("请按 owner/repo 格式填写仓库。")
            fields["owner"], fields["repo"] = target.split("/")
        elif fields["type"] == "user_events":
            target = fields["username"] = username(target, r"[a-zA-Z0-9][a-zA-Z0-9-]{0,38}", "GitHub 用户")
        else:
            if not re.fullmatch(r"[a-zA-Z0-9_#+ .-]{0,48}", target) or target in (".", ".."):
                raise InvalidSettings("请检查编程语言。")
            fields.update(language=target, since=period)
            target += "/" + period
        unique = fields["type"] + "/" + target
    elif kind == "reddit":
        unique = fields["subreddit"] = username(fields["subreddit"].removeprefix("r/"), r"[a-zA-Z0-9_]{2,21}", "社区")
    elif kind == "telegram":
        unique = fields["channel"] = username(fields["channel"], r"[a-zA-Z][a-zA-Z0-9_]{3,31}", "频道")
    elif kind == "rss":
        fields["public_only"] = True
        unique = fields["url"]
    else:
        symbols = list(dict.fromkeys(re.split(r"[\s,，]+", fields["symbols"].upper())))
        if not 1 <= len(symbols) <= 12 or any(not re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,11}", s) for s in symbols):
            raise InvalidSettings("请填写 1 到 12 个股票代码，用逗号分隔。")
        fields.update(symbols=symbols, provider="yfinance")
        unique = fields["name"]
    return apply_fields(raw, fields), unique


def merge_rows(kind, entries, existing, default_instance):
    if not isinstance(entries, list) or len(entries) > limit_for(kind):
        raise InvalidSettings(f"最多可配置 {limit_for(kind)} 条订阅。")
    rows, ids, targets = [], set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or "id" not in entry:
            raise InvalidSettings("订阅格式无效。")
        index = entry["id"]
        original = {}
        if index is not None:
            if type(index) is not int or not 0 <= index < len(existing) or index in ids:
                raise InvalidSettings("订阅标识无效。")
            ids.add(index)
            original = existing[index]
        row, unique = merge_row(kind, original, {k: v for k, v in entry.items() if k != "id"}, default_instance)
        identity = unique if kind == "rss" else unique.casefold()
        if identity in targets:
            raise InvalidSettings("存在重复订阅，请检查后再保存。")
        targets.add(identity)
        rows.append(row)
    return rows


def update_source(payload: dict, kind: str, settings: dict) -> dict:
    """Build a complete candidate using only data from one validated source form."""
    if (kind not in FIELDS and kind != "collection") or not isinstance(settings, dict):
        raise InvalidSettings("请选择有效的信息源。")
    current = Config.model_validate(payload)
    if kind == "collection":
        candidate = deepcopy(payload)
        candidate.setdefault("collection", {}).update(checked(POOL_FIELDS, settings))
        Config.model_validate(candidate)
        return candidate
    if kind in payload.get("sources", {}):
        settings_view(kind, current, True)  # refuse mutation of protected groups
    candidate = deepcopy(payload)
    sources = candidate.setdefault("sources", {})
    old = sources.get(kind) or ([] if kind in LISTS else {})
    values = settings.copy()
    entries = values.pop("entries", None) if kind in ROWS else None
    fields = checked(FIELDS[kind], values)
    if kind == "mastodon":
        fields["default_instance"] = public_instance(fields["default_instance"])
        fields["public_only"] = True
    if kind in ROWS:
        rows = merge_rows(kind, entries, originals(kind, old), fields.get("default_instance"))
    if kind in LISTS:
        sources[kind] = rows
    else:
        if kind in SOCIAL:
            if fields["enabled"] and not any(row["enabled"] for _, row in rows):
                raise InvalidSettings("请至少启用一条订阅，或关闭此来源。")
            for group in SOCIAL[kind]:
                fields[group] = [row for name, row in rows if name == group]
        elif kind in NESTED:
            has_targets = (rows or fields["keywords"]) if kind == "twitter" else any(row["enabled"] for row in rows)
            if fields["enabled"] and not has_targets:
                raise InvalidSettings("请至少启用一条订阅，或关闭此来源。")
            fields[NESTED[kind]] = rows
        if kind == "twitter":
            fields["mode"] = "octoscope"
        elif kind == "reddit":
            fields.update(mode="public_index", fetch_comments=0)
        elif kind == "google_news":
            fields.update(language=EDITIONS[fields["ceid"]][0], country=fields["ceid"].split(":")[0])
        sources[kind] = apply_fields(old, fields)
    config = Config.model_validate(candidate)
    settings_view(kind, config, True)
    return candidate
