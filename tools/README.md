# tools/ · 常备小工具

都是**手动跑**的，不进交付包（`lib/pack_manifest.service_files()` 只扫根目录与 `lib/`，
`tools/` 不在清单里），也不进 `tests/gate.py` 的 ruff 棘轮。

| 工具 | 什么时候用 |
|---|---|
| `pkg_audit.py` | 打包前 / 手工同步交付包后：核对包内代码和仓库逐字节一致；`--apply` 直接同步并清 `__pycache__` |
| `dead_scan.py` | 想清死代码时：列出「全库只出现一次」的模块级符号；`--apply` 按 AST 删，反复扫到收敛 |
| `scrub_chat_rows.py` | 实测/注入弹幕之后：从 `chat_log.jsonl` 删掉测试观众的行（自动备份；不动 `events.jsonl`） |

## 约定

- 路径全部走参数或环境变量，**代码里不写死盘符**（`tests/test_green_defaults.py` 会拦）：
  - 交付包：`--pkg <目录>` 或 `PYMSS_PKG`
  - 数据目录：`--data <目录>` 或 `PYMSS_DATA`
  - 插件目录（dead_scan 用）：`PYMSS_PLUGIN`，不给就只扫仓库
- 都默认**只读**，要动手必须显式 `--apply`；
- 版本戳不用单独跑：`build_portable.py` 打包时会写；手工改包后重打整包即可。

## 典型用法

```powershell
# 打包前体检 + 同步（先看差异，再同步）
python tools/pkg_audit.py --pkg "D:\大肥鱼直播控制台"
python tools/pkg_audit.py --pkg "D:\大肥鱼直播控制台" --apply

# 清死代码（先看候选，再删；删完它会自己重扫到收敛）
python tools/dead_scan.py
python tools/dead_scan.py --apply

# 实测收尾：删掉测试观众在对话记录里的行
python tools/scrub_chat_rows.py --names 链路测试员,点歌测试员 --data "D:\大肥鱼直播控制台\data" --apply
```

## 注意

`dead_scan --apply` 会按「全库出现次数」判断，**动态引用（getattr / 字符串注册）它看不见**。
这次就误删过 `lib/emotes.py` 的 `TOKEN`（表里按字符串拼的），所以：
删完必须跑 `tests/gate.py`，并对 `lib/` 里的表驱动常量保持怀疑，别一把梭。
