# astrbot_plugin_points（积分中心）

独立积分系统 AstrBot 插件：每日签到、积分查询、管理员调整，并提供可被任意插件调用的
**预留 / 结算（reserve / commit）** 积分接口与图形化「积分中心」页面。

> 本插件从 `astrbot_plugin_echo_cave` v1.4.2 拆分而来。升级回声洞前，
> 请先安装本插件并按「升级与数据迁移」一节操作。
> 回声洞 v2.1.x 起市场名为 `astrbot_plugin_echo_chamber`，数据目录改为
> `data/plugin_data/astrbot_plugin_echo_chamber`，首次启动会从旧目录
> `astrbot_plugin_echo_cave` 迁移；本插件的旧 users 迁移仍读取旧目录里的
> `echo_cave.json`。

## 功能

- `/签到`（`/打卡`）：每天一次，按配置奖励积分，自动累计连续签到天数；
- `/积分`（`/我的积分`）：总积分、可用积分、冻结积分与签到状态；
- `/积分增加|减少|设置`：管理员调整指定用户积分，受冻结预留保护；
- 对外 `points_api`：供其他插件查询、增减、预留、结算积分（API v2）；
  `add_points / reduce_points / set_points / checkin` 支持可选 `reason` / `actor`，
  `PointsPlugin.resolve_target_key(event, token)` 供同作者插件解析指令目标；
- 积分流水（`ledger.db`，SQLite）：记录每次变动的类型、原因、操作人与事后余额，
  每天自动清理过期流水，`/积分明细` 与面板均可查询；
- 「积分中心」页面：
  - 用户积分：按 QQ 号查询 / 浏览用户积分，直接对积分执行增加、减少、设置；
  - 回声洞管理：链接回声洞插件后，浏览与审批待审核投稿、管理已通过/已拒绝记录、
    直接添加无需审核的回声（需要回声洞 v2.2.0+）；
  - 收藏集抽卡管理：链接收藏集抽卡插件后，管理卡池（开放状态、价格、排序）、
    稀有度与权重（实时百分比）、藏品（缩略图、上传、目录导入）、按 QQ 的
    发放 / 回收 / 禁抽 / 清空（需要收藏集抽卡 v1.0.0+）；
  - 积分流水：按 QQ / 关键字 / 类型筛选，分页浏览；
  - 积分中心设置：签到奖励、积分上限、预留时长、时区，保存后立即生效；
  - 检测作者命中 `managed_authors` 的其他插件；
  - 逐个插件开关「链接」；
  - 在线读取 / 保存这些插件的配置（secret 字段永不回显）；
  - 查看预留记录、清理过期预留、手动释放。

> 面板概览有意不展示「全站总积分」——它对所有用户求和，没有运营决策价值；
> 单个用户的积分在「用户积分」标签页查询。

## 安装

1. 将本目录放到 AstrBot 的 `data/plugins/astrbot_plugin_points/`；
2. 在 WebUI 插件管理里启用；
3. 打开插件页面「积分中心」，或直接使用聊天指令。

依赖：AstrBot `>=4.30.0`（独立插件页面 / Web API）。仅使用 Python 标准库；
Windows 上建议安装 `tzdata` 以解析 IANA 时区。

## 指令

| 指令 | 权限 | 说明 |
| --- | --- | --- |
| `/签到`（`/打卡`） | 所有人 | 每日签到领取积分，同一自然日仅一次 |
| `/积分`（`/我的积分`） | 所有人 | 总积分 / 可用 / 冻结 / 签到状态 |
| `/积分增加 数量 [QQ号]` | 管理员 | 增加积分，超过上限截断 |
| `/积分减少 数量 [QQ号]` | 管理员 | 减少积分，只扣可用部分 |
| `/积分设置 数量 [QQ号]` | 管理员 | 设置总积分，不能低于冻结值 |
| `/积分明细 [页码]` | 所有人 | 查看自己的积分流水（每页 10 条） |

`[QQ号]` 留空表示自己，支持：

- `@昵称(123456)` / `123456` / `@123456`
- `[CQ:at,qq=123456]`
- `平台:号码`、`aiocqhttp:123456`

> v1.0.3 起修复了 @ 目标解析：旧版本可能把 `@昵称(QQ号)` 整体当成用户 ID，
> 生成 `aiocqhttp:昵称(QQ号)` 这类伪用户。升级后首次启动会自动把这些记录合并回
> `aiocqhttp:QQ号`（积分累加、预留记录改指向真实用户），无需手工改 `points.json`。

## 配置

| 配置项 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `checkin_points` | int | 10 | 每日签到积分 |
| `timezone` | string | 空 | 签到判定时区（IANA 名，如 `Asia/Shanghai`） |
| `max_points` | int | 1000000 | 单用户积分上限 |
| `reservation_ttl_seconds` | int | 600 | 预留过期秒数 |
| `ledger_keep_days` | int | 90 | 积分流水保留天数（1-365） |
| `ledger_keep_per_user` | int | 500 | 每人保留的流水条数上限 |
| `managed_authors` | list | `["zcz712"]` | 面板允许检测/链接的插件作者 |

## 数据

数据位于 `data/plugin_data/astrbot_plugin_points/`：

- `points.json`：用户积分与预留记录；
- `links.json`：插件链接状态。

不变式：

- `0 <= reserved <= points`；
- 预留状态只可能是 `held / committed / released / expired`；
- `committed / released / expired` 为终态，重复结算或释放不会重复扣款；
- `reservations` 只保留最近 500 条终态记录，`held` 永不清理；
- 写入使用临时文件 + `os.replace`，并 `fsync`；文件损坏会改名为 `*.broken-<时间戳>`。

## 对外积分 API（API v2）

其他插件通过插件注册表取得实例：

```python
meta = context.get_registered_star("astrbot_plugin_points")
api = meta.star_cls.points_api if meta and meta.star_cls else None
if api is not None:
    balance = await api.get_points("123456")
```

也可以：

```python
from astrbot_plugin_points.main import get_points_api

api = get_points_api(context)
```

常用方法：

```python
API_VERSION = 2

await api.get_points(user_id, platform="aiocqhttp")          # 总积分
await api.get_available_points(user_id)                       # 可用积分
await api.get_profile(user_id)                                # 完整档案
await api.add_points(user_id, 100)
await api.reduce_points(user_id, 30)
await api.set_points(user_id, 500)

await api.reserve_points(user_id, 30, request_id="order-1", reason="echo_submit")
await api.commit_reservation("order-1")
await api.release_reservation("order-1", reason="cancelled")
await api.get_reservation("order-1")
await api.is_linked("astrbot_plugin_echo_chamber")
```

> 平台前缀：裸 `user_id` 会拼上「默认平台」（取 QQ 适配器实例的 ID，可能是
> `default` 等，未识别时回退 `aiocqhttp`）；显式传 `platform` 或直接传
> 「平台:用户ID」完整键时不受默认值影响。第三方建议始终传完整键或显式 `platform`。

预留语义：

- `reserve_points` 冻结积分：`points` 不变，`reserved` 增加，`available` 减少；
- `commit_reservation` 真正扣分：`points -= amount`，`reserved -= amount`；
- `release_reservation` 归还冻结金额，不改变总积分；
- 同一个 `request_id` 重复 `reserve` 是幂等的，不会重复冻结；
- 超过 `expires_at` 的 `held` 预留会被后台任务（每 60 秒）或下一次 `reserve`
  惰性回收为 `expired`；
- 余额不足抛 `InsufficientPointsError`，预留不存在抛 `ReservationNotFoundError`，
  `request_id` 冲突抛 `ReservationConflictError`，其余参数/状态错误抛
  `PointsAPIError`。

## 积分中心页面

页面通过 AstrBot 独立插件页面 Bridge 调用本插件注册的 Web API：

| 方法 | 路由 | 作用 |
| --- | --- | --- |
| GET | `/astrbot_plugin_points/overview` | 概览统计（不含全站总积分） |
| GET | `/astrbot_plugin_points/users` | 用户积分列表（`q`/`page`/`page_size`） |
| POST | `/astrbot_plugin_points/users/adjust` | 调整用户积分（add/reduce/set） |
| GET | `/astrbot_plugin_points/plugins` | 检测到的插件与链接状态 |
| POST | `/astrbot_plugin_points/plugins/link` | 开关链接 |
| GET/POST | `/astrbot_plugin_points/plugins/<name>/config` | 读取 / 保存插件配置 |
| GET | `/astrbot_plugin_points/reservations` | 预留列表 |
| POST | `/astrbot_plugin_points/reservations/cleanup` | 清理过期预留 |
| POST | `/astrbot_plugin_points/reservations/<id>/release` | 手动释放预留 |
| GET | `/astrbot_plugin_points/echo/status` | 回声洞管理可用状态与计数 |
| GET | `/astrbot_plugin_points/echo/list` | 回声洞列表（`status`/`mode`/`q`/`page`） |
| POST | `/astrbot_plugin_points/echo/create` | 直接添加无需审核的回声 |
| POST | `/astrbot_plugin_points/echo/<echo_id>/review` | 审核回声（通过/拒绝/下架） |
| POST | `/astrbot_plugin_points/echo/<echo_id>/update` | 编辑回声（正文/方式/昵称/理由） |
| POST | `/astrbot_plugin_points/echo/<echo_id>/delete` | 移除回声 |

`echo/*` 接口是运行时可选能力的代理：面板通过插件注册表探测回声洞的
`echo_admin_api`（要求 `ADMIN_API_VERSION = 1`，即回声洞 v2.2.0+），
未安装 / 未启用 / 未链接时返回对应的错误码与原因；积分插件不导入回声洞代码。

用户积分调整（`users/adjust`）规则：

- 不带平台前缀的 `user_id` 按 QQ 号处理，落到 QQ 适配器实例的 ID（实例 ID 随部署
  而异，可能是 `default`；未识别到 QQ 适配器时回退 `aiocqhttp`），必须是纯数字
  （防止生成伪用户）；`平台:用户ID` 形式走 PointsAPI 校验；
- `add` 可为没有记录的新 QQ 自动建档；`reduce` / `set` 对没有记录的用户返回 400
  （`set 0` 视为无操作，直接返回零值档案，不建档）；
- 「减少」只扣可用积分（冻结部分不受影响）；「设置」不能低于冻结积分；
  超过 `max_points` 的部分会被截断并在返回的 `message` 里说明；
- 每次调整都会写审计日志（操作人、用户键、动作、前后值）。

安全约束：

- 页面在 WebUI 登录后打开，后端仍校验 `request.username`，未登录返回 401；
- 独立插件页面运行在 sandbox iframe 内，浏览器原生 `confirm` / `alert` / `prompt`
  会被静默拦截；所有二次确认（移除回声、释放预留、保存含 secret 的配置等）
  均使用页面内 `<dialog>` 弹窗实现；
- 只能操作 `managed_authors` 内的插件，且不能操作自己；
- 配置保存只接受该插件 `_conf_schema.json` 声明的 key，并按类型校验；
- `secret` 字段不回显原值，留空表示不修改；
- 插件名来自 `context.get_all_stars()`，不接受任意路径。

## 升级与数据迁移（从回声洞 v1.4.2）

1. **备份**整个 `data/plugin_data/` 与 `data/config/astrbot_plugin_echo_cave_config.json`；
2. 先安装并启动本插件。首次启动会从
   `data/plugin_data/astrbot_plugin_echo_cave/echo_cave.json` 读取 `users`，
   写入 `points.json`（旧文件保持只读，不改名）；
3. 在回声洞插件配置里重新填写 `require_points`（默认开启），并按需填写
   `timezone`；`checkin_points` 现在归本插件；
4. 再启动回声洞 v2（v2.1.x 起市场名为 `astrbot_plugin_echo_chamber`）。
   两边新文件都存在后，旧 `echo_cave.json` 会被自动改名为
   `echo_cave.json.migrated-<时间戳>` 归档。

说明：

- 旧用户的 `points / last_checkin / streak / total_checkin` 原样保留，`reserved` 补 0；
- 只装了其中一边时不会归档旧文件，避免另一边的数据丢失；
- 回滚前请备份 `plugin_data` 与 `data/config`；拆分后新增数据不会自动合并回旧文件。

## 测试

```bash
python tests/test_points.py -v
python tests/test_api.py -v
python tests/test_reservations.py -v
python tests/test_panel_api.py -v
```

测试使用 `tests/stub_astrbot.py` 提供的 AstrBot 模块桩，不依赖 AstrBot 本体。

## License

MIT
