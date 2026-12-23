# 南邮宿舍余电查询（QQ Agent 0.5.1）

启用技能后，在配置的 QQ 群发送 `/电费`，QQ Agent 向你的只读查询服务请求当前宿舍余额并回复。技能也提供无参数工具 `njupt-electric-balance__query`，仅允许从同一指定群调用。查询不充值、不缴费、不修改房间数据。

## 两部分

- `electric-balance-plugin/`：QQ Agent 技能，负责群聊权限、`/电费` 指令和结果格式化。
- `electric-balance-server/`：只读中继服务，保存学校会话 Cookie 和房间标识，向学校接口查询后返回 JSON。建议部署在你的私人服务器上。

## 启用与使用

1. 在私人服务器运行 `electric-balance-server/server.py`，并让它通过 HTTPS 对外提供 `/electricity/balance`。`config.json` 里填写学校会话 Cookie、一个或多个房间标识和查询令牌。服务端不需要微信客户端常驻，但需要有效的学校会话 Cookie；失效后需重新登录学校页面并替换 Cookie。
2. 将 `electric-balance-plugin/` 安装到 QQ Agent，打开「技能 → 南邮宿舍余电查询」，手动启用。按宿主提示授权 `net.outbound` 和 `qq.send`。
3. 在技能设置填写授权 QQ 群号、查询服务地址、查询令牌和低余额告警阈值（默认 15 元）。服务端已预设房间时，校区/楼栋/楼层/房间号可以留空。本仓库不预填服务地址、令牌或群号；它们都应在安装后自行配置。
4. 在该群发送 `/电费`（不要附带房间号）。其他群和私聊不会查电费。多房间时按 `rooms` 逐行回复，并附上刷新时间、读取时间。
5. 低余额告警由 QQ Agent 技能每 5 分钟检查一次：某房间首次低于阈值时向授权群发一次提醒，回到阈值以上后恢复；之后再次跌破会重新提醒。告警同样带刷新/读取时间；如果读到的是缓存，会先写明“目前读不到数据”。

## 数据源合同

- 请求：`POST` JSON，`Authorization: Bearer <token>`；插件只发送技能设置里非空的校区/楼栋/楼层/房间号，服务端预设房间时可为 `{}`。
- 成功响应：单房间可用旧格式 `{"remainingElectricity":"203.17","unit":"元"}`；多房间使用 `{"rooms":[{"id":"room-1","label":"示例房间 1","remainingElectricity":"175.49","unit":"元"}, ...],"checkedAt":时间戳,"readAt":时间戳,"live":true,"stale":false,"sessionExpired":false}`，回复会逐行列出。`unit` 为 `元` 时回复电费；为 `度` 或 `kWh` 时回复电量。
- 时间语义：`checkedAt` 是学校数据实际刷新时间，`readAt` 是中继本次读取缓存的时间。回复会显示 `刷新时间：...` 和 `读取时间：...`。
- 读不到实时数据时：服务端在仍有缓存的情况下返回 `live:false, stale:true`（会话过期时 `sessionExpired:true`），插件回复以 `目前读不到数据，以下为缓存数据：` 开头，再列出缓存余额和时间；没有任何缓存或网络失败时，回复以 `目前读不到数据：` 开头，不会用示例值顶替。
- 也兼容学校原始 `errmsg`，例如 `当前房间余额为203.17元,订单状态为[未缴费]`。
- 未配置、失败或响应不符时不会用示例数据顶替。不在群里发送原始响应、令牌或 Cookie。

## 会话过期

学校接口依赖微信登录后的 `JSESSIONID`。中继服务默认每 20 秒轮询一次并缓存结果；持续轮询可能延长空闲会话寿命，但无法保证永久有效。若学校判定过期，`/health` 的 `sessionExpired` 为 `true`，查询接口仍会尽可能返回上次缓存并标记 `stale`；没有任何缓存时返回 HTTP 401 和 `学校会话已过期，请重新授权`。重新登录学校页面，把新的 `Cookie` 填入 `electric-balance-server/config.json` 的 `school.cookie` 并重启服务。不要把 Cookie 发到聊天里。自动从微信重新取 Cookie 需要微信客户端授权，不能靠服务器凭空生成。

## 离线自检

在 QQ Agent 安装包的 `resources/app` 目录执行：

```text
node scripts/extension-dev.mjs check <本目录>
```

`check` 只做静态检查，不会连接学校服务或发送真实 QQ 消息。安装后的实际查询需要有效的数据源，群聊发送需要 QQ Agent 已连接机器人账号。
