const $ = id => document.getElementById(id);
const isDigest = location.pathname === "/digests";
const names = {github: "GitHub", hackernews: "Hacker News", rss: "RSS", reddit: "Reddit",
  telegram: "Telegram", twitter: "X", bluesky: "Bluesky", mastodon: "Mastodon",
  openbb: "OpenBB", gdelt: "GDELT", google_news: "Google 新闻", other: "其他"};
const steps = {collect: "读取信息源", score: "逐条评分", filter: "筛选与主题去重", enrich: "补充背景与引用", render: "编排中文日报"};
const labels = {raw: "原始采集", scored: "已评分", filtered: "已入选", enriched: "扩展阅读"};
let library, run, edition, busy = false, submitting = false, pending, watched, timer;
let stage = "raw", source = "", page = 1, searchTimer;
let listRequest = 0, itemRequest = 0, libraryRequest = 0;

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}
function stamp(value, withYear = false, seconds = false) {
  if (!value) return "时间未知";
  return new Date(value).toLocaleString("zh-CN", {year: withYear ? "numeric" : undefined, month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", second: seconds ? "2-digit" : undefined, hour12: false});
}
function external(node, url) {
  if (/^https?:\/\//i.test(url)) {
    node.href = url;
    node.target = "_blank";
    node.rel = "noreferrer noopener";
  }
  return node;
}
function setLink(node, href, title) {
  node.hidden = !href;
  if (href) node.href = href;
  if (title) node.textContent = title;
}
function resultsUrl(id) { return "/results?" + new URLSearchParams({run: id}); }
function digestKey(entry) {
  const key = entry.run ? {run: entry.run} : {archive: entry.archive};
  return {...key, language: entry.language};
}
function digestUrl(entry) { return "/digests?" + new URLSearchParams(digestKey(entry)); }
function showError(message = "") {
  $("error").textContent = message;
  $("error").hidden = !message;
}
function online(ok) {
  $("service").textContent = ok ? "服务在线" : "连接中断";
  $("service").classList.toggle("online", ok);
}
async function api(path, params, body) {
  const headers = {"X-Horizon-Request": "1"};
  const options = {headers, cache: "no-store"};
  if (body) {
    headers["Content-Type"] = "application/json";
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  let resp;
  try {
    resp = await fetch("/api/" + path + (params ? "?" + new URLSearchParams(params) : ""), options);
  } catch {
    online(false);
    throw new Error("无法连接本机 Horizon。请检查控制面板后刷新记录。");
  }
  online(true);
  const result = await resp.json().catch(() => null);
  if (!result || !resp.ok) throw new Error(result?.error || "无法读取记录，请刷新重试。");
  return result;
}
function options(select, pairs, selected) {
  select.replaceChildren(...pairs.map(([value, label]) => new Option(label, value)));
  select.value = String(selected);
  if (select.selectedIndex < 0) select.selectedIndex = 0;
  select.title = select.selectedOptions[0]?.text || "";
}
function batchTitle(entry) {
  const size = entry.stages.raw;
  return [stamp(entry.created, true, true), entry.hours && entry.hours + " 小时",
    size == null ? "待保存" : size + " 条"].filter(Boolean).join(" · ");
}
function commands() {
  const ready = library?.enabled.length && !busy && !submitting;
  const brief = run?.digests.find(entry => entry.language === "zh") || run?.digests[0];
  $("collect").hidden = isDigest;
  $("collect").disabled = !ready;
  $("generate").hidden = isDigest || !!brief || !run;
  $("generate").disabled = busy || submitting || !library?.window || !run?.stages.raw;
  setLink($("to-digest"), !isDigest && brief && digestUrl(brief));
  setLink($("to-run"), isDigest && (edition?.run ? resultsUrl(edition.run) : "/results"),
    edition?.run ? "查看采集批次" : "前往采集结果");
}
function empty(title, note, href, action) {
  $("welcome").hidden = false;
  $("welcome-title").textContent = title;
  $("welcome-text").textContent = note;
  setLink($("welcome-link"), href, action);
}
function selectBatch(id, reset) {
  const active = library.runs.find(r => r.id === id);
  run = active || library.runs[0];
  if (!run) {
    $("results").hidden = true;
    $("counts").textContent = "尚无正式采集记录";
    return empty("开始第一次采集", library.enabled.length ?
      "点击「采集并保存」读取已启用的订阅。信息源页的试采不会写入这里。" :
      "请先检查本机配置并启用信息源。", "/", "管理信息源");
  }
  if (id && !active) showError("找不到指定的采集批次，已显示最近一次记录。");
  if (reset || !(stage in run.stages)) {
    stage = "raw";
    page = 1;
    source = $("query").value = "";
  }
  history.replaceState(null, "", resultsUrl(run.id));
  $("results").hidden = false;
  const titles = library.runs.map(batchTitle);
  const duplicates = new Set(titles.filter((v, i) => titles.indexOf(v) !== i));
  options($("run"), library.runs.map((r, i) => [r.id,
    titles[i] + (duplicates.has(titles[i]) ? " · " + r.id.slice(-8) : "")]), run.id);
  const failed = run.outcomes.filter(o => o.status.includes("failure")).length;
  $("report").textContent = failed ? "来源明细 · " + failed + " 类有异常" : "来源明细";
  $("report").classList.toggle("warn", !!failed);
  $("report").disabled = !run.outcomes.length;
  $("counts").textContent = ["共 " + library.runs.length + " 个批次",
    run.outcomes.length && "本次读取 " + run.outcomes.length + " 类来源",
    run.stages.raw != null && "保存 " + run.stages.raw + " 条",
    run.enrichmentPartial && "部分扩展阅读未完成"].filter(Boolean).join(" · ");
  return listItems();
}

function stageButtons() {
  for (const button of $("stages").children) {
    const name = button.dataset.stage;
    const count = run.stages[name];
    button.disabled = !(name in run.stages);
    button.textContent = labels[name] + (count == null ? "" : " " + count);
    button.setAttribute("aria-pressed", name === stage);
    button.title = button.disabled ? "本批次尚无此阶段的记录" : labels[name];
  }
}
function story(item) {
  const button = el("button");
  button.type = "button";
  button.dataset.index = item.index;
  const meta = el("span", "story-meta");
  meta.append(el("span", "origin", names[item.source]), el("span", "ellipsis", item.label || item.author));
  if (item.score != null) meta.append(el("span", "rating", item.score.toFixed(1) + " 分"));
  const date = el("time", "", stamp(item.published));
  if (item.published) date.dateTime = item.published;
  meta.append(date);
  const title = item.localized || item.title;
  button.append(meta, el("span", "story-title", title));
  if (item.snippet && !title.startsWith(item.snippet)) button.append(el("span", "excerpt", item.snippet));
  button.addEventListener("click", () => readItem(item.index));
  return button;
}
async function listItems() {
  const request = ++listRequest;
  ++itemRequest;
  stageButtons();
  $("items").replaceChildren();
  $("item").replaceChildren();
  $("pages").textContent = "读取中…";
  $("back").disabled = $("next").disabled = true;
  const available = stage in run.stages;
  $("source").disabled = $("query").disabled = !available;
  if (!available) {
    $("pages").textContent = "尚未保存";
    $("item").append(el("p", "placeholder", "本批次暂无采集结果，完成采集后可在这里阅读。"));
    return;
  }
  try {
    const result = await api("results", {run: run.id, stage, page, source, q: $("query").value.trim()});
    if (request !== listRequest) return;
    const total = Object.values(result.sources).reduce((n, v) => n + v, 0);
    options($("source"), [["", "全部来源 " + total],
      ...Object.entries(result.sources).map(([k, n]) => [k, names[k] + " " + n])], source);
    if (result.total && (page - 1) * result.pageSize >= result.total) {
      page = 1;
      return listItems();
    }
    $("items").replaceChildren(...result.items.map(story));
    $("items").scrollTop = 0;
    const pages = Math.ceil(result.total / result.pageSize);
    $("pages").textContent = "共 " + result.total + " 条" + (pages ? " · " + page + " / " + pages + " 页" : "");
    $("back").disabled = page <= 1;
    $("next").disabled = page >= pages;
    if (result.items.length) return readItem(result.items[0].index);
    $("items").append(el("p", "placeholder", total ? "没有匹配项，请更换关键词或来源。" : "这个阶段没有内容。"));
    $("item").append(el("p", "placeholder", "暂无可阅读的条目"));
  } catch (error) {
    if (request !== listRequest) return;
    $("pages").textContent = "加载失败";
    showError(error.message);
  }
}
async function readItem(index) {
  const request = ++itemRequest;
  const article = $("item");
  for (const choice of $("items").children) {
    if (choice.dataset.index === String(index)) choice.setAttribute("aria-current", "true");
    else choice.removeAttribute("aria-current");
  }
  article.setAttribute("aria-busy", "true");
  try {
    const item = await api("item", {run: run.id, stage, index});
    if (request !== itemRequest) return;
    showItem(item, article);
    article.scrollTop = 0;
  } catch (error) {
    if (request === itemRequest) article.replaceChildren(el("p", "placeholder bad", error.message));
  } finally {
    if (request === itemRequest) article.removeAttribute("aria-busy");
  }
}
function showItem(item, article) {
  const meta = el("div", "byline");
  meta.append(el("span", "origin", names[item.source]));
  for (const value of new Set([item.label, item.author, stamp(item.published, true)])) {
    if (value) meta.append(el("span", "", value));
  }
  if (item.score != null) meta.append(el("span", "rating", item.score.toFixed(1) + " / 10"));
  article.replaceChildren(meta, el("h2", "", item.localized || item.title));
  if (item.localized && item.localized !== item.title) article.append(el("p", "note", item.title));
  const links = el("div", "references");
  for (const [title, url] of [["打开原文 ↗", item.url], ["查看讨论 ↗", item.discussion],
    [(item.originalAuthor || "原帖") + " ↗", item.original]]) {
    if (url) links.append(external(el("a", "link", title), url));
  }
  if (links.childElementCount) article.append(links);
  function section(title, body, cls) {
    const group = el("section", cls);
    group.append(el("h3", "", title), el("p", "", body));
    article.append(group);
    return group;
  }
  if (item.summary || item.reason) {
    const summary = section("AI 摘要", item.summary, "insight");
    if (item.reason) summary.append(el("p", "note", "评分依据 · " + item.reason));
    for (const tag of item.tags) summary.append(el("span", "tag", "#" + tag.replace(/^#/, "")));
  }
  if (item.indexOnly) article.append(el("p", "note", "来自公开新闻索引，仅包含收录的标题、链接或摘要。"));
  if (item.fallback) article.append(el("p", "note", "由 OpenBB 观察列表通过 Google 新闻补查。"));
  if (item.truncated) article.append(el("p", "note", "当前采集文本有截断，完整内容请查看原文。"));
  if (item.content && item.content !== item.title) section("采集文本", item.content);
  else if (!item.content) article.append(el("p", "note", "该来源未提供正文。"));
  for (const block of item.blocks) section(block.title || "扩展阅读", block.body);
  if (item.references.length) {
    const details = el("details");
    details.append(el("summary", "", "参考资料 · " + item.references.length));
    for (const link of item.references) details.append(external(el("a", "link", link.title || link.url), link.url));
    article.append(details);
  }
  if (item.comments.length) {
    const comments = el("details");
    comments.append(el("summary", "", "来源评论 · " + item.comments.length));
    for (const c of item.comments) comments.append(el("p", "", (c.author ? c.author + " · " : "") + c.text));
    article.append(comments);
  }
}

const tags = new Set("p br hr h1 h2 h3 h4 h5 h6 strong em b i del code pre a ul ol li blockquote details summary table thead tbody tr th td".split(" "));
function renderNode(value) {
  if (typeof value === "string") return document.createTextNode(value);
  const node = el(tags.has(value.tag) ? value.tag : "span");
  if (value.tag === "a") {
    if (value.anchor) node.id = "digest-" + value.anchor;
    if (value.href?.startsWith("#item-")) node.href = "#digest-" + value.href.slice(1);
    else if (value.href) external(node, value.href);
  }
  node.append(...value.children.map(renderNode));
  return node;
}
async function readDigests(request) {
  const params = new URLSearchParams(location.search);
  const wanted = params.get("run") || params.get("archive");
  const language = params.get("language");
  edition = library.digests.find(d => (d.run === params.get("run") || d.archive === params.get("archive")) &&
    (!language || language === d.language));
  if (wanted && !edition) showError("找不到指定的日报。请从历史日报中选择其他版本。");
  edition ||= library.digests[0];
  $("counts").textContent = "本机共保存 " + library.digests.length + " 份日报";
  if (!edition) {
    $("digests").hidden = true;
    return empty("还没有日报", "在采集结果中选一个批次，点击「生成中文日报」。", "/results", "前往采集结果");
  }
  $("digests").hidden = false;
  history.replaceState(null, "", digestUrl(edition) + location.hash);
  $("editions").replaceChildren(...library.digests.map(d => {
    const a = el("a", "", d.date);
    a.href = digestUrl(d);
    const lang = {zh: "中文", en: "英文"}[d.language] || d.language;
    a.append(el("span", "meta", lang + " · " + (d.archive ? "本机归档" : stamp(d.generated, false, true).split(" ").pop() + " 生成")));
    a.title = stamp(d.generated, true, true) + (d.run ? " · " + d.run : "");
    if (d === edition) a.setAttribute("aria-current", "page");
    return a;
  }));
  const content = $("digest");
  content.replaceChildren(el("p", "placeholder", "正在读取日报…"));
  const {nodes} = await api("digest", digestKey(edition));
  if (request !== libraryRequest) return;
  content.replaceChildren(...nodes.map(renderNode));
  if (location.hash.startsWith("#digest-")) $(decodeURIComponent(location.hash.slice(1)))?.scrollIntoView();
}

function showReport() {
  const total = run.outcomes.reduce((sum, o) => sum + (o.count || 0), 0);
  $("report-note").textContent = "各来源共取得 " + total + " 条，合并后保存 " + run.stages.raw + " 条。";
  $("outcomes").replaceChildren();
  for (const outcome of run.outcomes) {
    const label = {"RSS Feeds": "RSS", Twitter: "X", "Google News": "Google 新闻"}[outcome.name] || outcome.name;
    const [cls, note] = {success: ["good", outcome.count + " 条"], empty: ["quiet", "暂无更新"],
      partial_failure: ["warn", outcome.count + " 条 · 部分失败"], failure: ["bad", "读取失败"]}[outcome.status];
    $("outcomes").append(el("dt", "", label), el("dd", cls, note));
  }
  $("details").showModal();
}
function confirmJob(action) {
  const collect = action === "collect";
  pending = collect ? {action} : {action, run: run.id, confirm: true};
  $("action-title").textContent = collect ? "采集并保存" : "生成中文日报";
  $("submit").textContent = collect ? "开始采集" : "确认生成";
  $("options").hidden = !collect;
  if (collect) {
    const hours = [...new Set([24, 72, 168, 720, library.window])].sort((a, b) => a - b);
    options($("hours"), hours.map(h => [h, "最近 " + (h > 24 && h % 24 === 0 ? h / 24 + " 天" : h + " 小时")]), library.window);
    options($("scope"), [["", "全部已启用来源"], ...library.enabled.map(k => [k, names[k]])], "");
    $("action-text").textContent = "本次采集将单独保存为一个批次，可随时查看原文或生成日报。";
    $("action-note").textContent = "仅采集，不调用 AI。关闭页面后，Horizon 会继续运行。";
  } else {
    $("action-text").textContent = batchTitle(run);
    $("action-note").textContent = "Horizon 会复用已完成的步骤，并按需调用已配置的模型进行评分、筛选和扩展阅读，可能消耗套餐额度。日报保存在本机，不会对外发布。";
  }
  $("action").showModal();
}


function track(state) {
  clearTimeout(timer);
  busy = state.busy;
  const job = state.job;
  const running = job?.status === "running";
  if (running) watched = job.id;
  const done = watched && watched === job?.id && !running;
  $("task").hidden = !busy && !done;
  $("task").classList.toggle("error", !!done && job.status === "failed");
  $("progress").hidden = !busy;
  $("task-link").hidden = true;
  const pool = job?.pool || state.pool;
  if (busy && pool?.concurrency && pool.sources_done < pool.sources_total) {
    $("status").textContent = "正在采集 · 已完成 " + pool.sources_done + "/" + pool.sources_total +
      " 类来源 · " + pool.active + "/" + pool.concurrency + " 正在读取 · " + pool.waiting +
      " 个请求排队 · 已处理 " + pool.completed + " 个请求。关闭页面后任务仍会继续。";
  } else if (running) {
    $("status").textContent = "正在" + steps[job.step] + "，关闭页面后任务仍会继续。";
  } else if (busy) {
    $("status").textContent = "Horizon 正在处理其他任务，已有记录可正常阅读。";
  } else if (done) {
    const collect = job.action === "collect";
    const ok = job.status === "complete";
    $("status").textContent = ok ? (collect ? "采集完成，已保存 " + job.count + " 条。" : "中文日报已生成。") +
      (job.partial ? "部分内容未能读取，请检查详情。" : "") : job.error;
    if (ok) setLink($("task-link"), collect ? resultsUrl(job.run) : digestUrl({run: job.run, language: "zh"}),
      collect ? "查看批次" : "阅读日报");
  }
  commands();
  if (busy) timer = setTimeout(poll, 2500);
  return done;
}
async function poll() {
  const request = libraryRequest;
  try {
    const state = await api("jobs");
    if (request !== libraryRequest) return;
    if (!state.busy) return reload(state.job?.id === watched && state.job?.action === "collect" ? state.job.run : null);
    track(state);
  } catch (error) {
    if (request === libraryRequest) showError(error.message);
  }
}
async function start(event) {
  event.preventDefault();
  if (submitting) return;
  if (pending.action === "collect") Object.assign(pending, {hours: Number($("hours").value), source: $("scope").value});
  submitting = true;
  commands();
  $("action").close();
  showError();
  try {
    const state = await api("jobs", null, pending);
    watched = state.job.id;
    track(state);
  } catch (error) {
    showError(error.message);
  } finally {
    submitting = false;
    commands();
  }
}
async function reload(preferred) {
  const request = ++libraryRequest;
  clearTimeout(timer);
  showError();
  $("refresh").disabled = true;
  try {
    const data = await api("library");
    if (request !== libraryRequest) return;
    library = data;
    $("welcome").hidden = true;
    $("skipped").hidden = !data.skipped;
    $("skipped").textContent = "有 " + data.skipped + " 个批次无法读取，已跳过。";
    track(data);
    if (isDigest) await readDigests(request);
    else {
      const id = preferred || new URLSearchParams(location.search).get("run");
      await selectBatch(id, id !== run?.id);
    }
  } catch (error) {
    if (request !== libraryRequest) return;
    showError(error.message);
    if (!library) $("counts").textContent = "未能读取本机记录";
  } finally {
    if (request === libraryRequest) {
      commands();
      $("refresh").disabled = false;
    }
  }
}

$("heading").textContent = isDigest ? "日报" : "采集结果";
$("refresh").addEventListener("click", () => reload());
$("collect").addEventListener("click", () => confirmJob("collect"));
$("generate").addEventListener("click", () => confirmJob("digest"));
$("cancel").addEventListener("click", () => $("action").close());
$("action-form").addEventListener("submit", start);
$("report").addEventListener("click", showReport);
$("run").addEventListener("change", () => {
  showError();
  selectBatch($("run").value, true);
  commands();
});
$("stages").addEventListener("click", event => {
  const choice = event.target.dataset.stage;
  if (!choice || stage === choice) return;
  stage = choice;
  page = 1;
  source = "";
  listItems();
});
$("source").addEventListener("change", () => {
  source = $("source").value;
  page = 1;
  listItems();
});
$("query").addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(() => {
    page = 1;
    listItems();
  }, 210);
});
$("next").addEventListener("click", () => { page++; listItems(); });
$("back").addEventListener("click", () => { page--; listItems(); });
reload();
