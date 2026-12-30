# redcao-checkin

信闸（mail.redcao.com）控制台每日自动签到的小脚本。

- **不消耗信闸 MCP 调用额度**：脚本不调用任何 MCP 工具，只复用本机 **Microsoft Edge** 里已登录的信闸控制台会话。
- 通过 Windows UI Automation 读取控制台页面：今日未签到就点击「签到领 N 次」，再校验出现「今日已签到 / 已领取 N 次」。
- 每天北京时间 0 点刷新额度；脚本由 Windows 任务计划程序每天 00:05 自动运行（错过会在下次可用时补跑）。
- 只在需要时打开一个控制台标签页，操作完会切回用户原本的标签页；已签到时会直接跳过。

## 环境

- Windows 10/11
- Microsoft Edge（已登录信闸控制台：<https://mail.redcao.com/dashboard>）
- Python 3.10+（开发时使用 `D:\Projects\redcao-checkin\.venv`）

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## 使用

```powershell
# 执行签到（今日已签过会自动跳过）
.\.venv\Scripts\python.exe checkin.py

# 只看状态，不点击
.\.venv\Scripts\python.exe checkin.py --dry-run

# 调试输出
.\.venv\Scripts\python.exe checkin.py --verbose
```

退出码：

| 退出码 | 含义 |
|---|---|
| `0` | 已签到 / 今日已签过 / dry-run 找到签到按钮 |
| `1` | 未找到按钮或页面异常（可能改版/加载失败） |
| `2` | Edge 中信闸登录已失效，需要人工打开控制台重新登录一次 |

日志：`logs/checkin.log`。

## 每天自动运行（Windows 任务计划）

用 `register_task.ps1` 注册（默认每天 00:05，错过会在下次可用时补跑）：

```powershell
powershell -ExecutionPolicy Bypass -File .\register_task.ps1
```

卸载：

```powershell
Unregister-ScheduledTask -TaskName "RedcaoDailyCheckin" -Confirm:$false
```

## 说明

- 脚本依赖 Edge 里的登录 Cookie；Cookie 过期后需要先在 Edge 打开 <https://mail.redcao.com/dashboard> 重新登录，脚本会以退出码 2 提示。
- 仅模拟在控制台点一次「签到领 N 次」，不绑定邮箱、不做发送、不读写邮件。
- 仓库不包含任何账号、手机号、Cookie 或密钥。
