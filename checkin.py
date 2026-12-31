#!/usr/bin/env python3
"""信闸（mail.redcao.com）控制台每日自动签到。

原理：不调用信闸 MCP 工具、不消耗 MCP 调用额度；直接复用本机 Edge 浏览器里
已登录的信闸控制台会话，通过 Windows UI Automation 在控制台页面读取签到状态、
点「签到领 N 次」，并校验结果（出现「今日已签到 / 已领取 N 次」）。
若登录已失效，脚本会返回退出码 2 并在日志里提示，需要用户在 Edge 里重新登录一次。

用法：
    python checkin.py            # 执行签到（今日已签过会直接跳过）
    python checkin.py --dry-run  # 只看状态，不点击
    python checkin.py --verbose  # 输出调试日志
"""
from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import uiautomation as auto

BASE_DIR = Path(__file__).resolve().parent
LOG_DIR = BASE_DIR / "logs"
LOG_FILE = LOG_DIR / "checkin.log"
DASHBOARD_URL = "https://mail.redcao.com/dashboard"

# 失败工单（留给 WorkBuddy / 人工排查）：logs/tickets/ticket-<时间>/ 下写 ticket.json、
# checkin_tail.log、README.md；logs/latest_ticket.json 指向最近一次尚未恢复的失败，
# 成功签到后会删除该指针，因此「latest_ticket.json 存在」即代表有未解决失败。
TICKET_DIR = LOG_DIR / "tickets"
LATEST_TICKET_FILE = LOG_DIR / "latest_ticket.json"
LAST_SUCCESS_FILE = LOG_DIR / "last_success.json"
MAX_TICKETS_KEPT = 20

# 页面可识别的状态文案
TEXT_SIGNED = ("今日已签到", "已领取")
TEXT_CHECKIN_BTN = ("签到领",)
TEXT_LOGIN = ("登录 / 注册", "获取验证码", "使用密码登录")
TEXT_READY = ("额度余额", "邮箱数量", "总览邮箱")

DEFAULT_WAIT_SEC = 25
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_LOGIN_REQUIRED = 2

EXIT_HINTS = {
    EXIT_LOGIN_REQUIRED: "信闸控制台登录已失效：需要用户在 Edge 里重新登录一次后再补跑签到",
    EXIT_ERROR: "页面异常或未找到签到按钮（可能改版/加载失败/Edge 未启动）",
}

# 运行期上下文：供失败工单记录最近一条日志、失败阶段与现场快照
_LAST_LOG = {"level": "", "message": "", "stage": "", "context": {}}


def _set_stage(stage: str, **context):
    _LAST_LOG["stage"] = stage
    if context:
        _LAST_LOG["context"].update(context)


class _LastLogHandler(logging.Handler):
    """记录最近一条日志消息（用于工单 reason），不阻塞日志输出。"""

    def emit(self, record):
        try:
            _LAST_LOG["level"] = record.levelname
            _LAST_LOG["message"] = record.getMessage()
        except Exception:
            pass


def _now() -> datetime:
    return datetime.now().astimezone()


def _read_log_tail(max_lines: int = 80) -> str:
    try:
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
        return "\n".join(lines[-max_lines:])
    except Exception:
        return ""


def _prune_tickets():
    try:
        dirs = sorted(p for p in TICKET_DIR.glob("ticket-*") if p.is_dir())
        for old in dirs[:-MAX_TICKETS_KEPT]:
            shutil.rmtree(old, ignore_errors=True)
    except Exception:
        pass


def record_failure(exit_code: int, reason: str = "", context: dict | None = None, stage: str = "") -> Path | None:
    """写失败工单并更新 latest_ticket.json（供 WorkBuddy 自动排查调整）。"""
    try:
        now = _now()
        tdir = TICKET_DIR / f"ticket-{now.strftime('%Y%m%d-%H%M%S')}"
        tdir.mkdir(parents=True, exist_ok=True)
        tail = _read_log_tail()
        (tdir / "checkin_tail.log").write_text(tail, encoding="utf-8")
        ctx = dict(_LAST_LOG.get("context") or {})
        if context:
            ctx.update(context)
        ticket = {
            "created_at": now.isoformat(timespec="seconds"),
            "exit_code": exit_code,
            "needs_user": exit_code == EXIT_LOGIN_REQUIRED,
            "reason": reason or EXIT_HINTS.get(exit_code, "未知错误"),
            "hint": EXIT_HINTS.get(exit_code, ""),
            "stage": stage or _LAST_LOG.get("stage", ""),
            "context": ctx,
            "project_dir": str(BASE_DIR),
            "script": str(BASE_DIR / "checkin.py"),
            "log_file": str(LOG_FILE),
            "tail_file": str(tdir / "checkin_tail.log"),
            "rerun": f'"{BASE_DIR / ".venv" / "Scripts" / "python.exe"}" "{BASE_DIR / "checkin.py"}" --verbose',
        }
        payload = json.dumps(ticket, ensure_ascii=False, indent=2)
        (tdir / "ticket.json").write_text(payload, encoding="utf-8")
        (tdir / "README.md").write_text(
            "# 信闸签到失败工单\n\n"
            f"- 时间：{ticket['created_at']}\n"
            f"- 退出码：{exit_code}（{'需要用户重新登录' if ticket['needs_user'] else '脚本可自愈'}）\n"
            f"- 阶段：{ticket['stage']}\n"
            f"- 原因：{ticket['reason']}\n"
            f"- 提示：{ticket['hint']}\n\n"
            "## 复跑命令\n\n```powershell\n" + ticket["rerun"] + "\n```\n\n"
            "## 日志末尾（完整见 checkin_tail.log）\n\n```\n" + tail + "\n```\n",
            encoding="utf-8",
        )
        LATEST_TICKET_FILE.write_text(payload, encoding="utf-8")
        _prune_tickets()
        return tdir
    except Exception:
        try:
            logging.getLogger("redcao-checkin").exception("写失败工单时出错")
        except Exception:
            pass
        return None


def record_success(note: str = ""):
    """记录一次成功；清除未解决失败指针，方便 WorkBuddy 判断。"""
    try:
        data = {
            "status": "ok",
            "ended_at": _now().isoformat(timespec="seconds"),
            "note": note,
        }
        LAST_SUCCESS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            if LATEST_TICKET_FILE.exists():
                LATEST_TICKET_FILE.unlink()
        except Exception:
            pass
    except Exception:
        try:
            logging.getLogger("redcao-checkin").exception("写成功记录时出错")
        except Exception:
            pass



def setup_logging(verbose: bool) -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("redcao-checkin")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)
    if sys.stdout is not None and getattr(sys.stdout, "isatty", lambda: False)():
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    logger.addHandler(_LastLogHandler())
    return logger


def find_edge_exe() -> str | None:
    candidates = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return shutil.which("msedge")


def iter_top_windows():
    root = auto.GetRootControl()
    try:
        children = root.GetChildren()
    except Exception:
        return
    for win in children:
        try:
            if win.ControlTypeName == "WindowControl":
                yield win
        except Exception:
            continue


def is_edge_window(win) -> bool:
    try:
        name = win.Name or ""
        cls = win.ClassName or ""
    except Exception:
        return False
    if "Microsoft\u200b Edge" in name or "Microsoft Edge" in name:
        return True
    if "信闸" in name or "redcao" in name.lower():
        return True
    return cls == "Chrome_WidgetWin_1" and "Edge" in name


def edge_windows():
    return [w for w in iter_top_windows() if is_edge_window(w)]


def walk_controls(root, max_depth: int = 28, limit: int = 5000):
    """广度优先遍历控件树，产出 (控件, 深度)。异常控件直接跳过。"""
    queue = [(root, 0)]
    seen = 0
    while queue and seen < limit:
        ctrl, depth = queue.pop(0)
        seen += 1
        yield ctrl, depth
        if depth >= max_depth:
            continue
        try:
            for child in ctrl.GetChildren():
                queue.append((child, depth + 1))
        except Exception:
            continue


def control_name(ctrl) -> str:
    try:
        return (ctrl.Name or "").strip()
    except Exception:
        return ""


def list_tabs(win):
    tabs = []
    for ctrl, _depth in walk_controls(win, max_depth=14, limit=4500):
        try:
            if ctrl.ControlTypeName == "TabItemControl":
                tabs.append(ctrl)
        except Exception:
            continue
    return tabs


def is_tab_selected(tab) -> bool | None:
    try:
        return bool(tab.GetSelectionItemPattern().IsSelected)
    except Exception:
        return None


def select_tab(tab) -> bool:
    try:
        tab.GetSelectionItemPattern().Select()
        return True
    except Exception:
        pass
    try:
        tab.Click()
        return True
    except Exception:
        return False


def find_dashboard_tab():
    """在所有 Edge 窗口里找已打开的信闸控制台标签页。返回 (窗口, 标签页) 或 (None, None)。

    优先匹配标题含「控制台」的信闸标签页（避免误把「调用记录 · 信闸」当成控制台首页），
    没有时再退而匹配任意信闸/redcao 标签页。
    """
    fallback = (None, None)
    for win in edge_windows():
        tabs = list_tabs(win)
        for tab in tabs:
            name = control_name(tab)
            low = name.lower()
            if "信闸" not in name and "redcao" not in low:
                continue
            if "控制台" in name:
                return win, tab
            if fallback == (None, None):
                fallback = (win, tab)
    return fallback


def goto_dashboard_via_sidebar(win, logger: logging.Logger) -> bool:
    """在信闸站内（如「调用记录」页）点击左侧「控制台」链接回到首页。"""
    for ctrl, _depth in walk_controls(win):
        try:
            if ctrl.ControlTypeName == "HyperlinkControl" and control_name(ctrl) == "控制台":
                ctrl.GetInvokePattern().Invoke()
                logger.info("已点击侧栏「控制台」链接返回控制台首页")
                return True
        except Exception:
            continue
    return False


def wait_for_dashboard_tab(timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        win, tab = find_dashboard_tab()
        if win is not None:
            return win, tab
        time.sleep(0.6)
    return None, None


def scan_dashboard(win):
    """扫描当前页面，返回 dict: signed / button / login / ready（可能多个状态同时存在）。"""
    result = {"signed": False, "button": None, "login": False, "ready": False}
    for ctrl, _depth in walk_controls(win):
        name = control_name(ctrl)
        if not name:
            continue
        if any(k in name for k in TEXT_SIGNED):
            result["signed"] = True
        if any(k in name for k in TEXT_LOGIN):
            result["login"] = True
        if any(k in name for k in TEXT_READY):
            result["ready"] = True
        if any(k in name for k in TEXT_CHECKIN_BTN):
            if result["button"] is None:
                result["button"] = ctrl
            elif _has_invoke(result["button"]) is False and _has_invoke(ctrl):
                result["button"] = ctrl
    return result


def _has_invoke(ctrl) -> bool:
    try:
        ctrl.GetInvokePattern()
        return True
    except Exception:
        return False


def find_reload_button(win):
    for ctrl, depth in walk_controls(win, max_depth=9, limit=800):
        if depth > 8:
            continue
        try:
            if ctrl.ControlTypeName == "ButtonControl" and control_name(ctrl) in (
                "刷新", "重新加载", "Refresh", "Reload"
            ):
                return ctrl
        except Exception:
            continue
    return None


def reload_page(win, logger: logging.Logger) -> bool:
    btn = find_reload_button(win)
    if btn is None:
        logger.debug("未找到 Edge 刷新按钮，跳过刷新")
        return False
    try:
        btn.GetInvokePattern().Invoke()
        logger.debug("已触发页面刷新")
        return True
    except Exception as exc:
        logger.debug("刷新失败: %s", exc)
        return False


def click_checkin(button, win, logger: logging.Logger) -> bool:
    """点击「签到领 N 次」：优先 UIA Invoke（可后台执行），退化为坐标点击。"""
    ctrl = button
    for level in range(6):
        if ctrl is None:
            break
        try:
            ctrl.GetInvokePattern().Invoke()
            logger.info("已通过 UIA Invoke 点击签到按钮（层级 %d）", level)
            return True
        except Exception:
            try:
                ctrl = ctrl.GetParentControl()
            except Exception:
                break
    # 兜底：模拟鼠标点击控件中心（会移动一次鼠标）
    try:
        logger.info("UIA Invoke 不可用，改为坐标点击签到按钮")
        button.Click(simulateMove=True)
        return True
    except Exception as exc:
        logger.error("点击签到按钮失败: %s", exc)
        return False


def wait_for_state(win, timeout: float, want_signed: bool = False):
    deadline = time.time() + timeout
    state = scan_dashboard(win)
    while time.time() < deadline:
        state = scan_dashboard(win)
        if want_signed and state["signed"]:
            return state
        if not want_signed and (state["signed"] or state["button"] is not None or state["login"]):
            return state
        time.sleep(0.5)
    return state


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="信闸控制台每日自动签到（复用 Edge 登录态，不消耗 MCP 额度）")
    parser.add_argument("--dry-run", action="store_true", help="只检查状态，不点击签到")
    parser.add_argument("--no-reload", action="store_true", help="不刷新页面（默认刷新以获取最新签到状态）")
    parser.add_argument("--wait", type=int, default=DEFAULT_WAIT_SEC, help="打开页面/等待加载的最长秒数")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    args = parser.parse_args(argv)

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

    logger = setup_logging(args.verbose)
    auto.SetGlobalSearchTimeout(1)
    _LAST_LOG.update({"level": "", "message": "", "stage": "start", "context": {}})
    logger.info("==== 开始信闸每日签到 ====")
    _set_stage("locate_tab", edge_titles=[control_name(w)[:60] for w in edge_windows()])

    # 1) 找已有控制台标签页；没有就打开
    win, tab = find_dashboard_tab()
    created_tab = False
    prev_selected_tab = None
    if win is not None and tab is not None:
        logger.info("找到已打开的信闸控制台标签页")
        tabs = list_tabs(win)
        for t in tabs:
            if is_tab_selected(t):
                prev_selected_tab = t
                break
        if is_tab_selected(tab) is False:
            select_tab(tab)
            time.sleep(0.5)
    else:
        edge_exe = find_edge_exe()
        if not edge_exe:
            _set_stage("edge_missing")
            logger.error("未找到 Microsoft Edge，无法复用登录态")
            return EXIT_ERROR
        logger.info("未找到控制台标签页，打开 Edge：%s", DASHBOARD_URL)
        # 记录新开标签页前当前选中的标签，结束后恢复
        for w in edge_windows():
            for t in list_tabs(w):
                if is_tab_selected(t):
                    prev_selected_tab = t
        subprocess.Popen([edge_exe, DASHBOARD_URL])
        created_tab = True
        win, tab = wait_for_dashboard_tab(args.wait)
        if win is None:
            _set_stage("wait_tab_timeout")
            logger.error("等待信闸控制台标签页超时（%ss）", args.wait)
            return EXIT_ERROR

    # 2) 刷新拿到当天状态（新开的标签页本身是刚加载的，不必刷新）
    if not args.no_reload and not created_tab:
        if reload_page(win, logger):
            time.sleep(2.0)

    # 3) 等页面内容就绪并判定状态
    state = wait_for_state(win, timeout=max(8, args.wait), want_signed=False)
    _set_stage("inspect_page", page=_page_snapshot(state))
    if not state["ready"] and not state["signed"] and state["button"] is None and not state["login"]:
        # 当前可能是站内其它页面（如「调用记录」）：点侧栏「控制台」回到首页再判定
        if goto_dashboard_via_sidebar(win, logger):
            time.sleep(2.0)
            state = wait_for_state(win, timeout=max(8, args.wait), want_signed=False)
            _set_stage("inspect_page", page=_page_snapshot(state))
    if state["login"] and not state["signed"] and state["button"] is None:
        _set_stage("login_required", page=_page_snapshot(state))
        logger.error("信闸控制台登录已失效：请在 Edge 里打开 %s 重新登录一次", DASHBOARD_URL)
        return EXIT_LOGIN_REQUIRED

    if state["signed"] and state["button"] is None:
        logger.info("今日已签到，无需操作")
        _restore_tab(prev_selected_tab, tab, created_tab, logger)
        return EXIT_OK

    if state["button"] is None:
        _set_stage("button_missing", page=_page_snapshot(state))
        logger.error("未找到「签到领 N 次」按钮（页面可能改版或未加载完成）")
        return EXIT_ERROR

    btn_name = control_name(state["button"])
    if args.dry_run:
        logger.info("dry-run：发现签到按钮「%s」，不执行点击", btn_name)
        _restore_tab(prev_selected_tab, tab, created_tab, logger)
        return EXIT_OK

    # 4) 点击签到并校验
    if not click_checkin(state["button"], win, logger):
        _set_stage("click_failed", page=_page_snapshot(state))
        return EXIT_ERROR
    after = wait_for_state(win, timeout=10, want_signed=True)
    if after["signed"]:
        logger.info("签到成功：页面显示今日已签到 / 已领取")
        _restore_tab(prev_selected_tab, tab, created_tab, logger)
        return EXIT_OK
    _set_stage("verify_not_signed", page=_page_snapshot(after))
    logger.error("点击后未检测到「今日已签到」，请人工检查页面")
    return EXIT_ERROR


def _page_snapshot(state: dict) -> dict:
    """把扫描结果整理成可写入工单的现场摘要（不含控件对象）。"""
    btn = state.get("button")
    return {
        "signed": bool(state.get("signed")),
        "login": bool(state.get("login")),
        "ready": bool(state.get("ready")),
        "button": control_name(btn) if btn is not None else None,
    }


def _restore_chess_window_foreground(logger: logging.Logger) -> None:
    """签到用 Edge 会把浏览器拉到前台盖住桌面上的 JJ 象棋，导致挂机对局超时被判负。
    无论签到成功失败，结束后把「JJ象棋」窗口抬回非置顶窗口最上层（不关闭/最小化浏览器）。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def _cb(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(256)
                user32.GetWindowTextW(hwnd, buf, 256)
                if buf.value == "JJ象棋":
                    found.append(hwnd)
            return True

        user32.EnumWindows(_cb, 0)
        for hwnd in found:
            flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
            user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
        if found:
            logger.info("已把 JJ 象棋窗口恢复到前台可见，避免遮挡导致挂机超时")
    except Exception as exc:
        logger.debug("恢复 JJ 窗口前台失败: %s", exc)


def run_and_record(argv=None) -> int:
    """执行签到并落盘结果：成功写 last_success.json 并清失败指针；失败写工单给 WorkBuddy 排查。"""
    logger = logging.getLogger("redcao-checkin")
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        if "--dry-run" in args_list:
            return main(argv)
        try:
            code = main(argv)
        except Exception as exc:
            logger.exception("未捕获异常: %s", exc)
            record_failure(EXIT_ERROR, f"未捕获异常: {exc!r}", stage="exception")
            return EXIT_ERROR
        if code == EXIT_OK:
            record_success(_LAST_LOG.get("message") or "")
        else:
            record_failure(code, _LAST_LOG.get("message") or "")
        return code
    finally:
        _restore_chess_window_foreground(logger)


def _restore_tab(prev_selected_tab, dashboard_tab, created_tab: bool, logger: logging.Logger):
    """恢复用户原本选中的标签页（若脚本新建了标签页则保留该标签页供下次复用）。"""
    if prev_selected_tab is None or dashboard_tab is None:
        return
    try:
        if is_tab_selected(prev_selected_tab) is False:
            select_tab(prev_selected_tab)
    except Exception as exc:
        logger.debug("恢复标签页失败: %s", exc)


if __name__ == "__main__":
    sys.exit(run_and_record())
