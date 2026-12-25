# 南邮宿舍余电只读中继（Windows 私服版）

一个只依赖 Python 标准库的只读服务：通过学校微信页的会话 Cookie 查询宿舍剩余电费，缓存结果后向 QQ Agent 暴露一个带 Bearer 令牌的 JSON 接口。服务不依赖微信客户端常驻；它需要的只是有效的学校会话 Cookie。

## 接口

- `GET /health`：返回 `ok`、`cacheReady`、`cacheAgeSec`、`refreshIntervalSec`、`sessionExpired`、`lastError`。
- `POST /electricity/balance`：请求体可为 `{}`，需要 `Authorization: Bearer <config.json 里的 token>`。

多房间返回示例（省略旧版兼容字段）：

```json
{
  "rooms": [
    {"id": "room-1", "label": "示例房间 1", "remainingElectricity": "175.49", "unit": "元", "checkedAt": 1798032440},
    {"id": "room-2", "label": "示例房间 2", "remainingElectricity": "202.03", "unit": "元", "checkedAt": 1798032439}
  ],
  "checkedAt": 1798032440,
  "readAt": 1798032450,
  "cacheAgeSec": 10,
  "live": true,
  "stale": false,
  "sessionExpired": false
}
```

- `checkedAt`：学校数据实际刷新时间（Unix 秒）。
- `readAt`：本次读取缓存的时间。
- 后台刷新失败但仍有旧缓存时，返回 `live:false`、`stale:true`，并尽量标记 `sessionExpired`；旧缓存仍会返回，插件会以“目前读不到数据，以下为缓存数据：”开头。
- 没有缓存且会话过期时返回 HTTP 401；没有缓存且网络失败时返回 HTTP 502。

## 安装（Windows 私服）

1. 把整个 `server` 文件夹放到固定路径，例如 `C:\qq-agent-site\electric-balance-server`。**路径不要有空格，也不要放桌面同步目录。**
2. 确认 `config.json` 里有 `token`、`school.cookie` 和房间列表；`port` 为 `8787`。
3. 以管理员身份右键 `安装.bat`，或打开管理员 PowerShell：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
   ```
   脚本会先执行 `--check` 验证学校数据，再注册并启动开机任务 `NJUPT-Electric-Balance`（以 SYSTEM 运行）。
4. 查看本机 `http://127.0.0.1:8787/health`。公网通过自己的 FRP 映射访问，例如 `https://relay.example.com/health`。

安装脚本只管理电费中继和它自己的计划任务，不启动、停止或修改 FRP 客户端。

## 更新 Cookie

学校会话过期时，重新登录学校微信页，抓取新的 `JSESSIONID`，只替换 `config.json` 的 `school.cookie`，然后重新运行 `安装.bat`（或管理员 PowerShell 里重启任务）：

```powershell
Stop-ScheduledTask -TaskName NJUPT-Electric-Balance
Start-ScheduledTask -TaskName NJUPT-Electric-Balance
```

不要把 Cookie 发到聊天或公开仓库。服务无法凭空生成学校 Cookie；自动续期需要微信授权。

服务端会在每次成功查询后检查学校响应的 `Set-Cookie`：如果出现新的 `JSESSIONID`，会自动写回 `config.json`，不需要重启。失败或会话过期的响应里带的会话不会覆盖现有 Cookie。

## 停止 / 卸载

- 双击 `卸载.bat`，或运行 `uninstall.ps1`：会停止并删除 `NJUPT-Electric-Balance` 任务，只停止监听 8787 的中继进程；不会动 FRP、QQ Agent、UU 远程或其他程序。
- 想彻底删除：先卸载，再删除整个文件夹。

## 安全边界

- 只读，不提供充值、缴费、改房号功能。
- `config.json` 含学校 Cookie 和查询令牌，压缩包不要发到公开群；只通过私聊或可信渠道传给服务器管理员。
- 中继只监听 `127.0.0.1:8787`，公网入口应只暴露 `/health` 和需要令牌的查询接口；不要把 8787 直接裸露到公网。
- 如果令牌泄漏，修改 `config.json` 的 `token` 后重启服务，并同步更新 QQ Agent 技能设置。
