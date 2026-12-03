# 直播中台（douyin-live）

抖音 / B站 直播间的本地中台：收弹幕与互动消息、点歌与播放队列、流式语音、音量管理、屏幕识别，
再通过 AstrBot 的直播适配器接大模型。只跑在本机，端口 8897 同时提供 HTTP 和 WebSocket。

详细部署（依赖清单、端口、插件安装、验收项）见 [部署指南](docs/部署指南.md)。

## 下载

发布包在 [Releases](https://github.com/void-HaoNan/douyin-live-hub/releases)。

GitHub 单个附件上限 2 GiB，所以主包拆成两个文件：

| 文件 | 用途 | 必须？ |
|---|---|---|
| `live-console-<版本>-base.zip` | 程序本体，解压到英文短路径 | **必须** |
| `dsh-pet-characters-<版本>.zip` | 解压到 `<运行目录>\_vendor\dsh-pet\`，得到 `characters\` | 要桌宠形象就下 |
| `update-<版本>.zip` | 老用户增量升级，不动 `data/` | 老用户可选 |
| `astrbot_plugin_douyin_live-<版本>.zip` | AstrBot 直播插件 | 用 AstrBot 就要 |

> 桌宠角色包是 25,000 多个 webp 素材，约 1.4 GB；不解压也能启动桌宠，只是没有角色形象。

## 截图

| 控制台 + 直播采集界面 | 对话与桌宠 |
|---|---|
| ![控制台与直播采集界面](docs/images/screenshot-01.png) | ![对话与桌宠](docs/images/screenshot-02.png) |

## 做什么

- **弹幕与互动**：抖音用 DouyinLiveWebFetcher 直连，B站用 bilibili-api-python 的实时弹幕模块；
  弹幕、进场、关注、礼物、上舰、醒目留言都转成统一事件，写进 `data/events.jsonl` 后再由中台广播。
- **采集独立**：B站/抖音采集各自是独立进程（`bili_capture.py` / `douyin_capture.py`，单实例 + pid 文件），
  中台重启不影响采集；中台从断点续读，适配器连上后补播 120 秒内的事件。
- **点歌与播放**：网易云接口取歌；原曲点播不扣唱歌次数，翻唱按设置冻结次数。主播/控制台、付费翻唱、普通点歌、背景歌单分层排序，同级按提交时间并加等待补偿，礼物价格不再无限加权。
- **语音**：GPT-SoVITS 流式合成，边合成边播；说话时把音乐压低，说完淡回来。
- **音量**：滑杆值是唯一基准，按首歌响度归一化后再乘压低系数；只改 ffplay 进程，不动系统音量。
- **屏幕识别**：常驻截屏由开关控制，关掉之后连按需看一眼也不许截；识别结果只在开关打开时进对话。
- **控制台**：`控制台.py` 只做展示和操作，所有开关都落日志（`data/console.log`），成功失败都记；
  每个开关动完会**读回真实状态**再写状态栏（文件 / `/health` / `/screen/vision` / `/ambient`），对不上会直说“没生效”。
- **礼物计价**：B站 推送里的价格是金瓜子，统一换算成电池（100 金瓜子 = 1 电池，10 电池 = 1 元），
  人气票 = 1 电池、小心心 = 1、辣条 = 100、舰长 = 1980；见 `lib/gift_unit.py`。
- **更新器**：`python update.py check` 看有没有新版本，`python update.py apply --remote` 只换代码不动数据，
  覆盖前把旧文件备份到 `backups/update-时间戳/`（更新源可指向任意可访问的 release 或 git 远端）。

## 端口与进程

| 服务 | 端口 | 说明 |
|---|---|---|
| 直播中台 | 8897 | HTTP + 弹幕 WebSocket（`/ws`），`/tts/stream` 做流式语音转发 |
| 本地嵌入 | 8899 | 给 AstrBot 记忆检索用的 OpenAI 兼容 `/v1/embeddings` |
| 语音合成 | 9880 | GPT-SoVITS |
| 翻唱中间层 | 3333 | 分离、变调、混音，自己拉 RVC |
| RVC WebUI | 7897 | 变声推理 |
| 网易云接口 | 3003 | 搜索、直链、歌词 |
| AstrBot | 6185 | 机器人本体 |

中台由 `hub_supervisor.ps1` 守着：进程退出会把退出码打出来，并在同一个窗口里重启，日志不会随窗口消失。
守护循环自己带单实例互斥量（`pymss_hub_supervisor`），第二个实例直接退出；
中台秒退且 `/health` 正常时按“已有健康实例”处理，等 30 秒再看；真崩才指数退避 3→6→12→24→48→60 秒。
`watchdog.py` 重启中台前会先看守护循环在不在：在就只杀中台本体交给它拉起，不再新开窗口。

## 模块一览

仓库根目录就是运行目录，一个文件一件事；想找什么先看这张表。

### 入口与采集

| 文件 | 作用 |
|---|---|
| `hub.py` | 中台入口：HTTP + WebSocket（8897）、事件广播、`/tts/stream` 语音转发、麦克风与屏幕状态 |
| `bili_capture.py` | B站采集独立进程：单实例 + pid 文件，只把事件写进 `data/events.jsonl` |
| `douyin_capture.py` | 抖音采集独立进程：同上 |
| `bili_source.py` | B站弹幕实现：bilibili-api-python 的 LiveDanmaku，读 `data/bilibili_cookie.json` |
| `capture_ws.py` | 抖音弹幕实现：DouyinLiveWebFetcher 直连，不开浏览器 |
| `start_services.py` | 一键启动：在同一个 Windows Terminal 窗口里按标签拉起全套服务 |
| `watchdog.py` | 守护：每 20 秒查 `/health`，掉线自动拉起；中台只杀本体交给守护循环 |

缓存与采集状态：

- 设置 → 回复与模型 → 缓存清理：分别清理普通歌曲（`data/songs`、`data/songs_netease`、`data/songs_plugin`）
  和翻唱缓存（`data/songs_chorus`）。播放或准备翻唱时拒绝删除，并显示实际文件数与释放空间。
- 抖音 Cookie 保存在 `data/douyin_cookie.json`，启动时沿用，不重复上传；旧 `ttwid` 不重复注入，
  每次连接重新获取。压缩与未压缩数据帧都支持，断开会清空旧对象并重建。
- 设置里的“已连接 / 连接中 / 重连中 / 连接异常 / 未采集”读真实握手状态，不再只看 PID。
- 媒体身份使用“平台＋真实歌曲 ID”；无 ID 时使用隔离的 `unresolved` 键，不能覆盖正式缓存。
  翻唱预处理按 `queue_item_id` 区分，封面与歌词请求只接受当前任务，切歌后的旧回包直接丢弃。

### 播放与点歌

| 文件 | 作用 |
|---|---|
| `queue_svc.py` | 点歌队列：一次唱一首、翻唱预渲染、播放、音量、压低（duck）、响度归一化 |
| `resolver.py` | 点歌音源解析：先搜再挑，能下的才下载成本地文件 |
| `song_bridge.py` | 异步下歌桥：调用翻唱插件公开的搜索/下载能力，不改插件源码 |
| `media_watch.py` | 读网易云客户端窗口标题/播放状态，取封面与歌词（2026-11-12 起不再监听 8895） |
| `ambient.py` | 背景歌单：没人点歌时自动接着放选好的网易云歌单 |
| `playmode.py` | 播放方式唯一实现：随机不连续重复 / 顺序播完停止 / 循环重复当前曲 |
| `loudness.py` | 响度归一化：EBU R128 分析，播放时按分贝增益对齐 |
| `matcher.py` | 文本识别算法层：Aho-Corasick 短语 + RapidFuzz 模糊 + 拼音兜底 |

### 互动与数据

| 文件 | 作用 |
|---|---|
| `affinity.py` | 好感度：UID 档案，进场与互动事实和分数分离；事件快照供欢迎与提示使用 |
| `privilege.py` | 点歌优先级：舰长/提督/星守护/粉丝团各加多少分 |
| `lib/gift_unit.py` | 礼物计价唯一入口：金瓜子 → 电池（100 金瓜子 = 1 电池，10 电池 = 1 元） |
| `lib/billing.py` | 记账：按会话号统计 token 与花费，能分直播 / QQ |
| `lib/policy.py` | 共享策略：气泡优先级、按字数算时长 |
| `config.py` | 统一配置：环境变量 > `data/config.json` > 默认值 |
| `logger.py` | 统一日志：分级、带时间、彩色控制台、文件滚动 |
| `backup.py` | 数据备份：控制台退出时自动备一次（24 小时限流，时间戳在 `data/backup_last.json`），也可手动 `python backup.py`；每种文件留 30 份 |

### 语音与视觉

「电脑声音」只想听游戏声、不听直播音乐时，装一块虚拟声卡（推荐 VB-CABLE）把游戏声单独路由过去，
设置里填设备名即可。选型与授权（能否随包分发）以声卡厂商条款为准。

| 文件 | 作用 |
|---|---|
| `mic_listen.py` | 麦克风监听：默认豆包流式边说话边识别（服务端断句），也可回退 VAD 切句 + 整段识别；默认只聊天不当命令 |
| `asr_doubao_stream.py` | 豆包大模型流式识别客户端：aiohttp WebSocket + 二进制帧，`utterances[].definite` 即一句说完 |
| `desktop_listen.py` | 电脑声音（WASAPI 回环），和麦克风分开两路，绝不混 |
| `tts_launch.py` | 统一语音合成启动：Windows Terminal 里带标题、带日志的标签 |
| `lib/tts_text.py` | 送 9880 之前的文本过滤：日文整句跳过、其它念不出的字剔除、剔空回 400（2026-11-12） |
| `embed_server.py` | 本地嵌入服务：给 AstrBot 记忆插件提供 OpenAI 兼容 `/v1/embeddings`（8899） |
| `screen_vision.py` | 低频截屏 + 画面变化检测 + 视觉模型描述，结果写 `data/screen_vision.json`；开关判断也在这里 |
| `live_context.py` | 现场汇总：最近弹幕 / 主播最后一句 / 屏幕 / 电脑声音合成一份，管窗口、去重、长度预算和相关性（模型判，规则兜底） |

### 界面

| 文件 | 作用 |
|---|---|
| `控制台.py` | 直播控制台：播放器、服务状态、桌宠/直播设置、两路对话预览；开关状态读回真实值 |
| `对话面板.py` | 对话记录组件：控制台内嵌 ChatLogView，独立悬浮窗 ChatWindow |
| `player_float.py` | 播放器悬浮版：封面、歌名、双语歌词、进度、排队，可拖边缘缩放 |
| `live_overlay.py` | 直播采集界面：给 OBS / 直播伴侣抓的全屏窗口（**手动** `python live_overlay.py` 启动，控制台没有入口） |
| `uia_helper.py` | 网易云界面小工具：state / playpause / next / prev（`media_watch` 按需拉起的子进程） |
| `fonts.py` | 界面字体：阿里巴巴普惠体，随项目放在 `assets/fonts` |

「启动直播」每次都会弹勾选：抖音直播伴侣 / B站直播姬 / OBS / @全体成员（默认全选）。勾了 @全体，
写 `data/live_notice.json` 时才带 `atall: true`，QQ 插件据此决定要不要 @全体；不勾就是纯文本。

### 测试与工具

| 文件 | 作用 |
|---|---|
| `tests/smoke.py` | 十项冒烟：端口、点歌、播放、进度、音量、封面歌词都用真实接口验（**会真的点歌并 skip，直播时别跑**） |
| `tests/gate.py` | 提交门槛：ruff 棘轮 + 全部单测 + 可选界面检查，一条命令给结论（见下） |
| `update.py` | 更新器：`check` 先问 GitHub，404 自动退回 git 比对；`apply --remote|--git|--zip` 换代码（不动 data/），覆盖前备份 |

### 提交门槛

```powershell
python -X utf8 tests/gate.py            # ruff 棘轮 + 33 个单测（约 25 秒）
python -X utf8 tests/gate.py --shots    # 外加界面检查：窗口 844x1024、画面不是全黑，截图存 tests/shots/
python -X utf8 tests/gate.py --smoke    # 外加冒烟（会真的点歌并 skip，直播时别加）
```

- `ruff` 是**棘轮**：基线在 `tests/ruff_baseline.json`，只允许变少；新代码多出一条就不过。
- 依赖中台（8897）的测试，中台没起自动跳过并说明。
- 偶发抽风的测试自动重试一次；仍然失败会打印最后三行并把完整输出写到 `tests/logs/`。

## 提交约定

仓库里的文件历史就是 GitHub 上每个文件后面那句说明，所以提交信息按下面来，别写「多平台弹幕、点歌、语音与音量链路」这种一句话概括全部。

- 一条提交只做一件事，信息用 `类型(范围): 做了什么`：
  - `feat(hub): 采集拆成独立进程` / `fix(gift): 礼物按电池计价` / `docs(readme): 补齐模块说明`
  - 常见类型：`feat` 新功能、`fix` 修 bug、`docs` 只改文档、`refactor` 不改行为、`chore` 杂项
- 标题不超过 50 字，正文写清「为什么改、现场是什么、怎么验证的」；
- 改了一个模块就在范围里写清（`hub` / `bili` / `gift` / `console` / `guard` / `tts` / `plugin`），
  这样文件列表里一眼能看出最近动的是哪块。

## 配置与数据

运行数据都在 `data/`，不进仓库：

- `config.json`：直播源模式、房间号、OBS 连接
- `bilibili_cookie.json`：B站登录态（SESSDATA 等），只有本机
- `events.jsonl` 汇总结论事件（平台靠 `source` 字段区分，不再按平台存镜像）
- `player_volume.json`、`voice_volume.json`
- `settings.json`：**开关和数值的唯一来源**（只存改动项；schema 在 `lib/settings.py`）
- `live_state.db`：礼物事件、可用次数、冻结、结算、释放与迁移记录的统一账本；插件不再另写 `gift_credits.json`
- `features.json`：功能开关的覆盖项（schema 在 `lib/features.py`，只写改过的）
- `usage.db`：用量记账库（明细 `usage_records` + 日汇总 `usage_daily`）
- `prices.json`：模型价目表（元/百万 token，高峰/平峰两档，改完即生效）
- `legacy_20261105/`：旧版单开关 JSON 的归档（`reply_mode` / `mic_enable` / `desktop_enable` /
  `screen_vision_enabled` / `commentary_on` / `mic_reply_all`）。现在没有任何进程读写它们，
  只是留个回滚用的现场快照，确认没问题后可以整个删掉。

### 记账（用量）

`billing_svc.py` 每 5 秒把 AstrBot 的 `provider_stats`（只读）按自增 id 增量搬进 `data/usage.db`，
算钱和汇总在 `lib/usage.py`。功能开关是 `features.usage.service`，关掉就不采集。

| 接口 | 说明 |
|---|---|
| `GET /usage/summary?range=today\|7d\|30d` | 总数 + 按来源/渠道/模型拆分 + 余额观测 |
| `GET /usage/last?limit=1` | 最近几笔明细 |
| `GET /usage/balance` | 官方余额 + 观测消费 / 充值 |
| `POST /usage/report` | 直连模型自己上报：`{model,tok_in,tok_cached,tok_out,channel,source_id}`，`source_id` 重复只记一次 |

约定：`(source, source_id)` 唯一，采集和上报都可以重试；`channel` 分 `live` / `qq` / `other`；
价目表 `data/prices.json` 可热更新，新模型加一行就行，没登记的模型按 `default` 算。
改了价格想让历史账跟着重算：`python -m lib.usage --recalc`（明细按新价重算 + 重建日汇总）。

**两个口径别混**（参考 [DeepSeek-Balance-Whale-Widget](https://github.com/MeteorNOX/DeepSeek-Balance-Whale-Widget) 的做法）：

- `cost` / 「今日花费」：本机按价目表 + token 估算，覆盖所有走这台机器的调用；
- `balance.observed_*`：「官方口径」，每 60 秒查一次 `api.deepseek.com/user/balance`，
  余额**下降**算消费、**上升**算充值/赠金（分开记，充值不冲抵消费）。官方接口只给快照不给流水，
  所以同一刷新间隔里充值又消费的那点差没法拆开——这和参考实现的限制一样。

控制台显示：标题栏右侧「余额 ¥x.xx」（低于 `billing.warn_below` 变红），
底栏右侧「今日 ¥x.xx」（超过 `billing.budget_today` 变红）；悬停能看到分项、观测差额和充值累计。
两个阈值都在「设置 → 记账」，0 表示关闭。

**气泡也只认中台**：适配器插件的记账改成 `lib/billing.HttpLedger`，每次回复结束时读
`/usage/last`（按 id 游标只取新增）和 `/usage/summary`（今日合计 + 余额），
不再自己扫 `provider_stats` 按旧价目表算钱——否则价目表一改，状态栏和气泡就是两个数。
中台不可用时不出气泡，不退回自己算。

保留策略：明细 90 天或最多 2 万条、日汇总 365 天，超期的先写进 `data/usage_archive.jsonl` 再删。

### 现场汇总（`GET /context/live`）

四条输入（弹幕、主播语音、屏幕、电脑声音）原来各自往对话里塞，没有统一口径：同一条弹幕会因为
屏幕描述刷新被重复带上，「主播在说话」也没人管。现在由中台合成一份，插件只读这一份：

| 输入 | 窗口 | 来源 |
|---|---|---|
| 弹幕 | 最近 180 秒，最多 8 条 | `hub.tail_events` 每读一行就喂进 `live_context.feed()`（**不另起读文件的线程**） |
| 主播最后一句 | 15 秒内算「正在说话」 | 同一条流里 `type=mic` 的记录 |
| 屏幕 | 30 秒内且判相关 | `screen_vision.snapshot()` |
| 电脑声音 | 25 秒内且判相关 | `desktop_listen.STATE` |

- **去重**：同一条消息按「类型 + 昵称 + 正文」算 id，120 秒内只算一次——中台重启补播、重连重放都不会让同一句话回两遍。
- **相关性**：交给模型判（用户 2026-11-10 指定），但**不在回复链路上等模型**——构建时先给规则结论
  （`sources` 标 `rule`），同时把这一组丢给后台线程问模型，回来就换成 `model` 结论供下一次用；
  没 key / 超时就一直是 rule，不会卡住也不会没答案。
- **摘要长度** 320 字封顶；`view=live`（观众会话）摘要不含弹幕（AstrBot 历史里已有），
  `view=mic`（主播会话）摘要带弹幕。
- **降优先级**：主播 15 秒内说过话时，弹幕条目 `priority=low`，插件据此让 2.5 秒再回（上限 4 秒）。
- 插件侧 `live_context_client.py` 统一取数、缓存 3 秒；中台没升级（404）时返回 `None`，插件退回
  `/screen` + `/desktop` 两个老接口，行为不变。

```json
{"ok": true, "mic_active": false,
 "items": [{"id": "chat:观众甲:5f3a", "kind": "danmaku", "who": "观众甲",
            "text": "这个怎么打", "age": 3.2, "fresh": true, "priority": "normal"}],
 "summary": "弹幕：观众甲：这个怎么打；屏幕上：…",
 "budget": {"chars": 32, "limit": 320},
 "sources": {"screen": "model", "desktop": "rule-no"}, "dropped": ["desktop:rule 判不相关"]}
```

验证：`tests/test_live_context.py`（窗口/去重/优先级/模型结论优先）、
`tests/test_hub_context_wire.py`（真跑 tail_events 证明接线还在）、
`tests/test_plugin_live_ctx.py`（真连 8897 调插件方法，中台没起就跳过）。

### 语音直连工具

主播说话走直连模型（不经过 AstrBot，为了快）。带工具意图的句子（点歌/查歌/游戏状态/联网）
改走「直连工具」一轮：模型先决定调不调工具，工具由中台提供，执行完再流式出话；
这一轮没走通（没 key、请求失败、模型没给内容）才交回 AstrBot。普通闲聊还是原来的单轮流式。

| 工具 | 实现 | 说明 |
|---|---|---|
| ~~`dian_ge`~~ | 已删（2026-11-09） | 模型自己点歌，这条工具整条下线；点歌改走主播语音/控制台 → `/song/request` |
| `song_info` | hub `GET /tools/song` | 网易云搜索，返回歌名 + 原唱 |
| `game_status` | hub `GET /tools/game` | 星露谷当前状态（季节/时间/天气/金币/体力）翻成中文 |
| `web_search` | hub `GET /tools/web` | DuckDuckGo lite 抓结果，TLS 抖动会重试一次 |

开关在「设置 → 语音直连」：`voice.direct`（总开关）、`voice.direct_tools`（允许工具）、
`voice.direct_web`（允许联网）、`voice.direct_context`（带多少条上下文）、`llm.model`（直连模型）。

**模型统一用 `deepseek-flash`**：这台机器的 key，`GET /v1/models` 只返回
`deepseek-flash` 和 `deepseek-v4-pro`；历史上那个旧模型名是官方兼容别名、实际也由
flash 服务，现已从配置、价目表、账本、插件里全部去掉。要更强的模型把 `llm.model`
改成 `deepseek-v4-pro`。

直连每次调用都会 `POST /usage/report` 记进账本（`source=direct`），
金额按 API **实际返回的模型名**算。
判断工具意图前要先剥掉 mic 那层包装（「（昵称刚说）…不要点歌、暂停或切歌…」），否则每句话都会被当成工具意图。

### 设置只有一个来源

开关和数值统一走 `lib/settings.py`：

- 读：`settings.get(key)`；写：`settings.set(key, value)` —— 只落 `data/settings.json`；
- 中台、屏幕识别、控制台、AstrBot 适配器插件**全部读同一份注册表**，不再有第二个文件；
- `import_legacy()` 只在新机器/旧备份里第一次启动、注册表还没有这个键时，把老文件的值搬进来一次；
  它只读不写，老文件不存在也不影响运行；
- 加一个新开关只需要三步：`SCHEMA` 加一条 → 界面读 `describe()` 生成控件 → 消费方读 `settings.get()`。

旧版是每个开关一个 JSON、每个进程各读各的，改一处漏一处就变成假开关（按钮变了、实际没生效）。
2026-11-05 收口完成：所有读点迁到注册表，旧文件停写并归档在 `data/legacy_20261105/`。

## 打包与分发

```powershell
python -X utf8 build_portable.py             # 产物：<仓库同级>\dist-portable\大肥鱼直播控制台
python -X utf8 build_portable.py --prune-qt  # 顺便裁 PySide6（只在依赖变了时做）
```

产物约 **2.9 GB / 38000+ 文件**，整包拷走就能跑，目标机不用装 Python：

| 目录 | 内容 |
|---|---|
| `runtime/` | 自带 Python 3.12 + site-packages（`python312._pth` 含 `..`，所以包内代码优先） |
| 根目录 `*.py` + `lib/` | 业务代码，明文，改完关掉重开就生效（故意不塞进 exe） |
| `_deps/` `_vendor/` `models/` | ffmpeg/ffprobe、网易云接口、抖音采集、桌宠、silero VAD |
| `data/` | 运行数据；**打包时被清空**，只留 `emotes.json` |

三条约定，改打包前先看：

1. **放什么是算出来的**：`lib/pack_manifest.py` 从根目录所有 `.py` 出发做 import 闭包，
   构建工具除外全进包（旧的手写清单在 `build.py` 里，已经删掉，别再写第二份）。
2. **路径统一走 `lib/apppaths.py`**：`app_dir()` 可写目录、`res_dir()` 只读资源。
3. **打包算「发布」**：脚本会 `rmtree` 目标目录，先把旧产物改名留档；跑之前要用户点头。

## 跑起来

```powershell
# 中台（带守护）
powershell -ExecutionPolicy Bypass -File hub_supervisor.ps1

# 冒烟
python -X utf8 tests\smoke.py
```

服务窗口统一用 Windows Terminal 标签，标题就是「名字+端口」；控制台的「重启服务」也走同一条路径。

## 依赖

Python 3.12，主要第三方：aiohttp、websockets、brotli、numpy、PySide6、
DouyinLiveWebFetcher（本机 `_vendor`）、bilibili-api-python、pycryptodomex。

## 前置依赖

这套中台只负责直播间这一侧，要真正跑起来还需要自备下面这些外部程序（都不随仓库分发）：

| 依赖 | 用途 | 默认端口 |
|---|---|---|
| [AstrBot](https://github.com/AstrBotDevs/AstrBot) 4.29+ | 人格、模型、插件宿主 | 6186 |
| [astrbot-plugin-douyin-live](https://github.com/void-HaoNan/astrbot-plugin-douyin-live) | 把中台事件接进 AstrBot | — |
| GPT-SoVITS（api_v2） | 语音合成 | 9880 |
| chorus-mw + RVC 整合包 | 翻唱与变声 | 3333 / 7897 |
| SnowLuma | QQ 侧支撑 | 5099 |
| 网易云 API（NeteaseCloudMusicApi） | 取歌、封面、歌词 | 3003 |
| ffmpeg | 播放与音频处理 | — |

## 快速开始

```powershell
py -3 -m pip install -r requirements.txt
py -3 -X utf8 hub.py          # 中台，8897
py -3 -X utf8 控制台.py        # 控制台
```

首次运行会生成 `data/`；密钥、Cookie、登录态都放在 `data/` 和 AstrBot 的插件设置里，
**不要提交进仓库**（`.gitignore` 已经挡住）。

## 许可证

MIT，见 [LICENSE](LICENSE)。
