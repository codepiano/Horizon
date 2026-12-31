const $ = (id) => document.getElementById(id);
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
function button(label, className, onClick) {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

const catalog = {
  collection: ["采集调度", "试采和正式采集都使用这组设置。各来源轮流启动请求，空闲名额可由其他来源使用。启动间隔决定相邻两次请求至少错开多久，填 0 可不等待。整轮采集没有时长限制。",
    "M3 7h5m4 0h9M3 17h10m4 0h4M8 7a2 2 0 1 0 4 0 2 2 0 1 0-4 0M13 17a2 2 0 1 0 4 0 2 2 0 1 0-4 0"],
  hackernews: ["Hacker News", "读取热门榜单中达到最低得分的文章。", "Y"],
  rss: ["RSS / Atom", "填写公开订阅地址。私有订阅链接和带有令牌的地址请保留在本机配置文件中。",
    "M4 5a15 15 0 0 1 15 15M4 11a9 9 0 0 1 9 9M5 17a1.5 1.5 0 1 1 0 3 1.5 1.5 0 1 1 0-3"],
  github: ["GitHub", "可关注公开仓库发布、用户公开动态或趋势榜。匿名访问受 GitHub 频率限制。",
    "M6 8v8m0-8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5m0 8a2.5 2.5 0 1 0 0 5 2.5 2.5 0 1 0 0-5M6 16c0-6 11 0 11-8m0 0a2.5 2.5 0 1 0 0-5 2.5 2.5 0 1 0 0 5"],
  reddit: ["Reddit", "通过 Google 新闻检索公开社区，收录可能不完整。只读取索引中的标题、链接和摘要，不获取票数或评论。",
    "M4 4h16v13H10l-5 4v-4H4ZM8 9h8m-8 4h5"],
  telegram: ["Telegram", "仅支持公开频道。填写频道名或 @用户名，不需要邀请链接。",
    "M2 11 22 3l-4 18-7-6-4 3 .3-5ZM7.3 13 17 7l-6 8"],
  twitter: ["X / Twitter", "账号与关键词可单独或同时订阅。账号通过 Cookie Vault 读取，最多 20 个。关键词通过 OctoScope 的 OpenCLI 使用浏览器登录态，按最新搜索，同一条推文只收录一次。",
    "M4 4h5l11 16h-5ZM4 20l6.5-7.1M13.5 11 20 4"],
  bluesky: ["Bluesky", "订阅公开账号或搜索关键词，无需登录。账号请填写完整域名。关键词将提交到 Bluesky 的公开搜索接口。", "B"],
  mastodon: ["Mastodon", "订阅公开账号或话题标签。账号可带域名，话题默认从指定实例读取。部分实例会限制匿名访问。", "M"],
  google_news: ["Google 新闻", "按关键词和新闻版本检索。可用 OR 连接同义词，例如「人工智能 OR 开源模型」。",
    "M5 4h15v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8h2zm0 0v14a2 2 0 0 1-2 2M9 8h7M9 12h7m-7 4h4"],
  gdelt: ["GDELT", "按关键词检索全球媒体报道。公开接口可能限流，遇到限流请稍后再试。",
    "M21 12a9 9 0 1 0-18 0 9 9 0 1 0 18 0M3 12h18M12 3c-6 5-6 13 0 18 6-5 6-13 0-18"],
  openbb: ["OpenBB", "从 Yahoo Finance 读取观察列表的公司新闻，可同时获取 SEC 公告。开启补查后，股票代码也会提交给 Google 新闻。",
    "M4 4v16h16M8 15v-3m5 3V5m5 10V9"],
};
const codes = {
  VAULT_GRANT_REQUIRED: "没有有效的专用授权，请检查 Cookie Vault。",
  VAULT_SCOPE_CHANGED: "授权范围已变更，采集已停止。请检查 x.com 授权。",
  VAULT_UNAVAILABLE: "暂时无法连接 Cookie Vault。",
  X_SEARCH_TIMEOUT: "部分关键词搜索超时，点击结果查看详情。",
  X_SEARCH_FAILED: "关键词搜索失败，请检查 OctoScope 服务及浏览器中的 X 登录状态。",
  X_LOGIN_REQUIRED: "X 登录已失效或未同步。请登录 X 并同步 Cookie Vault。",
  X_VERIFICATION_REQUIRED: "X 要求验证访问权限，请在浏览器中检查账号。",
  X_RATE_LIMITED: "X 暂时限流，请稍后再试。",
  RATE_LIMITED: "来源暂时限流，请稍后再试。",
  READER_UNAVAILABLE: "未连接 OctoScope 的 X 采集器。",
  READER_TIMEOUT: "OctoScope 读取超时。",
  INVALID_QUERY: "请检查账号格式和数量。",
  X_UNAVAILABLE: "X 暂时无法读取该账号，请检查账号名或稍后再试。",
};

function mark(kind) {
  const tile = el("span", "mark " + kind);
  tile.setAttribute("aria-hidden", "true");
  const path = catalog[kind][2];
  if (path.length === 1) tile.textContent = path;
  else {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("class", "icon");
    svg.setAttribute("viewBox", "0 0 24 24");
    const line = document.createElementNS(svg.namespaceURI, "path");
    line.setAttribute("d", path);
    svg.append(line);
    tile.append(svg);
  }
  return tile;
}

const state = {groups: [], filter: "all", checks: new Map(), testing: null, stop: false, loaded: false};
const nameOf = (g) => catalog[g.kind][0];
const canCheck = (g) => g.active > 0 && !g.locked;
const account = (user) => "@" + user.replace(/^@/, "");

function describe(g) {
  if (g.locked) return ["高级配置", "请在本机配置文件中管理"];
  const s = g.settings;
  const rows = s.entries || [];
  const list = (label) => rows.map(label).join("、") || "暂无订阅";
  const count = (unit) => rows.length ? rows.length + " " + unit : "";
  switch (g.kind) {
    case "hackernews": return ["热门榜前 " + s.fetch_top_stories + " 条", "最低 " + s.min_score + " 分"];
    case "rss": return [list(r => r.name), count("个订阅地址")];
    case "github": return [list(r => r.type === "trending" ? (r.target || "全部") + " 趋势榜" :
      r.type === "user_events" ? account(r.target) : r.target),
      rows.length && rows.every(r => r.type === "repo_releases") ? "仓库发布" : count("项订阅")];
    case "reddit": return [list(r => "r/" + r.subreddit), "Google 新闻索引"];
    case "telegram": return [list(r => account(r.channel)), "公开频道"];
    case "bluesky": return [list(r => r.type === "users" ? account(r.target) : "「" + r.target + "」"), "账号与关键词"];
    case "mastodon": return [list(r => {
      const host = r.instance || s.default_instance;
      if (r.type === "hashtags") return "#" + r.target + " · " + host;
      return account(r.target) + (r.target.includes("@") ? "" : "@" + host);
    }), "默认实例 · " + s.default_instance];
    case "twitter": {
      const targets = [...rows.map(r => account(r.user)), ...s.keywords];
      return [targets.join("、") || "暂无订阅",
        rows.length + " 个账号 · " + s.keywords.length + " 条搜索 · 每项最多 " + s.fetch_limit + " 条"];
    }
    case "google_news": return [s.query, (g.fields.ceid.options[s.ceid] || "") + " · 最多 " + s.max_results + " 条"];
    case "gdelt": return [s.query, g.fields.language.options[s.language] + " · 最多 " + s.max_records + " 条"];
    case "openbb": return [list(r => r.symbols), "公司新闻" + (s.fetch_filings ? " · SEC 公告" : "")];
  }
}

async function request(url, body) {
  const options = {headers: {"X-Horizon-Request": "1"}, cache: "no-store", credentials: "omit"};
  if (body) {
    options.method = "POST";
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let data, response;
  try {
    response = await fetch(url, options);
    data = await response.json();
  } catch {
    throw new Error("无法连接本机 Horizon，请检查服务状态。");
  }
  if (!response.ok) throw new Error(data.error || "操作失败，请重新载入。");
  return data;
}

function notice(message, isError = false) {
  $("message").textContent = message;
  $("message").hidden = !message;
  $("message").classList.toggle("error", isError);
}

function setView(view) {
  Object.assign(state, view, {loaded: true});
  $("service").textContent = view.busy ? "服务忙碌" : "服务在线";
  $("service").classList.add("online");
  const count = view.groups.filter(g => g.active).length;
  const total = view.groups.reduce((sum, g) => sum + g.active, 0);
  $("counts").textContent = count + " 类已启用 · " + total + " 个订阅目标 · 默认采集最近 " + view.window + " 小时";
  $("access").textContent = "Cookie Vault · " + (view.access.authorized ? "X 账号已授权" : "X 账号待连接");
  $("vault").classList.toggle("warn", !view.access.authorized);
  $("vault").disabled = false;
  const settings = view.pool.settings;
  $("pool-summary").textContent = "采集调度 · " + settings.concurrency + " 并发 · " +
    (settings.start_interval_ms ? "间隔 " + settings.start_interval_ms + " ms" : "无间隔");
  $("load-error").hidden = true;
  render();
}

async function load() {
  $("reload").disabled = $("retry").disabled = true;
  notice("");
  try {
    const view = await request("/api/sources");
    if (state.version !== view.version) state.checks.clear();
    setView(view);
    if (view.previewId) await followPreview(view.previewId);
  } catch (error) {
    state.loaded = false;
    $("service").textContent = "未连接";
    $("service").classList.remove("online");
    $("load-error").querySelector("span").textContent = error.message;
    $("load-error").hidden = false;
    $("vault").disabled = true;
    render();
  } finally {
    $("reload").disabled = !!state.testing;
    $("retry").disabled = false;
  }
}

function info(title, lines, items = []) {
  $("info-title").textContent = title;
  $("info-body").replaceChildren(...lines.filter(Boolean).map(text => el("p", "", text)));
  if (items.length) {
    const list = el("ol");
    for (const item of items) {
      const entry = el("li");
      const heading = el(item.url ? "a" : "strong", "", item.title);
      if (item.url) {
        heading.href = item.url;
        heading.rel = "noreferrer noopener";
        heading.target = "_blank";
      }
      entry.append(heading);
      if (item.snippet && item.snippet !== item.title) entry.append(el("p", "", item.snippet));
      list.append(entry);
    }
    $("info-body").append(list);
  }
  $("info").showModal();
  $("info-body").scrollTop = 0;
}

function vaultInfo() {
  const a = state.access;
  const check = state.checks.get("twitter");
  info("Cookie Vault · X", [
    a.authorized ? "已授权 OctoScope 读取 x.com 会话。" + (a.permanent ? "长期有效，可随时手动撤销。" : "") :
      codes[a.code] || "尚未连接，请检查专用授权。",
    check ? resultText(check) : "授权有效期与网站登录状态相互独立。试采 X 可检查当前登录是否能读取帖子。",
    "撤销「OctoScope · Horizon X」授权可停止账号读取。关键词搜索使用浏览器登录态，移除关键词或停用 X 信息源可停止搜索。",
  ]);
}

function resultText(result) {
  if (result.status === "failure") return codes[result.code] || "读取失败，请检查订阅设置或稍后重试。";
  const prefix = "最近 " + result.hours + " 小时";
  if (result.status === "empty") return prefix + "没有符合条件的新内容。";
  return prefix + "读取到 " + result.count + " 条内容。" +
    (result.status === "partial_failure" ? (codes[result.code] || "部分订阅读取失败。") : "");
}

function checkResult(g) {
  const result = state.checks.get(g.kind);
  if (state.testing?.includes(g.kind) && !result) return el("span", "good", "试采中…");
  if (!result) return el("span", "quiet", g.active && !g.locked ? "尚未试采" : "—");
  const [label, color] = {
    success: [result.count + " 条", "good"], empty: ["暂无更新", "quiet"],
    partial_failure: [result.count + " 条 · 部分失败", "warn"],
    failure: [result.code?.includes("RATE_LIMITED") ? "暂时限流" : "读取失败", "bad"],
  }[result.status];
  const resultButton = button(label, "result " + color, () => info(nameOf(g) + " · 试采结果", [
    result.checkedAt && new Date(result.checkedAt).toLocaleString("zh-CN"), resultText(result),
    result.accounts && result.status !== "failure" && Object.entries(result.accounts)
      .map(([u, n]) => account(u) + " " + n + " 条").join("，"),
    ...(result.keywords || []).map(k => "搜索「" + k.query + "」 · " +
      (k.timedOut ? "搜索超时" : k.failed ? "读取失败" : k.count + " 条")),
    result.truncated > 0 && result.truncated + " 条仅取得截短文本。",
    result.fallback && "本次包含 Google 新闻补查结果。",
    g.kind === "reddit" && "公开索引不包含投票和评论。",
    result.count > result.items?.length && "仅预览前 " + result.items.length + " 条。",
  ], result.items));
  resultButton.title = resultText(result);
  return resultButton;
}

function render() {
  const term = $("search").value.trim().toLowerCase();
  const visible = state.groups.filter(g => {
    if (state.filter === "on" && !g.active || state.filter === "off" && g.active) return false;
    const terms = (g.settings?.entries || []).flatMap(entry => Object.values(entry).filter(v => typeof v === "string"));
    return [nameOf(g), g.kind, ...describe(g), ...terms].join(" ").toLowerCase().includes(term);
  });
  $("empty").hidden = !state.loaded || visible.length !== 0;
  $("rows").replaceChildren();
  for (const g of visible) {
    const row = el("tr");
    const heading = el("th");
    heading.scope = "row";
    const brand = el("div", "source");
    brand.append(mark(g.kind), el("span", "", nameOf(g)));
    heading.append(brand);
    const target = el("td", "targets");
    const [main, sub] = describe(g);
    const title = el("span", "ellipsis", main);
    title.title = main;
    target.append(title);
    if (sub) target.append(el("span", "meta ellipsis", sub));
    const access = el("td", "", g.kind === "reddit" ? "公开索引" : "公开");
    if (g.kind === "twitter") {
      access.textContent = g.locked ? "高级配置" : g.settings.keywords.length ? "OpenCLI" : "Cookie Vault";
      if (g.settings?.keywords.length && g.settings.entries.length) access.append(el("div", "meta", "Cookie Vault"));
    }
    const status = el("td");
    status.append(el("span", "pill" + (g.active ? " enabled" : ""), g.active ? "已启用" : "已停用"));
    const outcome = el("td");
    outcome.append(checkResult(g));
    const actions = el("td");
    const controls = el("div", "actions");
    const test = button("试采", "link", () => run([g]));
    test.disabled = !state.loaded || !!state.testing || !canCheck(g);
    test.setAttribute("aria-label", "试采 " + nameOf(g));
    const edit = button("配置", "button", () => openEditor(g));
    edit.setAttribute("aria-label", "配置 " + nameOf(g));
    edit.dataset.kind = g.kind;
    edit.disabled = !state.loaded || !!state.testing || g.locked;
    controls.append(test, edit);
    actions.append(controls);
    row.append(heading, target, access, status, outcome, actions);
    $("rows").append(row);
  }
  $("pool").disabled = !state.loaded || !!state.testing;
  $("test-all").disabled = !state.loaded || !state.groups.some(canCheck) || (!!state.testing && !state.previewId) || state.stop;
  $("test-all").querySelector("span").textContent = !state.testing ? "试采全部" :
    state.stop ? "正在停止" : state.previewId ? "停止试采" : "正在启动";
  $("test-all").querySelector("path").setAttribute("d", state.testing ? "M6 6h12v12H6Z" : "M7 4.5v15L20 12Z");
  $("hours").disabled = $("reload").disabled = !!state.testing;
}

let previewTimer, generation = 0;

function previewError(error) {
  state.testing = null;
  state.stop = false;
  render();
  notice(error.message + " 可重新载入以查看当前任务。", true);
}

function showPreview(job) {
  const refreshRows = !state.testing || state.previewId !== job.id || job.status !== "running" ||
    Object.keys(job.results).some(kind => !state.checks.has(kind));
  state.previewId = job.id;
  state.stop = job.status === "stopping";
  if ($("hours").value !== String(job.hours)) {
    state.checks.clear();
    $("hours").value = String(job.hours);
  }
  for (const [kind, result] of Object.entries(job.results)) state.checks.set(kind, result);
  const running = job.status === "running" || state.stop;
  const results = Object.values(job.results);
  const total = results.reduce((n, r) => n + r.count, 0);
  state.testing = running ? job.kinds : null;
  $("service").textContent = running ? "正在试采" : "服务在线";
  if (refreshRows) render();
  if (running) {
    const pool = job.pool;
    const counts = pool.concurrency ? " · " + pool.active + "/" + pool.concurrency + " 正在读取 · " +
      pool.waiting + " 个请求排队 · 已处理 " + pool.completed + " 个请求" : "";
    const target = job.kinds.length === 1 ? catalog[job.kinds[0]][0] : results.length + "/" + job.kinds.length + " 类来源完成";
    notice(state.stop ? "正在停止试采，等待已发出的请求结束。" : "正在试采 · " + target + counts);
    previewTimer = setTimeout(() => followPreview(job.id), 1200);
  } else if (job.status === "failed") {
    notice("试采中断，已完成的来源仍可查看。", true);
  } else if (job.status === "stopped") {
    notice("已停止试采。已完成 " + results.length + " 类来源，共读取 " + total + " 条。");
  } else {
    const failed = results.filter(result => result.status.includes("failure")).length;
    const summary = job.kinds.length === 1 ? catalog[job.kinds[0]][0] + " · " + resultText(results[0]) :
      "已试采 " + results.length + " 类来源，共读取 " + total + " 条。" +
      (failed ? failed + " 类来源有失败项，点击试采结果查看详情。" : "");
    notice(summary, !!failed);
  }
}

async function followPreview(id, body) {
  const current = ++generation;
  clearTimeout(previewTimer);
  try {
    const job = await request("/api/preview", body);
    if (current !== generation) return;
    if ((id && job.id !== id) || state.version !== job.version) throw new Error("试采任务或配置已变更。");
    showPreview(job);
  } catch (error) {
    if (current === generation) previewError(error);
  }
}

function run(groups) {
  if (state.testing) return;
  const kinds = groups.map(group => group.kind);
  for (const kind of kinds) state.checks.delete(kind);
  state.testing = kinds;
  state.previewId = null;
  render();
  notice("正在启动试采…");
  return followPreview(null, {kinds, version: state.version, hours: Number($("hours").value)});
}

$("test-all").addEventListener("click", () => {
  if (!state.testing) return run(state.groups.filter(canCheck));
  state.stop = true;
  render();
  return followPreview(state.previewId, {action: "stop", id: state.previewId});
});
$("pool").addEventListener("click", () => openEditor(state.pool));
$("vault").addEventListener("click", vaultInfo);
$("hours").addEventListener("change", () => {
  state.checks.clear();
  notice("");
  render();
});
$("search").addEventListener("input", render);
$("reload").addEventListener("click", load);
$("retry").addEventListener("click", load);
for (const tab of document.querySelectorAll("[data-filter]")) {
  tab.addEventListener("click", () => {
    state.filter = tab.dataset.filter;
    for (const item of tab.parentNode.children) item.setAttribute("aria-pressed", String(tab === item));
    render();
  });
}

let editing, draft, pending = false;
const dialog = $("edit");
const changed = () => JSON.stringify(draft) !== JSON.stringify(editing.settings);
const defaults = (specs) => Object.fromEntries(Object.entries(specs).map(([k, spec]) => [k, spec.default]));

function editState() {
  $("save").disabled = pending || !changed();
  $("add").disabled = pending || (draft.entries || []).filter(e => !e.removed).length >= editing.maxEntries;
  $("cancel").disabled = $("close").disabled = pending;
  $("save").textContent = pending ? "正在保存…" : "保存更改";
  $("edit-body").inert = pending;
  $("edit-error").hidden = true;
}

function fields(node, specs, values, prefix) {
  const form = new Map();
  for (const [key, spec] of Object.entries(specs)) {
    const checkbox = spec.type === "checkbox";
    const label = el("label", checkbox ? "field check" : "field");
    if (spec.type === "lines" || ["user", "url", "query", "news_fallback", "instance"].includes(key) || (editing.kind === "rss" && key === "name")) {
      label.classList.add("wide");
    }
    const caption = el("span", "", spec.label);
    const control = el(spec.type === "lines" ? "textarea" : spec.type === "select" ? "select" : "input");
    control.name = prefix + key;
    control.id = "setting-" + control.name;
    label.htmlFor = control.id;
    if (spec.type === "lines") {
      control.rows = Math.max(3, Math.min(values[key].length, 8));
      control.value = values[key].join("\n");
      control.placeholder = spec.placeholder;
      control.spellcheck = false;
      label.append(caption, control);
    } else if (spec.type === "select") {
      const wrap = el("span", "select-wrap");
      for (const [value, text] of Object.entries(spec.options)) control.add(new Option(text, value));
      control.value = values[key];
      wrap.append(control);
      label.append(caption, wrap);
    } else {
      control.type = spec.type;
      if (checkbox) {
        control.checked = values[key];
        label.append(control, caption);
      } else {
        control.value = values[key];
        control.required = !spec.optional;
        if (spec.type === "number") {
          control.min = spec.min;
          control.max = spec.max;
          control.step = 1;
        } else {
          control.placeholder = spec.placeholder;
          control.maxLength = spec.max;
          control.spellcheck = false;
        }
        label.append(caption, control);
      }
    }
    form.set(key, {label, control, caption});
    control.addEventListener(spec.type === "select" || checkbox ? "change" : "input", () => {
      values[key] = spec.type === "lines" ? control.value.split("\n").map(line => line.trim()).filter(Boolean)
        : checkbox ? control.checked : spec.type === "number" ? control.valueAsNumber : control.value;
      if (key === "type") targetFields(true);
      editState();
    });
    node.append(label);
  }
  function targetFields(reset) {
    const {control, caption} = form.get("target");
    if (reset) values.target = control.value = "";
    if (editing.kind !== "github") {
      const alternate = {keywords: ["搜索关键词", "open source LLM"], hashtags: ["话题标签", "#opensource"]};
      const [name, example] = alternate[values.type] || [specs.target.label, specs.target.placeholder];
      caption.textContent = name;
      control.placeholder = example;
      return;
    }
    const trending = values.type === "trending";
    const user = values.type === "user_events";
    caption.textContent = trending ? "编程语言（可选）" : user ? "GitHub 用户" : "仓库";
    control.placeholder = trending ? "留空表示全部语言" : user ? "@username" : "owner/repo";
    control.required = !trending;
    form.get("since").label.hidden = !trending;
    form.get("since").control.disabled = !trending;
  }
  if (form.has("type")) targetFields(false);
}

function renderEntries(focusIndex = -1) {
  const entries = $("entries");
  entries.replaceChildren();
  const rowNames = {openbb: "观察列表", telegram: "频道", reddit: "社区", twitter: "账号"};
  const name = rowNames[editing.kind] || "订阅";
  $("add").hidden = !editing.rowFields;
  if (!editing.rowFields) return;
  $("add").textContent = "＋ 添加" + name;
  draft.entries.forEach((row, index) => {
    const line = el("div", "entry" + (row.removed ? " removed" : ""));
    line.setAttribute("role", "group");
    const title = name + " " + (index + 1);
    line.setAttribute("aria-label", title);
    const head = el("div", "entry-head");
    const remove = button(row.removed ? "撤销移除" : "移除", "", () => {
      if (row.removed) delete row.removed;
      else if (row.id === null) draft.entries.splice(index, 1);
      else row.removed = true;
      renderEntries(index);
      editState();
    });
    remove.setAttribute("aria-label", remove.textContent + title);
    head.append(el("span", "", title + (row.removed ? " · 保存后移除" : "")), remove);
    line.append(head);
    if (!row.removed) {
      const grid = el("div", "field-grid");
      fields(grid, editing.rowFields, row, "row-" + index + "-");
      line.append(grid);
    }
    entries.append(line);
    if (index === focusIndex) (line.querySelector("input,select") || remove).focus();
  });
  if (focusIndex >= draft.entries.length) $("add").focus();
}

function openEditor(group) {
  editing = group;
  draft = structuredClone(group.settings);
  $("edit-title").textContent = group.kind === "collection" ? "采集调度" : "配置 " + nameOf(group);
  $("edit-icon").replaceChildren(mark(group.kind));
  $("edit-help").textContent = catalog[group.kind][1];
  if (group.kind === "twitter" && draft.entries.length && !state.access.authorized) {
    $("edit-help").textContent += " " + (codes[state.access.code] || "X 尚未授权。");
  }
  $("main-fields").replaceChildren();
  fields($("main-fields"), group.fields, draft, "");
  renderEntries();
  editState();
  dialog.showModal();
  $("edit-body").scrollTop = 0;
}

$("add").addEventListener("click", () => {
  draft.entries.push({id: null, ...defaults(editing.rowFields)});
  renderEntries(draft.entries.length - 1);
  editState();
  $("entries").lastElementChild.scrollIntoView({block: "nearest"});
});

function cancelEdit() {
  if (pending) return;
  if (changed()) $("confirm").showModal();
  else dialog.close();
}
dialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  cancelEdit();
});
$("cancel").addEventListener("click", cancelEdit);
$("close").addEventListener("click", cancelEdit);
$("keep").addEventListener("click", () => $("confirm").close());
$("discard").addEventListener("click", () => {
  $("confirm").close();
  dialog.close();
});

$("source-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (pending || !changed()) return;
  pending = true;
  editState();
  const settings = structuredClone(draft);
  if (settings.entries) settings.entries = settings.entries.filter(entry => !entry.removed);
  try {
    const view = await request("/api/sources", {version: state.version, kind: editing.kind, settings});
    state.checks.delete(editing.kind);
    dialog.close();
    setView(view);
    notice(nameOf(editing) + " 已保存，下次采集生效。");
    const opener = [...document.querySelectorAll("[data-kind]")].find(node => node.dataset.kind === editing.kind);
    (editing.kind === "collection" ? $("pool") : opener || $("search")).focus({preventScroll: true});
  } catch (error) {
    pending = false;
    editState();
    $("edit-error").textContent = error.message;
    $("edit-error").hidden = false;
  } finally {
    pending = false;
  }
});

load();
