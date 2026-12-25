# 南邮宿舍余电查询

南京邮电大学宿舍电费/余电查询，包含：

- **服务端**：只依赖 Python 标准库的只读中继，保存学校会话 Cookie、查询学校接口、缓存结果，并按 token 暴露 JSON；成功响应里若带有新的 `JSESSIONID`，会自动写回 `config.json`。
- **QQ Agent 技能**：在指定 QQ 群响应 `/电费`，按房间逐行回复余额、刷新时间和读取时间，低余额时提醒。
- **自动更新 Cookie（Windows 可选）**：通过电脑微信页面抓取新的 `JSESSIONID`，调用服务端管理接口更新。

> 本仓库不包含任何真实 Cookie、服务令牌、宿舍房间、QQ 群号、私人 FRP 地址或抓包日志。学校查询网页地址保留，用于说明数据来源。

## 目录

```text
server/   Windows 只读中继、示例配置和安装脚本
plugin/   QQ Agent 技能源码
capture/  可选的 Windows 电脑微信抓 Cookie 脚本
```

## 快速开始

1. **部署服务端**：把 `server/` 复制到 Windows 机器的固定目录，将 `config.example.json` 复制为 `config.json`，填写 token、学校 `school.cookie`、房间列表等。详见 [server/README.md](server/README.md)。
2. **启动并验证**：运行 `python server.py --config config.json --check`，再启动服务，访问 `http://127.0.0.1:8787/health`。
3. **装技能**：把 `plugin/` 安装到 QQ Agent 0.5.1，在技能设置里填写授权群号、查询地址、查询 token 和低余额阈值（默认 15 元），启用技能。详见 [plugin/README.md](plugin/README.md)。
4. **使用**：在授权群发送 `/电费`，或让机器人调用 `njupt-electric-balance__query`。其他群和私聊不会查询。

## 安全约定

- 只读：不充值、不缴费、不修改房间数据。
- `config.json`、`skill.json` 里的真实 token、Cookie、群号不要提交到 Git；仓库的 `.gitignore` 已经忽略常见敏感文件，但不要依赖它代替人工检查。
- 公网只暴露 HTTPS；不要把中继端口直接裸奔到公网。若使用 HTTP 隧道的测试环境，请自担明文风险，并优先改成 HTTPS。
- 学校接口依赖微信登录后的会话 Cookie，可能随时过期。服务端的 `refreshIntervalSec` 轮询能延长活跃会话；学校成功响应里若返回新的 `JSESSIONID`，会自动写回 `config.json`。但会话彻底过期后仍需要人工重新抓取 Cookie，自动续期不能保证永久有效。

## 许可

本项目采用 MIT 许可证，详见 [LICENSE](LICENSE)。
