# Horizon 本机子服务

这个 fork 保留上游的 CLI 和 stdio MCP。独立进程复用同一套采集、评分、筛选、扩展阅读和简报逻辑，提供本机 Streamable HTTP MCP。父项目只记录仓库版本和控制面板关系。启动或停止父项目不会带动 Horizon，Horizon 也不会写入父项目的数据库。

## 第一次运行

在本仓库根目录使用 Python 3.13 和 uv。先确认控制面板登记的回环端口可用。默认端口为 4321，变更时一并更新 `control-panel.json` 的 `ports`、`frontendUrl` 和 `metricsUrl`，再重新登记网关。

```sh
./scripts/init.sh
uv run --locked horizon-chatgpt login --enable-plan
uv run --locked horizon-chatgpt models
./scripts/release-start.sh
./scripts/release-status.sh
./scripts/release-version.sh
curl -fsS http://127.0.0.1:4321/healthz
```

- 初始化只补齐缺失文件。`data/config.json` 初始内容来自 [配置示例](tooling/service-config.example.json)。默认采集最近 24 小时的公开内容，生成最多 10 条中文简报。新闻门槛为 7 分，博客为 5 分。
- 采集可单独使用。模型步骤需要用户在浏览器完成 [Horizon 内置登录](docs/chatgpt.md) 并授权使用套餐。按实际可用模型调整 `ai.model`。多账户场景可在本地用 `ai.chatgpt_account` 绑定 `horizon-chatgpt accounts` 显示的注册 ID。登录文件由 Horizon 管理，默认放在 `~/.config/horizon/chatgpt`。
- 运行记录在 `data/mcp-runs/`，日志在 `.runtime/horizon.log`。版本切换保留 `data/`、`.runtime/` 和本地 `.env`。请勿提交本地配置、令牌、授权文件或简报。
- 服务按需执行命令。没有默认的定时采集、消息发送或跨项目同步。

## 阅读采集结果和日报

从控制面板的 OctoScope 子项目打开 Horizon，默认进入[采集结果](http://127.0.0.1:4321/results)。页面和 HTTP MCP 读取相同的 `data/mcp-runs/`，无需导入或同步。

1. 点击「采集并保存」，选择时间范围和信息源。默认使用配置的时间窗口和全部已启用来源。每次采集单独保存，不调用模型。「来源明细」展示合并前每类来源的数量和失败情况。
2. 在下拉框里切换批次。可按来源、关键词和处理阶段筛选，点击条目可读采集文本、原文链接、来源评论及已有 AI 分析。仅采到标题、公开索引或截短文本时，需打开原文了解完整内容。
3. 选择非空批次，点击「生成中文日报」并确认使用模型。服务复用已完成的阶段，按需执行评分、筛选、主题去重和扩展阅读。可关闭标签页，服务需保持运行。中断后可选择原批次继续生成。模型和检索服务可能接收所需的内容。页面只把成品写到本机 `data/mcp-runs/<run_id>/summary-zh.md`，日期使用本机日历，不发送、不覆盖已有日报。
4. 在[日报](http://127.0.0.1:4321/digests)中按日期、语言和生成时间选择版本。可跳转目录、展开引用或返回对应的采集批次。页面也可阅读原生 CLI 写入 `data/summaries/` 的日期归档。批次链接仅在本机可用。

## 管理订阅

在顶部选择「信息源」，或直接访问[本机信息源管理页](http://127.0.0.1:4321/)。使用右侧「配置」编辑订阅、开关、处理方案和筛选条件。移除操作可以在保存前撤销。保存后，下次采集会读取新配置，无需重启。

- 可按名称搜索来源和订阅。GitHub 支持仓库发布、公开用户动态和趋势榜。RSS 只接受公开地址，检查请求和重定向的目的地。带凭据或高级参数的旧配置可能显示为只读，请在本机文件中管理。
- Bluesky 支持公开账号和关键词，Mastodon 支持公开账号和话题标签。两类来源初始关闭，在「配置」中添加订阅并勾选「启用此来源」后生效。它们使用公开接口，无需提供登录信息。部分实例会限制匿名访问，可先试采确认。Mastodon 可按订阅指定公开 HTTPS 实例，留空时优先使用账号中的域名，其次使用默认实例。
- 「处理方案」新增「科学新闻」。可按订阅选择，已有订阅继续沿用原方案。
- 「试采」按所选时间范围读取已保存的配置。点击结果可预览前 30 条标题、摘要和原文链接，查看数量、错误提示和 X 分账号和关键词统计。试采不调用模型，不写入 MCP 批次。服务在内存里保留最近一次试采，刷新后可查看进度和结果。重新试采、保存配置或重启服务后替换或清除这份记录。点击「停止试采」可以取消本次试采，已经读完的来源仍可查看。
- 管理页与 MCP 流程共享运行锁。保存会检查版本冲突，仅改动正在编辑的来源或采集调度设置，并把上一版私有配置保存在 `.runtime/sources-previous.json`。该备份和正式文件都应只允许文件所有者读写。不要上传备份。
- 只有本机页面可调用同源管理接口。管理页面不接触服务令牌、模型账号或 Cookie。Cookie Vault 的授权状态仅代表读取权限，使用 X「试采」核对网站会话是否可用。

## 采集调度

在「信息源」页点击「采集调度」，可调整整轮共享的并发数和相邻请求的启动间隔。默认 4 个并发名额，启动至少错开 500 毫秒。各来源轮流获得空位，只有一个来源等待时，它可以使用所有空位。单个来源仍遵守自身的串行、授权或限流要求。

试采、正式采集和 MCP 采集均无整轮时限。时间范围只筛选内容的发布时间。单个请求仍可超时，排队不占用并发名额。关闭网页后已提交的任务会继续，服务重启会中断运行中的工作。详情见[采集调度说明](docs/collection-planning.md)。

## 采集范围

- 开箱启用 GitHub 公开仓库、Hacker News、RSS、Reddit 公开索引、Telegram 公开频道、GDELT、Google 新闻和 OpenBB。免登录接口仍可能限流。GitHub 匿名访问有频率限制，GDELT 短期限流时最多重试一次。
- Reddit 的 `public_index` 模式把版名发给 Google 新闻，按版面路径检索并检查发布域名，只返回索引收录的标题、链接和摘要。覆盖度取决于索引，不提供原生排序、投票或评论。上游 `native` 模式仍可通过文件配置。
- 服务构建包含 OpenBB。默认关注 NVDA、MSFT 和 SEC 公告。示例里的 `news_fallback` 开关允许 Yahoo 新闻为空或限流时，把观察列表的代码发给 Google 新闻补查。补查条目保留 Google 新闻来源，SEC 公告仍由 OpenBB 读取。
### X 账号和关键词

在「信息源」中配置 X / Twitter，选择启用后保存。可以只订阅账号、只订阅关键词，或同时使用。示例默认关闭，已有账号无需重新添加。两种订阅共用每项 1–30 条的读取上限。

- 账号订阅沿用父仓库 `tools/horizon-x/README.md` 的本机读取器和 Cookie Vault 授权，最多 20 个账号。不要在页面或配置中填写 Cookie。
- 关键词每行一个搜索式，每条最多 512 个 UTF-16 代码单元。关键词没有固定条数上限，管理接口仍限制单次请求体为 96 KiB。例如 `人工智能 lang:zh` 或 `Codex from:OpenAI -filter:replies`。每行独立搜索整个 X，限定作者需写入 `from:`。关键词通过本机 OctoScope 的 `http://127.0.0.1:3147/mcp` 调用只读 `twitter_search`，需要启用回环鉴权、OpenCLI 和已登录 X 的浏览器。查询会提交给 X，不要求 Apify 或 Cookie Vault 授权。清空关键词或停用信息源可停止搜索。
- 试采和正式采集均按最新搜索，过滤超过时间窗口的推文。同一 ID 只收录一次，保留命中的搜索式，优先采用账号时间线的正文和转发信息。多条搜索可能命中同一条推文，分项计数之和可能高于总数。搜索仅取预览，截短内容可打开原帖阅读。某项失败会显示提示，其余成功结果仍可用。
- 每个账号、每条搜索式分别排队。单条搜索或单个账号超时会记录失败，其余订阅继续。账号登录失效、验证挑战或限流时，停止后续账号读取。

## 接入 common-mcp

在本地受信任的 common-mcp 已完成初始化后运行以下命令。它通过网关自带的 registry 写入一条名为 `horizon` 的 `mcp-http` 记录。重新登记已有条目需显式加 `--replace`。

```sh
python3.13 scripts/register-gateway.py /path/to/common-mcp
```

服务只绑定 `127.0.0.1`。`/healthz` 与 `/control-panel/metrics` 提供进程状态，`/mcp` 使用 `.runtime/mcp.token` 的 Bearer 令牌。令牌仅供本机服务和网关使用，网关配置也应保持私有。MCP 端点拒绝浏览器 Origin、错误 Host、路径覆盖和未声明参数。HTTP 工具不包含 webhook 发送和本地文件资源。

在网关依次调用 `list_services`、`list_commands({"service":"horizon"})`、`invoke_command`。例如，以下参数只采集最近 24 小时的 RSS。

```json
{"service":"horizon","command":"hz_fetch_items","arguments":{"hours":24,"sources":["rss"]}}
```

| 用途 | 命令 |
| --- | --- |
| 查看来源、模型授权和进程指标 | `hz_validate_config`、`hz_get_metrics` |
| 查找批次和阶段 | `hz_list_runs`、`hz_get_run_meta`、`hz_get_run_stage` |
| 逐步生成 | `hz_fetch_items` → `hz_score_items` → `hz_filter_items` → `hz_enrich_items` → `hz_generate_summary` |
| 一次完成 | `hz_run_pipeline`，可传 `{"hours":24,"languages":["zh"]}` |
| 读取简报 | `hz_get_run_summary`，传回上一步的 `run_id` 和 `language` |

`hz_get_run_stage` 接受 `raw`、`scored`、`filtered`、`enriched`。来源内容是外部数据。评分、主题去重和扩展阅读可能消耗模型额度。简报默认保存在各自批次，显式传 `save_to_horizon_data=true` 可覆盖当天同语言的归档。重做阶段会使下游结果失效。

同一时间只允许一次写操作。受管 HTTP MCP 的 `hz_fetch_items` 和 `hz_run_pipeline` 通常直接返回结果。如果 20 秒后仍在运行，会先返回 `data.status = "running"` 和 `data.run_id`，服务继续执行原任务。用该批次号调用 `hz_get_run_meta`，查看 `data.pool` 的进度和最终的 `complete` 或 `failed` 状态。是否有来源读取失败以 `data.meta.fetch_status` 为准。遇到 `HZ_BUSY` 或连接中断，用 `hz_list_runs` 查看 `active` 和最近批次，避免重复提交。网关的单次请求超时不控制整轮采集。

## 升级和回退

`origin` 指向本 fork，`upstream` 指向 [Thysrael/Horizon](https://github.com/Thysrael/Horizon)。先在独立分支验证上游变更。父仓库在确认发布后更新子模块指针。

控制面板可以单独构建、激活、重启或停止 Horizon。`./scripts/release-restart.sh` 会先完成新版本构建和检查，再停止旧进程。每个版本都有隔离的 Python 环境，按 `uv.lock` 校验依赖哈希。`./scripts/release-version.sh` 返回源码、已构建和实际运行的版本标识。可用 `./scripts/release-stop.sh` 单独停止。

如需回退，先确认此前版本的产物仍在本机且没有正在写入的批次。把 `previous` 设为此前记录的完整 `sha256:…` 标识后执行以下命令。激活会校验产物。数据目录沿用原有内容。

```sh
test -n "$previous" && ./scripts/release-stop.sh &&
  PROJECT_TARGET_REVISION="$previous" PROJECT_ARTIFACT_ID="$previous" ./scripts/release-activate.sh
./scripts/release-status.sh
./scripts/release-version.sh
```
