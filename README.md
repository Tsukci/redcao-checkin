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

## 失败工单与自愈

每次运行（非 `--dry-run`）都会落盘结果，供 WorkBuddy 每日自动检查并修复：

| 文件 | 含义 |
|---|---|
| `logs/last_success.json` | 最近一次成功的签到（`status: ok` + `ended_at` + `note`） |
| `logs/latest_ticket.json` | **存在即代表有未解决的失败**；成功后会删除 |
| `logs/tickets/ticket-<时间>/` | 失败工单：`ticket.json`（退出码/阶段/原因/现场摘要/复跑命令）、`checkin_tail.log`、`README.md` |

- 失败时脚本写工单并保留 `latest_ticket.json`；每日 00:20 的 WorkBuddy 自动化「信闸每日签到失败自愈」会读取工单：页面/脚本类问题自行定位修复、复跑并推送本仓库；若退出码为 2（Edge 里信闸登录失效，需要手机验证码）则只提醒用户重新登录。
- 工单只保留最近 20 个，自动清理旧目录；不含账号、手机号、Cookie 或令牌。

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

## 排障记录

### 2027-01-02：标签页存在但扫描不到页面内容（exit 1 / button_missing）

- 现象：00:05 计划任务找到「控制台 · 信闸」标签页、也触发了刷新，但 25s 内页面快照全为 false（`signed/login/ready/button` 均无），报「未找到签到按钮」；手动把该标签切到前台后页面可正常识别，说明不是改版也不是登录失效。
- 原因：Edge 开了约 28 个标签（垂直标签栏），后台的信闸标签页虽能被 UIA 枚举和 `Select()`，但切过去后页面内容在 UIA 树里读不到（后台标签挂起/切换未完全生效），旧代码只切一次且不校验，直接判失败。
- 修复（`checkin.py`）：
  - 新增 `find_dashboard_tabs()` / `activate_tab()` / `wait_tab_selected()`：候选标签页按「标题含控制台 > 当前已选中」排序，切换后轮询校验 `IsSelected`，必要时退化为无移动点击。
  - 不再对标签调用 `ScrollItemPattern.ScrollIntoView()`：垂直/多标签列表是虚拟化的，滚动会让 UIA 标签代理错位（实测反而切到别的标签）。
  - 不发送全局键盘（象棋助手会抢前台，按键可能落到别的窗口）。
  - 页面无任何内容时先重试刷新一次，仍无内容则 `open_dashboard_tab()` 新开一个控制台标签页并等待其被激活后再扫描（自愈兜底）。
  - 工单上下文新增 `active_tab`（当前激活标签标题），便于事后定位是切换失败还是页面问题。
- 验证：修复后 `--verbose` 复跑两次均成功（一次走「重试刷新」自愈，一次直接成功），`last_success.json` 更新、`latest_ticket.json` 清除。
