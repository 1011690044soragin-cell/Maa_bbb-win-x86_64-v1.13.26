"""Desktop QTE observer, F9 sampler and explicit opt-in PC auto battle."""

import ctypes
import json
import re
import sys
import time
from contextlib import contextmanager
from ctypes import wintypes
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from maa.custom_action import CustomAction

from agent.custom.utils.CucumberQteHotkey import F9Queue
from agent.custom.utils.CucumberQteOverlay import QteScoreOverlay
from agent.custom.utils.CucumberQteSnapshot import LOG_NAME, append_log, probe_slots, save_sample, validate_nodes


ROOT = Path(__file__).resolve().parents[3]
STOCK_NODE = "超限空间战斗-不切人-乱打战斗逻辑-战中"
STOCK_KEYS = (84, 81, 69, 70, 74)  # Existing Windows Abyss action, unchanged.
SLOT_KEYS = {1: ("小黄瓜测试-按1", (49,)), 2: ("小黄瓜测试-按2", (50,))}
GAME_TITLE = re.compile(r"崩坏3|Honkai Impact 3|崩壊3rd", re.IGNORECASE)
VK_F10 = 0x79
INTERVAL = 0.1
STOP_POLL = 0.02
STATUS_LIMIT = 64 * 1024
FRAME_BUDGET = 0.5


@lru_cache(maxsize=1)
def _win32_queries():
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short
    user32.IsWindow.argtypes = (wintypes.HWND,)
    user32.IsWindow.restype = wintypes.BOOL
    for function in (user32.GetClassNameW, user32.GetWindowTextW):
        function.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        function.restype = ctypes.c_int
    return user32


class SampleError(RuntimeError):
    pass


class CucumberQteBattle(CustomAction):
    @staticmethod
    def _log(message):
        print(f"小黄瓜测试：{message}", flush=True)

    @staticmethod
    def _mode(argv):
        raw = getattr(argv, "custom_action_param", None)
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = None
        mode = raw.get("mode") if isinstance(raw, dict) else None
        return mode if mode in ("sample_once", "auto_battle", "switch_only", "monitor_scores") else "observe"

    @staticmethod
    def _key_down(key):
        if sys.platform != "win32":
            return None
        try:
            # Only the high bit is current state. Do not depend on the shared
            # "pressed since last query" low bit or install a keyboard hook.
            return bool(_win32_queries().GetAsyncKeyState(key) & 0x8000)
        except (OSError, AttributeError):
            return None

    @staticmethod
    def _f10_down():
        return CucumberQteBattle._key_down(VK_F10)

    @staticmethod
    def _sample_dir():
        return ROOT / "debug" / "cucumber-qte-samples"

    @staticmethod
    def _sample_hotkeys():
        return F9Queue()

    @contextmanager
    def _sample_session(self, context, controller, hwnd, stopped, log):
        root = self._sample_dir()
        try:
            root.mkdir(parents=True, exist_ok=True)
            with (root / LOG_NAME).open("a", encoding="utf-8"):
                pass
        except OSError as exc:
            raise SampleError("无法写入 F9 采样日志") from exc

        keys = self._sample_hotkeys()
        try:
            keys.start()
        except OSError as exc:
            raise SampleError(f"无法注册 F9 采样：{exc}") from exc
        session = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
        count = 0

        def entry(pressed):
            nonlocal count
            count += 1
            return {"id": f"{session}_{count:04d}", "number": count,
                    "pressed_at": pressed.isoformat(timespec="milliseconds")}

        def poll(on_sample=None, on_live=None):
            # One capture and one recognition pass for both the F9 file and
            # the ordinary action decision in an input-enabled mode.
            if stopped():
                return False
            pressed = keys.pop()
            if pressed is None:
                if keys.error is not None:
                    raise SampleError(f"F9 快捷键监听失败：{keys.error}")
                return False
            record = entry(pressed)
            unsafe_window = False
            try:
                if self._game_window(controller) != hwnd:
                    unsafe_window = True
                    raise ValueError("原游戏窗口已失效或发生变化")
                frame = self._capture(controller, time.monotonic() + FRAME_BUDGET, stopped)
                captured_at = datetime.now().astimezone()
                if stopped():
                    record.update(status="cancelled", reason="采样期间任务停止")
                elif frame is None:
                    record.update(status="failed", reason="截图失败或超时")
                elif self._game_window(controller) != hwnd:
                    unsafe_window = True
                    raise ValueError("截图期间游戏窗口发生变化")
                else:
                    observed = probe_slots(context, frame, stopped) if on_live is not None else None
                    if observed is not None and not stopped():
                        on_live(observed)
                    saved = None
                    if not stopped():
                        saved = save_sample(context, frame, root, record["id"], captured_at,
                                            stopped, observed=observed)
                    if saved is None:
                        record.update(status="cancelled", reason="识别或保存期间任务停止")
                    else:
                        record.update(saved, status="saved")
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as exc:
                record.update(status="failed", reason=str(exc))
            try:
                append_log(root, record)
            except (OSError, ValueError, TypeError) as exc:
                raise SampleError(f"无法写入 {LOG_NAME}：{type(exc).__name__}") from exc
            if record["status"] == "saved":
                log(f"F9 采样第 {count} 条已保存：{record['id']}")
                if on_sample is not None:
                    on_sample(record["slots"])
            else:
                log(f"F9 采样第 {count} 条：{record['reason']}")
            if unsafe_window:
                raise SampleError("采样发现原窗口已变化")
            return True

        log(f"F9 采样已就绪：按 F9 保存双槽截图和分数，F10 或界面停止")
        try:
            yield poll
        finally:
            keys.close()
            while (pressed := keys.pop()) is not None:
                record = entry(pressed)
                record.update(status="cancelled", reason="任务已停止，未执行排队的截图")
                try:
                    append_log(root, record)
                except (OSError, ValueError, TypeError) as exc:
                    log(f"无法记录已取消的采样：{type(exc).__name__}")
                    break

    @staticmethod
    def _game_window(controller):
        """Return a verified, connected Honkai Win32 window handle or None."""
        if sys.platform != "win32":
            return None
        try:
            info = controller.info
            if not controller.connected or info.get("type", "").casefold() != "win32":
                return None
            raw = info.get("hwnd")
            hwnd = int(raw, 0) if isinstance(raw, str) else raw
            if type(hwnd) is not int or hwnd <= 0:
                return None
            user32 = _win32_queries()
            name, title = ctypes.create_unicode_buffer(128), ctypes.create_unicode_buffer(512)
            if (not user32.IsWindow(hwnd) or not user32.GetClassNameW(hwnd, name, len(name))
                    or not user32.GetWindowTextW(hwnd, title, len(title))
                    or name.value != "UnityWndClass" or not GAME_TITLE.search(title.value)):
                return None
            return hwnd
        except Exception:
            return None

    @staticmethod
    def _image_root():
        installed = ROOT / "resource" / "resource_win32" / "image"
        return installed if installed.parent.is_dir() else ROOT / "assets" / "resource" / "resource_win32" / "image"

    @staticmethod
    def _capture(controller, deadline, stopped):
        if stopped() or time.monotonic() >= deadline:
            return None
        try:
            job = controller.post_screencap()
            while not stopped():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if job.done:
                    return job.get() if job.succeeded else None
                time.sleep(min(STOP_POLL, remaining))
        except Exception:
            pass
        return None

    @staticmethod
    def _keys_match(context, node_name, expected):
        try:
            node = context.get_node_data(node_name)
            if (not node.get("enabled", True) or node.get("repeat", 1) != 1
                    or node.get("pre_delay", 0) != 0 or node.get("post_delay", 0) != 0):
                return False
            action = node["action"]
            keys = action["param"]["key"]
            if type(keys) is int:
                keys = [keys]
            return (action["type"] == "ClickKey" and isinstance(keys, list)
                    and all(type(key) is int for key in keys) and tuple(keys) == expected)
        except (AttributeError, KeyError, TypeError, RuntimeError, OSError):
            return False

    def _issue(self, context, controller, hwnd, node, keys, stopped):
        # Only validate the destination and exact action before dispatch.
        # run_action does not rerun the node's recognition or follow next.
        if (stopped() or not self._keys_match(context, node, keys)
                or self._game_window(controller) != hwnd or stopped()):
            return None
        try:
            result = context.run_action(node)
            return bool(result and result.success)
        except Exception:
            return False

    @staticmethod
    def _pause(deadline, stopped):
        while not stopped():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(STOP_POLL, remaining))

    @staticmethod
    def _new_status():
        if sys.platform != "win32":
            return None
        try:
            path = ROOT / "debug" / "cucumber-qte-status.txt"
            path.parent.mkdir(exist_ok=True)
            path.write_text("小黄瓜测试｜本次诊断（不含截图或窗口信息）\n", encoding="utf-8")
            return path
        except OSError:
            return None

    def _wait_for_manual_stop(self, stopped, finish):
        while not stopped():
            time.sleep(STOP_POLL)
        return finish()

    def _run_auto(self, context, controller, hwnd, stopped, finish, log, sample, overlay, *, switch_only=False):
        expected = list(SLOT_KEYS.values())
        if not switch_only:
            expected.insert(0, (STOCK_NODE, STOCK_KEYS))
        for node, keys in expected:
            if not self._keys_match(context, node, keys):
                log(f"按键节点不是预期配置：{node}；未发送按键，等待 F10 或界面停止")
                return self._wait_for_manual_stop(stopped, finish)

        last_cues = None
        send_failed = False
        title = "QTE 只切人（直接测试）" if switch_only else "QTE 自动战斗（直接测试）"
        log(f"开始 {title}：单槽每帧命中即切，无战中 HUD 或冷却检查；F9 采样，F10 退出")

        def decide(slots):
            nonlocal last_cues, send_failed
            overlay.refresh(slots)
            if stopped():
                return
            cues = tuple(slot["cue"] for slot in slots)
            if cues != last_cues:
                log(f"槽1={cues[0]} 槽2={cues[1]}")
                last_cues = cues

            ready = [i for i, slot in enumerate(slots) if slot["ready"]["hit"] is True]
            if ready:
                def priority(i):
                    score = slots[i]["ready"]["best_score"]
                    return (-1.0 if score is None else score, -i)
                target = max(ready, key=priority)
                node, keys = SLOT_KEYS[target + 1]
            elif not switch_only and any(cue == "NO_HIT" for cue in cues):
                target = None
                node, keys = STOCK_NODE, STOCK_KEYS
            else:
                return
            sent = self._issue(context, controller, hwnd, node, keys, stopped)
            if sent is not True:
                if not send_failed and not stopped():
                    log("按键未投递；下一轮仍重新识别")
                send_failed = True
                return
            if target is not None:
                log(f"槽{target + 1}切人键已投递；未确认游戏实际切换")
            send_failed = False

        while not stopped():
            started = time.monotonic()
            if self._game_window(controller) != hwnd:
                overlay.refresh(None)
                log("原游戏窗口已失效或变化；不向其他窗口按键，等待 F10")
                return self._wait_for_manual_stop(stopped, finish)
            if sample(on_live=decide):
                self._pause(started + INTERVAL, stopped)
                continue
            if stopped():
                break
            frame = self._capture(controller, started + FRAME_BUDGET, stopped)
            if stopped():
                break
            slots = None
            if frame is not None:
                try:
                    slots = probe_slots(context, frame, stopped)
                except (ValueError, RuntimeError, OSError, TypeError, KeyError, AttributeError):
                    pass
            if stopped():
                break
            if slots is None:
                overlay.refresh(None)
            else:
                decide(slots)
            self._pause(started + INTERVAL, stopped)
        return finish()

    def run(self, context, argv):
        status = self._new_status()

        def log(message, safe_message=None):
            self._log(message)
            if status is not None:
                try:
                    rotate = status.exists() and status.stat().st_size >= STATUS_LIMIT
                    with status.open("w" if rotate else "a", encoding="utf-8") as report:
                        if rotate:
                            report.write("小黄瓜测试｜本次诊断（旧记录已滚动）\n")
                        report.write((safe_message or message) + "\n")
                except OSError:
                    pass  # The Embedded launcher may make its debug path read-only.

        mode = self._mode(argv)
        auto = mode in ("auto_battle", "switch_only")
        stop_reason = None
        previous_key = self._f10_down()
        if previous_key is None:
            log("暂无法读取 F10，请用界面停止按钮")
        elif previous_key:
            log("F10 已按住；松开后再按一次退出")

        def stopped():
            nonlocal stop_reason, previous_key
            if stop_reason is None:
                if context.tasker.stopping:
                    stop_reason = "ui"
                else:
                    down = self._f10_down()
                    if down is True and previous_key is False:
                        stop_reason = "hotkey"
                    if down is not None:
                        previous_key = down
            return stop_reason is not None

        def finish():
            log("按 F10 停止" if stop_reason == "hotkey" else "手动停止")
            return stop_reason == "hotkey"

        if stopped():
            return finish()
        try:
            controller = context.tasker.controller
        except RuntimeError:
            controller = None
        hwnd = self._game_window(controller)
        if hwnd is None:
            if auto:
                log("未验证到已连接的崩坏3 Win32 窗口，不按键；等待 F10 或界面停止")
                return self._wait_for_manual_stop(stopped, finish)
            log("未验证到已连接的崩坏3 Win32 窗口，停止且不按键")
            return True
        try:
            validate_nodes(context, self._image_root())
        except ValueError as exc:
            log(f"QTE 模板或配置不可用：{exc}")
            if auto:
                log("不按键；等待 F10 或界面停止")
                return self._wait_for_manual_stop(stopped, finish)
            return True
        try:
            with self._sample_session(context, controller, hwnd, stopped, log) as sample:
                with QteScoreOverlay(hwnd) as overlay:
                    overlay.refresh(None)
                    if mode in ("sample_once", "monitor_scores"):
                        label = "F9 单次采样" if mode == "sample_once" else "QTE 稳定性测试"
                        return self._run_monitor(context, controller, hwnd, stopped,
                                                 finish, log, sample, overlay, label)
                    if auto:
                        return self._run_auto(context, controller, hwnd, stopped, finish, log,
                                              sample, overlay, switch_only=(mode == "switch_only"))
                    return self._run_observe(context, controller, hwnd, stopped, finish,
                                             log, sample, overlay)
        except (SampleError, OSError) as exc:
            log(f"采样或分数悬浮窗不可用：{exc}；不再按键，等待 F10 或界面停止")
            return self._wait_for_manual_stop(stopped, finish)

    def _run_monitor(self, context, controller, hwnd, stopped, finish, log, sample, overlay, label):
        # Diagnostic only: no battle HUD, input decisions, or re-arm rules.
        # F9 single-sample mode also reads live scores but only saves on F9.
        log(f"{label}：显示双槽实时分数，不按键，F9 采样，F10 退出")
        while not stopped():
            started = time.monotonic()
            if self._game_window(controller) != hwnd:
                log("原游戏窗口已失效或变化，结束分数检测")
                return True
            if sample(overlay.refresh):
                self._pause(started + INTERVAL, stopped)
                continue
            if stopped():
                break
            frame = self._capture(controller, started + FRAME_BUDGET, stopped)
            if stopped():
                break
            if self._game_window(controller) != hwnd:
                log("截图期间游戏窗口变化，结束分数检测")
                return True
            slots = None
            if frame is not None:
                try:
                    slots = probe_slots(context, frame, stopped)
                except (ValueError, KeyError, TypeError, AttributeError, RuntimeError, OSError):
                    pass  # Show unavailable instead of a stale score.
            if stopped():
                break
            overlay.refresh(slots)
            self._pause(started + INTERVAL, stopped)
        return finish()

    def _run_observe(self, context, controller, hwnd, stopped, finish, log, sample, overlay):
        log("开始仅观察 QTE，不确认战中 HUD、不按键；F9 采样，F10 或界面停止")
        previous = None
        while not stopped():
            if sample(overlay.refresh):
                continue
            if stopped():
                break
            started = time.monotonic()
            if self._game_window(controller) != hwnd:
                log("原游戏窗口已失效或发生变化，停止")
                return True
            frame = self._capture(controller, started + FRAME_BUDGET, stopped)
            if stopped():
                break
            if frame is None:
                log("截图失败或超时，停止")
                return True
            try:
                slots = probe_slots(context, frame, stopped)
            except ValueError as exc:
                log(str(exc))
                return True
            if slots is None:
                break
            overlay.refresh(slots)
            cues = tuple(slot["cue"] for slot in slots)
            if cues != previous:
                log(f"槽1={cues[0]} 槽2={cues[1]}")
                previous = cues
            self._pause(started + INTERVAL, stopped)
        return finish()
