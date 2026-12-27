"""Desktop adapter for the logged-in Windows WeChat client.

All clicks are guarded by foreground-window checks. No database access.
"""
import ctypes
from dataclasses import dataclass
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from logic import (Box, SearchResult, join_name_fragments, keyword_related, normalize, parse_contacts,
                   resolve_selected_contact)

if os.name == "nt":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass


class DriverError(RuntimeError):
    pass


class Stopped(DriverError):
    pass


class NotSentError(DriverError):
    """Preflight failed before the send click was attempted."""

class DraftReviewNeeded(DriverError):
    def __init__(self, message, preview=None):
        super().__init__(message)
        self.preview = preview


@dataclass
class PendingSend:
    reason: str
    draft_empty: bool
    preview: object = None


class MatchError(DriverError):
    pass


class SearchError(DriverError):
    pass


class Control:
    def __init__(self):
        self.stop = threading.Event()
        self.pause = threading.Event()
        self._f8_down = False

    def checkpoint(self):
        import win32api
        down = bool(win32api.GetAsyncKeyState(0x77) & 0x8000)  # F8
        if down and not self._f8_down:
            self.pause.set() if not self.pause.is_set() else self.pause.clear()
        self._f8_down = down
        if self.stop.is_set() or win32api.GetAsyncKeyState(0x1B) & 0x8000:
            raise Stopped("已停止。请检查微信中是否留有草稿。")
        while self.pause.is_set():
            time.sleep(.08)
            if self.stop.is_set() or win32api.GetAsyncKeyState(0x1B) & 0x8000:
                raise Stopped("已停止。请检查微信中是否留有草稿。")
            down = bool(win32api.GetAsyncKeyState(0x77) & 0x8000)
            if down and not self._f8_down:
                self.pause.clear()
            self._f8_down = down

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.checkpoint()
            time.sleep(.05)


def load_layout(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("version") != 1 or len(data.get("points", [])) != 7:
        raise DriverError("布局文件无效，请重新校准。")
    for p in data["points"]:
        if len(p) != 2 or not all(isinstance(v, (int, float)) and 0 <= v <= 1 for v in p):
            raise DriverError("布局坐标无效，请重新校准。")
    return data


class WeChatDriver:
    def __init__(self, control=None):
        import pyautogui
        import win32api
        import win32gui
        import win32process
        import numpy as np
        from PIL import ImageGrab
        from rapidocr_onnxruntime import RapidOCR
        self.pg, self.api, self.gui, self.proc = pyautogui, win32api, win32gui, win32process
        self.np, self.grab = np, ImageGrab.grab
        self.control = control or Control()
        self.ocr = RapidOCR()
        self.hwnd = None
        self.layout = None
        self.rect = None
        self.last_query = ""
        self._detected_scale = None
        self._text_copy_enabled = True

    def find_window(self):
        matches = []
        def visit(hwnd, _):
            if not self.gui.IsWindowVisible(hwnd) or self.gui.GetWindowText(hwnd) != "微信":
                return True
            try:
                _, pid = self.proc.GetWindowThreadProcessId(hwnd)
                h = self.api.OpenProcess(0x1000, False, pid)
                try:
                    import ctypes.wintypes as wt
                    buf = ctypes.create_unicode_buffer(32768)
                    size = wt.DWORD(len(buf))
                    query = ctypes.windll.kernel32.QueryFullProcessImageNameW
                    query.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
                    query.restype = wt.BOOL
                    ok = query(int(h), 0, buf, ctypes.byref(size))
                    if ok and Path(buf.value).name.lower() == "weixin.exe":
                        matches.append(hwnd)
                finally:
                    h.Close()
            except Exception:
                pass
            return True
        self.gui.EnumWindows(visit, None)
        if len(matches) != 1:
            raise DriverError("未找到唯一的微信主窗口。请打开并登录微信，关闭搜索网页或额外微信窗口后重试。")
        self.hwnd = matches[0]
        return self.hwnd

    def activate(self):
        self.find_window()
        if self.gui.IsIconic(self.hwnd):
            self.gui.ShowWindow(self.hwnd, 9)
        try:
            self.gui.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        self.control.wait(.4)
        self.guard()
        return self.capture()

    def guard(self):
        self.control.checkpoint()
        if not self.hwnd or not self.gui.IsWindow(self.hwnd):
            raise DriverError("微信窗口已关闭。")
        foreground = self.gui.GetForegroundWindow()
        if (not foreground or
            self.hwnd not in (self.gui.GetAncestor(foreground, 2),
                              self.gui.GetAncestor(foreground, 3))):
            raise DriverError("微信不在前台，已停止操作。请先显示微信主窗口再重试。")
        rect = self.gui.GetWindowRect(self.hwnd)
        l, t, r, b = rect
        sw, sh = self.pg.size()
        if self.gui.GetWindowPlacement(self.hwnd)[1] == 3:
            # Maximized Win32 windows may have an invisible resize border.
            l, t, r, b = max(0, l), max(0, t), min(sw, r), min(sh, b)
            rect = (l, t, r, b)
        if l < 0 or t < 0 or r > sw or b > sh or r-l < 600 or b-t < 400:
            raise DriverError("请将微信主窗口完整放在主显示器内，并适当放大。")
        if self.rect and rect != self.rect:
            raise DriverError("微信窗口位置或大小发生变化，请重新校准并预览。")
        return rect

    def capture(self):
        rect = self.guard()
        self.rect = rect
        return self.grab(bbox=rect)

    def configure(self, layout):
        self.layout = layout
        l, t, r, b = self.rect
        w, h = r-l, b-t
        oldw, oldh = layout["size"]
        if abs(w-oldw) > oldw*.025 or abs(h-oldh) > oldh*.025:
            raise DriverError("微信窗口尺寸与校准时不同，请恢复尺寸或重新校准。")

    def point(self, index):
        l, t, r, b = self.rect
        x, y = self.layout["points"][index]
        return round(x*(r-l)), round(y*(b-t))

    def crop(self, image, a, b):
        x1, y1 = self.point(a)
        x2, y2 = self.point(b)
        if x2-x1 < 30 or y2-y1 < 15:
            raise DriverError("校准区域过小或方向错误，请重新校准。")
        return image.crop((x1, y1, x2, y2))

    def click(self, point):
        self.guard()
        l, t, _, _ = self.rect
        x, y = point
        self.pg.click(l+x, t+y)

    def paste_clipboard(self, fmt, value):
        from clipboard_win import clipboard_data
        import win32clipboard as cb
        try:
            with clipboard_data(fmt, value) as owner:
                # Let Qt process the clipboard update before requesting paste.
                self.control.wait(.35)
                if fmt == cb.CF_UNICODETEXT:
                    cb.OpenClipboard(owner)
                    try:
                        if cb.GetClipboardData(fmt) != value:
                            raise DriverError("剪贴板文字已变化，已取消粘贴。")
                    finally:
                        cb.CloseClipboard()
                elif not cb.IsClipboardFormatAvailable(fmt):
                    raise DriverError("剪贴板图片已变化，已取消粘贴。")
                self.guard()
                self.pg.hotkey("ctrl", "v")
                # Keep the owner alive while WeChat consumes the data.
                self.control.wait(.8)
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError(f"写入 Windows 剪贴板失败，请关闭剪贴板管理工具后重试。错误详情 {exc}") from exc

    def paste_text(self, text):
        import win32clipboard as cb
        self.guard()
        self.paste_clipboard(cb.CF_UNICODETEXT, text)

    def recognize(self, image, factor=1):
        # Preserve native glyphs. Enlargement can merge adjacent Chinese
        # characters and silently drop the final character of a name.
        from PIL import Image
        enlarged = image.convert("RGB").resize(
            (round(image.width*factor), round(image.height*factor)), Image.Resampling.BICUBIC)
        result, _ = self.ocr(self.np.asarray(enlarged)[:, :, ::-1].copy())
        boxes = []
        for polygon, text, score in result or []:
            xs, ys = zip(*polygon)
            boxes.append(Box(str(text), float(score), min(xs)/factor, min(ys)/factor,
                             max(xs)/factor, max(ys)/factor))
        return boxes

    def draft_ocr_image(self, image):
        """Remove the large empty editor area before running text detection."""
        from PIL import Image, ImageOps
        import cv2
        np = self.np
        rgb = np.asarray(image.convert("RGB"), dtype="int16")
        gray = np.asarray(image.convert("L"), dtype="int16")
        background = float(np.median(gray))
        dark = gray < min(200, background-35)
        green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                 (rgb[:, :, 1] > rgb[:, :, 2]+10))
        dark &= ~green
        count, labels, stats, _ = cv2.connectedComponentsWithStats(dark.astype("uint8"), 8)
        keep = np.zeros(count, dtype=bool)
        s = self.ui_scale()
        for i, (x, y, w, h, area) in enumerate(stats[1:count], 1):
            # Ignore an isolated insertion caret, including a black one.
            if area >= max(2, round(2*s*s)) and not (w <= max(2, round(2*s)) and h >= 10*s):
                keep[i] = True
        mask = keep[labels]
        ys, xs = np.where(mask)
        if not len(xs):
            return None
        # Preserve original dark glyphs, with a clean margin for OCR.
        pixels = np.full(gray.shape, 255, dtype="uint8")
        pixels[mask] = np.clip(gray[mask], 0, 255).astype("uint8")
        pad = max(2, round(3*s))
        left, top = max(0, int(xs.min())-pad), max(0, int(ys.min())-pad)
        right, bottom = min(image.width, int(xs.max())+pad+1), min(image.height, int(ys.max())+pad+1)
        tight = Image.fromarray(pixels[top:bottom, left:right]).convert("RGB")
        return ImageOps.expand(tight, border=max(6, round(8*s)), fill="white")

    def check_text_draft(self, image, content):
        """Prefer the full editor text, even when the editor is scrolled."""
        from difflib import SequenceMatcher
        self._last_text_check_method = "unconfirmed"
        if getattr(self, "_text_copy_enabled", False):
            result = self.editor_copy_probe("text", content)
            self._last_copy_probe = result
            if result == "matched":
                self._last_text_check_method = "clipboard"
                self._editor_copy_verified = getattr(self, "_editor_copy_verified", set()) | {"text"}
                return True, 1.0, len(content)
            if result == "content":
                return False, 0.0, 0
            # Some WeChat versions do not expose copied editor text. The
            # editor was checked empty before this paste. Detect new visible
            # text without requiring the entire scrolled draft to be visible.
            if self.visible_text_after_paste(image):
                self._last_text_check_method = "visible_content"
                return True, 0.0, 0
            if getattr(self, "_text_paste_baseline", None) is not None:
                return False, 0.0, 0
        expected = normalize(content)
        tight = self.draft_ocr_image(image)
        best_score, best_length = 0.0, 0
        if not expected or tight is None:
            return False, best_score, best_length
        for factor in (1, 2):
            boxes = self.recognize(tight, factor=factor)
            observed = normalize("".join(b.text for b in sorted(boxes, key=lambda b: (b.y, b.x))))
            score = SequenceMatcher(None, expected, observed, autojunk=False).ratio()
            if score > best_score:
                best_score, best_length = score, len(observed)
            if observed == expected and all(b.score >= .75 for b in boxes):
                return True, score, len(observed)
        return False, best_score, best_length

    def visible_text_after_paste(self, image):
        """Detect new dark glyphs inside the previously empty editor."""
        import cv2
        np = self.np
        baseline = getattr(self, "_text_paste_baseline", None)
        if baseline is None or image.size != baseline.size:
            return False
        s = self.ui_scale()
        pad = max(2, round(3*s))
        bounds = (pad, pad, image.width-pad, image.height-pad)
        if bounds[2] <= pad or bounds[3] <= pad:
            return False
        a = np.asarray(self.without_editor_placeholder(baseline).crop(bounds).convert("L"), dtype="int16")
        b = np.asarray(self.without_editor_placeholder(image).crop(bounds).convert("L"), dtype="int16")
        mask = ((b < 175) & (a-b > 45)).astype("uint8")
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        ink, pieces = 0, 0
        for x, y, w, h, area in stats[1:count]:
            # Ignore the caret and long borders of the editor.
            if (w <= max(2, round(3*s)) and h >= 8*s) or (w >= .65*mask.shape[1] and h <= 5*s):
                continue
            if area >= max(3, round(3*s*s)):
                ink += int(area)
                pieces += 1
                if w >= 5*s and h >= 7*s and area >= 12*s*s:
                    return True
        return pieces >= 2 and ink >= 18*s*s

    def save_draft_diagnostic(self, content, score, length):
        # Do not save message text, contact names or screenshots.
        try:
            folder = Path(__file__).resolve().parent / "diagnostics"
            folder.mkdir(exist_ok=True)
            data = {"expected_length": len(normalize(content)), "ocr_length": length,
                "similarity": round(score, 3), "draft_bounds": self._draft_bounds,
                "last_copy_probe": getattr(self, "_last_copy_probe", "not_attempted"),
                "copy_error": getattr(self, "_last_copy_error", "none"),
                    "dpi_scale": self.ui_scale()}
            (folder / "latest-draft.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def ui_scale(self):
        if getattr(self, "_detected_scale", None):
            return self._detected_scale
        try:
            get_dpi = ctypes.windll.user32.GetDpiForWindow
            get_dpi.argtypes = [ctypes.c_void_p]
            dpi = get_dpi(self.hwnd)
            return max(1, dpi/96) if dpi else 1
        except (AttributeError, OSError):
            return 1

    def search_region(self, image):
        # Anchor to the search field. Old manually marked popup corners
        # sometimes cut through the heading or the final result row.
        x, y = self.point(0)
        s = self.ui_scale()
        bounds = (max(0, round(x-100*s)), max(0, round(y+12*s)),
                  min(image.width, round(x+240*s)), min(image.height-5, round(y+450*s)))
        if bounds[2]-bounds[0] < 100 or bounds[3]-bounds[1] < 50:
            raise SearchError("搜索框位置无效，请重新校准。")
        return image.crop(bounds), bounds[:2]

    def search_field(self, image):
        x, y = self.point(0)
        s = self.ui_scale()
        return image.crop((max(0, round(x-105*s)), max(0, round(y-18*s)),
                           min(image.width, round(x+105*s)), min(image.height, round(y+18*s))))

    def search_has_focus(self, image):
        # Measure a single search outline. Other green UI elements must not
        # contribute to its dimensions.
        import cv2
        x, y = self.point(0)
        left, top = max(0, x-230), max(0, y-55)
        probe = image.crop((left, top, min(image.width, x+230), min(image.height, y+55)))
        rgb = self.np.asarray(probe.convert("RGB"), dtype="int16")
        green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                 (rgb[:, :, 1] > rgb[:, :, 2]+10) & (rgb[:, :, 1] > 100))
        count, _, stats, _ = cv2.connectedComponentsWithStats(green.astype("uint8"), 8)
        candidates = []
        for bx, by, width, height, area in stats[1:count]:
            scale = width / 198
            if not (1 <= scale <= 3.2 and 20*scale <= height <= 36*scale):
                continue
            if abs(left+bx+width/2-x) > 35*scale or abs(top+by+height/2-y) > 7*scale:
                continue
            candidates.append((abs(height/scale-28), scale))
        if candidates:
            scale = min(candidates)[1]
            try:
                dpi = ctypes.windll.user32.GetDpiForWindow(self.hwnd)
            except (AttributeError, OSError):
                dpi = 0
            if not dpi or dpi <= 96 or abs(scale-dpi/96) <= .15*(dpi/96):
                self._detected_scale = scale
            else:
                self._detected_scale = dpi/96
        field = self.search_field(image)
        rgb = self.np.asarray(field.convert("RGB"), dtype="int16")
        green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                 (rgb[:, :, 1] > rgb[:, :, 2]+10) & (rgb[:, :, 1] > 100))
        if int(green.sum()) >= 15:
            return True
        text = normalize("".join(b.text for b in self.recognize(field)))
        return "搜索" in text or bool(self.last_query and normalize(self.last_query) in text)

    def save_search_diagnostic(self, phase, boxes=()):
        # Store geometry and confidence only. No screenshots, chat text,
        # contact names or search keywords are written to this file.
        from logic import HEADINGS
        try:
            folder = Path(__file__).resolve().parent / "diagnostics"
            folder.mkdir(exist_ok=True)
            data = {
                "phase": phase, "dpi_scale": self.ui_scale(),
                "window_size": [self.rect[2]-self.rect[0], self.rect[3]-self.rect[1]],
                "labels": [{"heading": normalize(b.text) if normalize(b.text) in HEADINGS else None,
                            "score": round(b.score, 3), "x": round(b.x), "y": round(b.y),
                            "width": round(b.right-b.x)} for b in boxes],
            }
            (folder / "latest-search.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def copy_search_field(self):
        """Read the focused field; a unique marker detects a failed copy."""
        import uuid
        import win32clipboard as cb
        from clipboard_win import clipboard_data, clipboard_snapshot
        marker = "wechat-search-probe-" + uuid.uuid4().hex
        try:
            with clipboard_data(cb.CF_UNICODETEXT, marker):
                pass
            before = clipboard_snapshot()
        except Exception:
            return None
        if before is None or before[1] != marker:
            return None
        self.guard()
        self.pg.hotkey("ctrl", "a")
        self.pg.hotkey("ctrl", "c")
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            self.control.wait(.12)
            snapshot = clipboard_snapshot()
            if snapshot and snapshot[0] != before[0] and snapshot[1] not in (None, marker):
                return snapshot[1]
        return None

    def search(self, query):
        expected = normalize(query)
        if not expected:
            raise SearchError("搜索关键词为空。")
        verified = False
        for attempt in range(2):
            self.guard()
            self.click(self.point(0))
            self.control.wait(.35)
            if not self.search_has_focus(self.capture()):
                self.save_search_diagnostic("search-field-focus")
                continue
            self.pg.hotkey("ctrl", "a")
            self.paste_text(query)
            self.last_query = query
            self.control.wait(1.1 + attempt * .5)
            copied = self.copy_search_field()
            if copied is not None:
                verified = normalize(copied) == expected
            else:
                # OCR is a fallback only when copying produced no field text.
                field = self.search_field(self.capture())
                for factor in (1, 2):
                    boxes = self.recognize(field, factor=factor)
                    field_text = normalize("".join(b.text for b in sorted(boxes, key=lambda b: (b.y, b.x))))
                    if field_text == expected and boxes and all(b.score >= .75 for b in boxes):
                        verified = True
                        break
            if verified:
                break
        if not verified:
            self.save_search_diagnostic("search-field-text")
            raise SearchError("无法核对搜索框关键词，已跳过此项；请检查微信搜索框或校准。")
        # Require two consistent observations to avoid stale search results.
        previous = None
        for _ in range(4):
            image = self.capture()
            crop, _ = self.search_region(image)
            boxes = self.recognize(crop)
            parsed = parse_contacts(boxes, query, self.ui_scale())
            signature = tuple((normalize(b.text), round(b.cy/5)) for b in parsed.candidates)
            if signature and signature == previous:
                if parsed.reason == "结果文字识别不清":
                    alternate = parse_contacts(self.recognize(crop, factor=2), query, self.ui_scale())
                    original_names = {normalize(b.text) for b in parsed.candidates}
                    alternate_names = {normalize(b.text) for b in alternate.candidates}
                    if alternate.complete and original_names <= alternate_names:
                        return alternate
                return parsed
            previous = signature
            self.control.wait(.45)
        self.save_search_diagnostic("result-recognition", boxes)
        return SearchResult([], False, parsed.reason)

    def open_exact(self, name, query=None, keyword_unique=None):
        self._header_target = None
        self._verified_editor = None
        self._uia_validated = False
        self._manual_editor = None
        self._sent_editor_handoff = None
        self._last_sent_kind = None
        try:
            result = self.search(name if query is None else query)
        except SearchError as exc:
            raise MatchError(str(exc)) from exc
        keyword = normalize(query or "")
        keyword_matches = [b for b in result.candidates if keyword_related(keyword, b.text)]
        unique = len(keyword_matches) == 1 if keyword_unique is None else keyword_unique
        box = resolve_selected_contact(result, name, query or "", unique)
        if box is None:
            reason = result.reason if not result.complete else "关键词或联系人无法唯一匹配"
            self.save_contact_match_diagnostic(result, name, keyword, unique)
            raise MatchError(f"无法唯一确认联系人「{name}」，{reason}，已跳过发送。")
        # Use the keyword for the title only if both searches were unique.
        self._header_target = (normalize(name), keyword,
                               unique and len(keyword_matches) == 1 and keyword_related(keyword, box.text))
        _, (x, y) = self.search_region(self.capture())
        self.click((round(x+(box.x+box.right)/2), round(y+box.cy)))
        self.control.wait(.7)
        self.verify_header(name)

    def save_contact_match_diagnostic(self, result, name, keyword, unique):
        try:
            folder = Path(__file__).resolve().parent / "diagnostics"
            folder.mkdir(exist_ok=True)
            data = {"complete": result.complete, "reason": result.reason,
                    "candidate_count": len(result.candidates), "preview_keyword_unique": bool(unique),
                    "exact_count": sum(normalize(b.text) == normalize(name) for b in result.candidates),
                    "keyword_count": sum(bool(keyword and keyword in normalize(b.text)) for b in result.candidates)}
            (folder / "latest-contact-match.json").write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def verify_header(self, name):
        image = self.capture()
        header = self.crop(image, 3, 4)
        header = header.crop((0, 0, header.width, min(header.height, round(50*self.ui_scale()))))
        target = getattr(self, "_header_target", None)
        keyword = target[1] if target and target[0] == normalize(name) and target[2] else ""
        for factor in (1, 2):
            boxes = self.recognize(header, factor=factor)
            fragments = boxes + join_name_fragments(boxes, self.ui_scale())
            if any(b.score >= .85 and (normalize(b.text) == normalize(name) or
                   (keyword and keyword_related(keyword, b.text))) for b in fragments):
                return
        raise DriverError(f"聊天标题无法核对为「{name}」，已停止。请检查校准或同名联系人。")

    def draft_bounds(self, image):
        px, py = self.point(5)
        header_x, _ = self.point(3)
        sx, sy = self.point(6)
        s = self.ui_scale()
        right, bottom = sx-round(45*s), sy-round(44*s)
        # The calibrated click point can be well inside the editor. Include
        # the beginning of the first line, where short messages appear.
        left = max(0, round(min(header_x+6*s, px-18*s)))
        top = max(0, round(min(py-10*s, sy-105*s)+6*s))
        gray = self.np.asarray(image.convert("L"), dtype="int16")
        a, b = max(0, left+round(30*s)), min(image.width, right-round(30*s))
        y1 = max(1, round(min(py, sy-65*s)-180*s))
        y2 = min(image.height-1, round(min(py+12*s, sy-55*s)))
        if b > a and y2 > y1:
            edges = (abs(gray[y1:y2, a:b]-gray[y1-1:y2-1, a:b]) >= 4).mean(axis=1)
            rows = self.np.where(edges > .50)[0]
            if len(rows):
                top = y1 + int(rows[-1]) + round(6*s)
        if right-left < 80 or bottom-top < 15:
            raise DriverError("输入区校准不正确。")
        return (left, top, right, bottom)

    def draft_crop(self, image):
        return image.crop(self._draft_bounds)

    def blank(self, image):
        import cv2
        arr = self.np.asarray(image.convert("L"), dtype="float32")
        median = self.np.median(arr)
        if median <= 220:
            return False
        mask = (abs(arr-median) > 35).astype("uint8")
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        rgb = self.np.asarray(image.convert("RGB"), dtype="int16")
        s = self.ui_scale()
        ink = 0
        for x, y, w, h, area in stats[1:count]:
            # A blinking insertion caret is not a draft.
            if w <= max(2, round(3*s)) and 8*s <= h <= 40*s:
                part = rgb[y:y+h, x:x+w]
                caret_green = ((part[:, :, 1] > part[:, :, 0]+18) &
                               (part[:, :, 1] > part[:, :, 2]+10))
                if caret_green.any():
                    continue
            if area > max(2, round(2*s*s)):
                ink += int(area)
        return ink <= max(8, round(8*s*s))

    def without_editor_placeholder(self, image):
        """Remove only the positively identified, pale WeChat voice hint.

        The hint is darker than the editor background and otherwise looks
        like draft ink to the pixel checks. Never erase dark or colored ink.
        All processing is in memory.
        """
        from PIL import Image
        if not hasattr(self, "np") or not hasattr(self, "ocr"):
            return image
        np = self.np
        s = self.ui_scale()
        width = min(image.width, round(260*s))
        height = min(image.height, round(48*s))
        if width < 30 or height < 12:
            return image
        region = image.crop((0, 0, width, height)).convert("RGB")
        rgb = np.asarray(region, dtype="int16")
        bg = np.median(rgb, axis=(0, 1)).astype("int16")
        if min(bg) < 220 or int(max(bg))-int(min(bg)) > 15:
            return image
        gray = np.asarray(region.convert("L"), dtype="int16")
        depth = int(np.median(gray))-gray
        # A real draft normally contains dark strokes. Require pale,
        # near-neutral ink before trying to identify the hint.
        if (not (depth > 20).any() or (depth > 65).any() or
                (((rgb.max(axis=2)-rgb.min(axis=2)) > 18) & (depth > 15)).any()):
            return image
        key = (region.size, hash(region.tobytes()))
        cache = getattr(self, "_placeholder_cache", None)
        if cache is None:
            self._placeholder_cache = cache = {}
        if key not in cache:
            enhanced = Image.fromarray(
                (255-np.clip(depth*5, 0, 255)).astype("uint8")).convert("RGB")
            bounds = None
            try:
                for box in self.recognize(enhanced):
                    if (box.score >= .85 and normalize(box.text) == "长按鼠标语音输入"
                            and box.x <= 30*s and box.y <= 20*s
                            and box.right <= 220*s and box.bottom <= 44*s):
                        pad = max(1, round(2*s))
                        bounds = (max(0, int(box.x)-pad), max(0, int(box.y)-pad),
                                  min(width, int(box.right)+pad+1),
                                  min(height, int(box.bottom)+pad+1))
                        break
            except (AttributeError, RuntimeError, ValueError):
                pass
            if len(cache) >= 16:
                cache.clear()
            cache[key] = bounds
        bounds = cache[key]
        if bounds is None:
            return image
        cleaned = image.convert("RGB").copy()
        cleaned.paste(tuple(int(c) for c in bg), bounds)
        return cleaned

    def draft_cleared(self, baseline, image):
        """Compare with the verified empty editor captured before pasting."""
        import cv2
        np = self.np
        if baseline is None or image.size != baseline.size:
            return False
        baseline = self.without_editor_placeholder(baseline)
        image = self.without_editor_placeholder(image)
        s = self.ui_scale()
        # The crop can include the rounded editor outline. Focus changes
        # alter that outline even when the text area is empty.
        left, top = round(3*s), round(6*s)
        right, bottom = image.width-round(5*s), image.height-round(4*s)
        if right <= left or bottom <= top:
            return False
        bounds = (left, top, right, bottom)
        a = np.asarray(baseline.crop(bounds).convert("RGB"), dtype="int16")
        b = np.asarray(image.crop(bounds).convert("RGB"), dtype="int16")
        # Compensate for a small uniform change in the editor background.
        offset = np.median(b-a, axis=(0, 1)).astype("int16")
        delta = abs(b-a-offset).max(axis=2)
        mask = (delta > 35).astype("uint8")
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        ink = 0
        for i, (x, y, w, h, area) in enumerate(stats[1:count], 1):
            if w <= max(2, round(3*s)) and 8*s <= h <= 40*s:
                component = labels[y:y+h, x:x+w] == i
                if x <= 30*s and w <= max(2, round(2*s)):
                    # A narrow caret can be black in this WeChat build.
                    # Submission still requires a matching new bubble.
                    continue
                for frame in (a, b):
                    pixels = frame[y:y+h, x:x+w][component]
                    if len(pixels) and np.all((pixels[:, 1] > pixels[:, 0]+18) &
                                              (pixels[:, 1] > pixels[:, 2]+10)):
                        break
                else:
                    pixels = None
                if pixels is not None:
                    continue
            # A focus border at the edge of the editor is not draft content.
            if (w >= image.width*.65 and h <= max(3, round(3*s)) and
                (y <= 4*s or y+h >= image.height-4*s)):
                continue
            if area > max(2, round(2*s*s)):
                ink += int(area)
        return ink <= max(8, round(8*s*s))

    def text_editor_clear(self, baseline, image):
        """Check the editor interior for text or a pasted image after sending."""
        import cv2
        np = self.np
        if baseline is None or image.size != baseline.size:
            return False
        s = self.ui_scale()
        bounds = (round(5*s), round(7*s), image.width-round(8*s), image.height-round(6*s))
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            return False
        a = np.asarray(baseline.crop(bounds).convert("RGB"), dtype="int16")
        b = np.asarray(image.crop(bounds).convert("RGB"), dtype="int16")
        gray = np.asarray(image.crop(bounds).convert("L"), dtype="int16")
        if float(np.median(gray)) < 220:
            return False
        dark = gray < min(190, float(np.median(gray))-45)
        difference = abs(b-a).max(axis=2)
        color = ((b.max(axis=2)-b.min(axis=2) > 45) & (difference > 35)) | (difference > 45)
        mask = (dark | color).astype("uint8")
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        ink = 0
        for x, y, w, h, area in stats[1:count]:
            if x <= 30*s and w <= max(2, round(2*s)) and 5*s <= h <= 40*s:
                continue
            if area > max(2, round(2*s*s)):
                ink += int(area)
        return ink <= max(8, round(8*s*s))

    def editor_cleared(self, baseline, image):
        state = self.uia_editor_state()
        self._last_uia_state = state
        if state == "nonempty" and getattr(self, "_uia_validated", False):
            self._last_editor_method = "uia_nonempty"
            return False
        if state == "empty" and getattr(self, "_uia_validated", False):
            self._last_editor_method = "uia"
            return True
        if baseline is not None:
            baseline = self.without_editor_placeholder(baseline)
        image = self.without_editor_placeholder(image)
        if self.text_editor_clear(baseline, image):
            self._last_editor_method = "baseline"
            return True
        if self.editor_empty_by_content(image):
            self._last_editor_method = "content"
            return True
        self._last_editor_method = "unconfirmed"
        return False

    def uia_editor_state(self, force=False):
        """Read only the calibrated editor through the optional Windows probe."""
        if not getattr(self, "use_uia", True):
            return "unavailable"
        exe = Path(__file__).resolve().with_name("EditorProbe.exe")
        if not exe.exists() or not getattr(self, "hwnd", None) or not getattr(self, "rect", None):
            return "unavailable"
        if not force and time.monotonic() < getattr(self, "_uia_retry_after", 0):
            return "unavailable"
        try:
            _, pid = self.proc.GetWindowThreadProcessId(self.hwnd)
            left, top, right, bottom = self._draft_bounds
            ox, oy = self.rect[:2]
            x, y = ox+left+round(8*self.ui_scale()), oy+top+round(10*self.ui_scale())
            args = [str(exe), *map(str, (pid, x, y, ox+left, oy+top, ox+right, oy+bottom))]
            result = subprocess.run(args, capture_output=True, timeout=2.5,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            state = result.stdout.decode("ascii", errors="ignore").strip()
            if result.returncode == 0 and state in {"empty", "nonempty"}:
                self._uia_retry_after = 0
                return state
        except (OSError, subprocess.TimeoutExpired, AttributeError, TypeError):
            pass
        self._uia_retry_after = time.monotonic() + 5
        return "unavailable"

    def editor_empty_by_content(self, image):
        """Inspect interior ink and color, independently of a saved frame."""
        import cv2
        np = self.np
        s = self.ui_scale()
        bounds = (round(8*s), round(10*s), image.width-round(10*s), image.height-round(8*s))
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            return False
        rgb = np.asarray(image.crop(bounds).convert("RGB"), dtype="int16")
        bg = np.median(rgb, axis=(0, 1)).astype("int16")
        if min(bg) < 220 or int(max(bg))-int(min(bg)) > 15:
            return False
        mask = (abs(rgb-bg).max(axis=2) > 40).astype("uint8")
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        ink = 0
        for x, y, w, h, area in stats[1:count]:
            if x <= 30*s and w <= max(2, round(2*s)) and 5*s <= h <= 40*s:
                continue
            if w >= mask.shape[1]*.7 and h <= 4*s and (y < 4*s or y+h > mask.shape[0]-4*s):
                continue
            if area > max(2, round(2*s*s)):
                ink += int(area)
        return ink <= max(8, round(8*s*s))

    def initial_editor_empty(self, image):
        """Check a new editor without relying on its changing outline."""
        from PIL import Image
        np = self.np
        rgb = np.asarray(image.convert("RGB"), dtype="int16")
        color = np.median(rgb, axis=(0, 1)).astype("uint8")
        if min(color) < 220 or int(max(color))-int(min(color)) > 15:
            return False
        background = Image.new("RGB", image.size, tuple(int(c) for c in color))
        return self.editor_cleared(background, image)

    def remember_empty_editor(self, name, baseline):
        self._verified_editor = (name, self._draft_bounds, baseline.copy())

    def remember_sent_handoff(self, name, baseline):
        self.remember_empty_editor(name, baseline)
        prepared = getattr(self, "_prepared_editor", None)
        self._sent_editor_handoff = (
            (name, self._draft_bounds, baseline.copy(), prepared.copy())
            if prepared is not None else None)

    def editor_copy_probe(self, expected_kind=None, expected_text=None):
        """Select and copy the focused editor without changing its contents.

        A unique marker distinguishes an unchanged clipboard from a copied
        draft. Callers may trust an empty result only after validating copying
        of the actual draft type in this WeChat session.
        """
        from uuid import uuid4
        from clipboard_win import clipboard_data, clipboard_snapshot, clipboard_image_matches
        try:
            import win32clipboard as cb
        except ImportError:
            return "unknown"
        marker = "wechat-editor-probe-" + uuid4().hex
        self._last_copy_error = "none"
        left, top, _, _ = self._draft_bounds
        s = self.ui_scale()
        selected = False
        try:
            with clipboard_data(cb.CF_UNICODETEXT, marker):
                before = clipboard_snapshot()
                if not before or before[1] != marker:
                    self._last_copy_error = "marker_unavailable"
                    return "unknown"
                # The calibrated editor point stays inside the editor when
                # long text expands it upward or scrolls its contents.
                self.click(self.point(5))
                self.control.wait(.15)
                self.guard()
                self.pg.hotkey("ctrl", "a")
                selected = True
                self.control.wait(.1)
                self.guard()
                self.pg.hotkey("ctrl", "c")
                self.control.wait(.35)
                self.guard()
                after = clipboard_snapshot(include_image=expected_kind == "image")
                if not after:
                    self._last_copy_error = "snapshot_unavailable"
                    return "unknown"
                if after[0] == before[0] and after[1] == marker:
                    return "empty"
                if expected_kind == "text" and after[1] is not None:
                    def line_endings(text):
                        return text.replace("\r\n", "\n").replace("\r", "\n")
                    return "matched" if line_endings(after[1]) == line_endings(expected_text or "") else "content"
                if expected_kind == "text":
                    self._last_copy_error = "text_unavailable"
                    return "unknown"
                if expected_kind == "image" and after[2] and clipboard_image_matches(expected_text):
                    return "matched"
                return "content" if after[0] != before[0] else "unknown"
        except DriverError:
            raise
        except Exception as exc:
            if type(exc).__name__ == "FailSafeException":
                raise
            self._last_copy_error = type(exc).__name__
            return "unknown"
        finally:
            if selected:
                # Collapse the selection without deleting or replacing text.
                self.guard()
                self.pg.press("right")

    def confirm_editor_copy_empty(self):
        if getattr(self, "_last_sent_kind", None) not in getattr(self, "_editor_copy_verified", set()):
            return False
        if getattr(self, "_last_editor_method", "") == "uia_nonempty":
            return False
        self._last_copy_probe = self.editor_copy_probe()
        if self._last_copy_probe != "empty":
            return False
        self.control.wait(.25)
        self._last_copy_probe = self.editor_copy_probe()
        if self._last_copy_probe != "empty":
            return False
        self._last_editor_method = "verified_clipboard"
        return True

    def editor_clear_after_sent(self, baseline, prepared, image):
        """Check for remaining content after an independently verified send."""
        import cv2
        np = self.np
        if baseline.size != image.size or prepared.size != image.size:
            return False
        if (getattr(self, "_uia_validated", False) and
                self.uia_editor_state() == "nonempty"):
            return False
        baseline = self.without_editor_placeholder(baseline)
        prepared = self.without_editor_placeholder(prepared)
        image = self.without_editor_placeholder(image)
        s = self.ui_scale()
        bounds = (round(8*s), round(10*s), image.width-round(10*s), image.height-round(8*s))
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            return False
        def content_mask(frame):
            rgb = np.asarray(frame.crop(bounds).convert("RGB"), dtype="int16")
            gray = np.asarray(frame.crop(bounds).convert("L"), dtype="int16")
            bg = np.median(rgb, axis=(0, 1)).astype("int16")
            return ((gray < 165) | (rgb.max(axis=2)-rgb.min(axis=2) > 65) |
                    (abs(rgb-bg).max(axis=2) > 40)).astype("uint8")
        interior = np.asarray(image.crop(bounds).convert("RGB"), dtype="int16")
        bg = np.median(interior, axis=(0, 1)).astype("int16")
        if min(bg) < 220 or int(max(bg))-int(min(bg)) > 15:
            return False
        base = content_mask(baseline)
        prior = content_mask(prepared)
        current = content_mask(image)
        kernel = np.ones((3, 3), dtype="uint8")
        static = cv2.dilate(base, kernel)
        prior &= 1-static
        if int(prior.sum()) < max(8, round(8*s*s)):
            return False
        current &= 1-static
        count, _, stats, _ = cv2.connectedComponentsWithStats(current, 8)
        ink = 0
        for x, y, w, h, area in stats[1:count]:
            if x <= 30*s and w <= max(2, round(2*s)) and 5*s <= h <= 40*s:
                continue
            if w >= current.shape[1]*.7 and h <= 4*s and (y <= 4*s or y+h >= current.shape[0]-4*s):
                continue
            if area > max(2, round(2*s*s)):
                ink += int(area)
        return ink <= max(8, round(8*s*s))

    def changed(self, before, after):
        a = self.np.asarray(before.convert("L"), dtype="float32")
        b = self.np.asarray(after.convert("L"), dtype="float32")
        return float((abs(a-b) > 30).mean()) > .0005

    def image_present(self, before, after):
        a = self.np.asarray(before.convert("RGB"), dtype="int16")
        b = self.np.asarray(after.convert("RGB"), dtype="int16")
        changed = int((abs(a-b).max(axis=2) > 30).sum())
        return changed >= 150 and changed / (a.shape[0]*a.shape[1]) > .01

    def image_preview_bounds(self, image):
        s = self.ui_scale()
        sx, sy = self.point(6)
        left, top, right, _ = self._draft_bounds
        bounds = (left, max(round(95*s), top-round(400*s)),
                  min(right, sx-round(45*s)), min(image.height, sy-round(55*s)))
        if bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
            raise DriverError("图片预览区域无效，请重新校准。")
        return bounds

    def image_preview_matches(self, image, path):
        region = image.crop(self._image_preview_bounds)
        key = hash(region.tobytes())
        cached = getattr(self, "_image_preview_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        matched = self.match_image_change(self._image_preview_before, region, path, outgoing=False)
        self._image_preview_cache = (key, matched)
        return matched

    def paste_image(self, path):
        import win32clipboard as cb
        from PIL import Image
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
            rgb = Image.new("RGB", rgba.size, "white")
            rgb.paste(rgba, mask=rgba.getchannel("A"))
            stream = io.BytesIO()
            rgb.save(stream, "BMP")
        self.paste_clipboard(cb.CF_DIB, stream.getvalue()[14:])

    def prepare(self, name, kind, content):
        self._text_paste_baseline = None
        self.verify_header(name)
        initial = self.capture()
        bounds = self.draft_bounds(initial)
        reference = getattr(self, "_verified_editor", None)
        if reference and reference[0] == name:
            old_bounds = reference[1]
            if all(abs(a-b) <= 8*self.ui_scale() for a, b in zip(bounds, old_bounds)):
                bounds = old_bounds
            else:
                reference = None
        else:
            reference = None
        manual = getattr(self, "_manual_editor", None)
        if manual and manual[0] == name and all(abs(a-b) <= 8*self.ui_scale()
                                                for a, b in zip(bounds, manual[1])):
            bounds = manual[1]
        self._draft_bounds = bounds
        baseline = self.draft_crop(initial)
        empty = self.editor_cleared(reference[2], baseline) if reference else self.initial_editor_empty(baseline)
        self._manual_editor = None
        if not empty and manual and manual[0] == name and manual[1] == bounds:
            empty = self.draft_cleared(manual[2], baseline)
        handoff = getattr(self, "_sent_editor_handoff", None)
        self._sent_editor_handoff = None
        if not empty and handoff and handoff[0] == name and handoff[1] == bounds:
            # The prior message is already visible as a new outgoing bubble.
            # Require two clean interior observations before pasting again.
            if self.editor_clear_after_sent(handoff[2], handoff[3], baseline):
                self.control.wait(.3)
                initial = self.capture()
                baseline = self.draft_crop(initial)
                empty = self.editor_clear_after_sent(handoff[2], handoff[3], baseline)
        if not empty and getattr(self, "_last_sent_kind", None):
            self.verify_header(name)
            if self.confirm_editor_copy_empty():
                initial = self.capture()
                baseline = self.draft_crop(initial)
                empty = True
        # A just-sent message can leave a transient focus outline.
        if reference and not empty:
            for _ in range(6):
                self.control.wait(.3)
                initial = self.capture()
                baseline = self.draft_crop(initial)
                if self.editor_cleared(reference[2], baseline):
                    empty = True
                    break
        if not empty:
            raise DraftReviewNeeded("聊天输入区已有内容或无法确认空白，未点击发送。", baseline.copy())
        self._uia_empty_seen = getattr(self, "_last_uia_state", "unavailable") == "empty"
        self.verify_header(name)
        left, top, _, _ = self._draft_bounds
        if kind == "text":
            self._text_paste_baseline = baseline.copy()
        if kind == "image":
            self._image_preview_bounds = self.image_preview_bounds(initial)
            self._image_preview_before = initial.crop(self._image_preview_bounds)
            self._image_preview_cache = None
        self.click((left+round(8*self.ui_scale()), top+round(10*self.ui_scale())))
        self.control.wait(.25)
        if kind == "text":
            self.paste_text(content)
        else:
            self.paste_image(content)
        matched, score, length = False, 0.0, 0
        # A focus change or blinking caret can occur before the paste renders.
        # Wait for the actual expected text or image preview, not any change.
        for _ in range(12):
            self.control.wait(.5)
            image = self.capture()
            draft = self.draft_crop(image)
            if kind == "text":
                matched, score, length = self.check_text_draft(draft, content)
            else:
                matched = (self.image_present(baseline, draft) and
                           self.image_preview_matches(image, content))
            if matched:
                break
        self.verify_header(name)
        if not matched:
            if kind == "text":
                self.save_draft_diagnostic(content, score, length)
                raise DraftReviewNeeded("无法核对文字草稿，未点击发送。", draft.copy())
            raise DraftReviewNeeded("未能确认图片预览，未点击发送。", draft.copy())
        self.verify_send_button(image)
        return baseline

    def verify_send_button(self, image):
        sx, sy = self.point(6)
        scale = (self.rect[3]-self.rect[1])/720
        pad = max(12, round(35*scale))
        button = image.crop((sx-pad, sy-max(10, pad//2), sx+pad, sy+max(10, pad//2)))
        if not any("发送" in normalize(b.text) and b.score >= .80 for b in self.recognize(button)):
            raise DriverError("未识别到发送按钮，未发送。请检查草稿或重新校准。")

    def message_area(self, image, full=False):
        header_x, _ = self.point(3)
        s = self.ui_scale()
        bottom = self._draft_bounds[1]-round(5*s)
        # Include the outgoing bubble edge, which can sit right of the send button.
        right = image.width-round(8*s)
        left = round(header_x+(right-header_x)*.25)
        top = max(round(95*s), bottom-round(400*s)) if not full else round(95*s)
        if right-left < 80 or bottom-top < 30:
            raise DriverError("聊天消息区域校准不正确。")
        return (left, top, right, bottom)

    def glyph_mask(self, image):
        """Extract dark text from either the light editor or green bubble."""
        import cv2
        np = self.np
        gray = np.asarray(image.convert("L"))
        mask = (gray < 120).astype("uint8")
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        s = self.ui_scale()
        keep = np.zeros(count, dtype="uint8")
        for i, (x, y, w, h, area) in enumerate(stats[1:count], 1):
            if area < 2:
                continue
            if count > 2 and w <= max(2, round(2*s)) and h >= 10*s:
                continue  # isolated insertion caret
            keep[i] = 1
        mask = keep[labels]
        ys, xs = np.where(mask)
        if not len(xs):
            return None
        return mask[ys.min():ys.max()+1, xs.min():xs.max()+1]

    def same_glyphs(self, draft, bubble):
        import cv2
        np = self.np
        a, b = self.glyph_mask(draft), self.glyph_mask(bubble)
        if a is None or b is None:
            return False
        ah, aw = a.shape
        bh, bw = b.shape
        if abs(aw-bw) > max(3, aw*.12) or abs(ah-bh) > max(3, ah*.15):
            return False
        b = cv2.resize(b, (aw, ah), interpolation=cv2.INTER_NEAREST)
        # Dilation alone can confuse similar digits such as 6 and 8.
        # Also require substantial direct ink overlap after small shifts.
        ap = np.pad(a, 2)
        bp = np.pad(b, 2)
        overlap = 0.0
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                shifted = np.roll(bp, (dy, dx), axis=(0, 1))
                overlap = max(overlap, float((ap & shifted).sum()) / max(1, int((ap | shifted).sum())))
        if overlap < .78:
            return False
        kernel = np.ones((3, 3), dtype="uint8")
        a_near, b_near = cv2.dilate(a, kernel), cv2.dilate(b, kernel)
        precision = float((b & a_near).sum()) / max(1, int(b.sum()))
        recall = float((a & b_near).sum()) / max(1, int(a.sum()))
        return precision >= .90 and recall >= .90

    def matching_bubble_count(self, image, reference):
        """Count matching outgoing bubbles, including older visible ones."""
        import cv2
        np = self.np
        rgb = np.asarray(image.convert("RGB"), dtype="int16")
        green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                 (rgb[:, :, 1] > rgb[:, :, 2]+10) & (rgb[:, :, 1] > 120))
        s = self.ui_scale()
        k = max(3, round(3*s)) | 1
        mask = cv2.morphologyEx(green.astype("uint8"), cv2.MORPH_CLOSE,
                                np.ones((k, k), dtype="uint8"))
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        matches = 0
        for x, y, w, h, area in stats[1:count]:
            if (area < 120*s*s or w < 12*s or h < 12*s or
                image.width-(x+w) > 80*s):
                continue
            pad = round(3*s)
            crop = image.crop((max(0, x-pad), max(0, y-pad), min(image.width, x+w+pad),
                               min(image.height, y+h+pad)))
            if self.same_glyphs(reference, crop):
                matches += 1
        return matches

    def send_failure_near(self, image, bounds):
        """Look for a red failure indicator immediately left of a bubble."""
        import cv2
        np = self.np
        x, y, right, bottom = bounds
        s = self.ui_scale()
        crop = image.crop((max(0, x-round(50*s)), max(0, y-round(5*s)),
                           max(1, x-round(2*s)), min(image.height, bottom+round(5*s))))
        rgb = np.asarray(crop.convert("RGB"), dtype="int16")
        red = ((rgb[:, :, 0] > 165) & (rgb[:, :, 0] > rgb[:, :, 1]+55) &
               (rgb[:, :, 0] > rgb[:, :, 2]+45)).astype("uint8")
        count, _, stats, _ = cv2.connectedComponentsWithStats(red, 8)
        return any(w >= 5*s and h >= 5*s and area >= 20*s*s
                   for _, _, w, h, area in stats[1:count])

    def bubble_text_matches(self, bubble, content):
        expected = normalize(content)
        if not expected:
            return False
        cache = getattr(self, "_bubble_ocr_cache", None)
        key = (expected, bubble.size, hash(bubble.tobytes()))
        if cache is not None and key in cache:
            return cache[key]
        matched = False
        # The green bubble background can obscure short text in OCR.
        # Try the isolated dark glyphs as well as the original bubble.
        isolated = self.draft_ocr_image(bubble)
        for source, factor in ((isolated, 1), (isolated, 2), (bubble, 1)):
            if source is None:
                continue
            boxes = self.recognize(source, factor=factor)
            observed = normalize("".join(b.text for b in sorted(boxes, key=lambda b: (b.y, b.x))))
            if expected == observed and all(b.score >= .75 for b in boxes):
                matched = True
                break
        if cache is not None:
            if len(cache) >= 16:
                cache.clear()
            cache[key] = matched
        return matched

    def new_text_bubble(self, before, after, content):
        import cv2
        np = self.np
        rgb = np.asarray(after.convert("RGB"), dtype="int16")
        green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                 (rgb[:, :, 1] > rgb[:, :, 2]+10) & (rgb[:, :, 1] > 120))
        s = self.ui_scale()
        k = max(3, round(3*s)) | 1
        mask = cv2.morphologyEx(green.astype("uint8"), cv2.MORPH_CLOSE,
                                np.ones((k, k), dtype="uint8"))
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
        for x, y, w, h, area in sorted(stats[1:count], key=lambda r: r[1]+r[3], reverse=True):
            if area < 120*s*s or w < 12*s or h < 12*s:
                continue
            if after.width-(x+w) > 80*s or after.height-(y+h) > 150*s:
                continue  # newest right-aligned outgoing messages only
            pad = round(3*s)
            bounds = (max(0, x-pad), max(0, y-pad), min(after.width, x+w+pad),
                      min(after.height, y+h+pad))
            if self.send_failure_near(after, (x, y, x+w, y+h)):
                continue
            old = np.asarray(before.crop(bounds).convert("RGB"), dtype="int16")
            new = np.asarray(after.crop(bounds).convert("RGB"), dtype="int16")
            if float((abs(old-new).max(axis=2) > 25).mean()) < .08:
                continue
            bubble = after.crop(bounds)
            # Scrolling can move an old message into the latest position.
            # Require an increase in matching visible bubbles.
            if (not self.same_glyphs(bubble, bubble) or
                self.matching_bubble_count(after, bubble) <= self.matching_bubble_count(before, bubble)):
                continue
            draft = getattr(self, "_prepared_draft", None)
            if draft is not None and self.same_glyphs(draft, bubble):
                return True
            if self.bubble_text_matches(bubble, content):
                return True
        return False

    def new_text_bubble_by_ocr(self, before, after, content):
        """Independent OCR route for outgoing text when bubble segmentation fails."""
        np = getattr(self, "np", None)
        if np is None:
            return False
        expected = normalize(content)
        if not expected:
            return False
        s = self.ui_scale()
        cache = getattr(self, "_ocr_message_cache", None)
        if cache is None:
            self._ocr_message_cache = cache = {}

        def matches(image):
            key = (expected, image.size, hash(image.tobytes()))
            if key in cache:
                return cache[key]
            found = []
            for box in self.recognize(image):
                if box.score < .82 or normalize(box.text) != expected or box.x < image.width*.4:
                    continue
                bounds = (max(0, round(box.x-8*s)), max(0, round(box.y-8*s)),
                          min(image.width, round(box.right+8*s)), min(image.height, round(box.bottom+8*s)))
                rgb = np.asarray(image.crop(bounds).convert("RGB"), dtype="int16")
                green = ((rgb[:, :, 1] > rgb[:, :, 0]+18) &
                         (rgb[:, :, 1] > rgb[:, :, 2]+10) & (rgb[:, :, 1] > 120))
                if green.size and float(green.mean()) >= .10:
                    found.append(bounds)
            if len(cache) >= 8:
                cache.clear()
            cache[key] = found
            return found

        try:
            old, new = matches(before), matches(after)
            if len(new) <= len(old):
                return False
            for bounds in new:
                if after.height-bounds[3] > 180*s or self.send_failure_near(after, bounds):
                    continue
                a = np.asarray(before.crop(bounds).convert("RGB"), dtype="int16")
                b = np.asarray(after.crop(bounds).convert("RGB"), dtype="int16")
                if float((abs(a-b).max(axis=2) > 25).mean()) > .08:
                    return True
        except Exception:
            return False
        return False

    def match_image_change(self, before, after, path, outgoing=False):
        """Find the supplied image at a rendered size in a changed region."""
        import cv2
        from PIL import Image
        np = self.np
        if before.size != after.size:
            return False
        with Image.open(path) as source:
            rgba = source.convert("RGBA")
            flattened = Image.new("RGB", rgba.size, "white")
            flattened.paste(rgba, mask=rgba.getchannel("A"))
            original = np.asarray(flattened)
        h, w = original.shape[:2]
        s = self.ui_scale()
        factor = min(1, 700/after.width)
        twidth, theight = max(1, round(after.width*factor)), max(1, round(after.height*factor))
        target = cv2.resize(np.asarray(after.convert("RGB")), (twidth, theight), interpolation=cv2.INTER_AREA)
        old = cv2.resize(np.asarray(before.convert("RGB")), (twidth, theight), interpolation=cv2.INTER_AREA)
        gray = cv2.cvtColor(target, cv2.COLOR_RGB2GRAY)
        old_gray = cv2.cvtColor(old, cv2.COLOR_RGB2GRAY)
        original_gray = cv2.cvtColor(original, cv2.COLOR_RGB2GRAY)
        lengths = [max(w, h)*factor]
        lengths.extend(float(n)*s*factor for n in np.geomspace(30, 600, 28))
        max_length = min(twidth*max(w, h)/w, theight*max(w, h)/h)
        lengths = [length for length in lengths if length <= max_length]
        coarse_count, best_score, best_length = len(lengths), -1, None
        seen = set()
        for index, length in enumerate(lengths):
            ratio = length/max(w, h)
            tw, th = max(1, round(w*ratio)), max(1, round(h*ratio))
            if (tw, th) in seen or min(tw, th) < 8 or tw > twidth or th > theight:
                continue
            seen.add((tw, th))
            template = cv2.resize(original_gray, (tw, th), interpolation=cv2.INTER_AREA)
            flat = float(template.std()) < 5
            expected_rgb = cv2.resize(original, (tw, th), interpolation=cv2.INTER_AREA)
            def similarity(source, source_gray):
                if flat:
                    error = cv2.matchTemplate(source, expected_rgb, cv2.TM_SQDIFF)
                    return 1 - np.sqrt(np.maximum(error, 0)/(tw*th*3))/255
                return cv2.matchTemplate(source_gray, template, cv2.TM_CCOEFF_NORMED)
            scores = similarity(target, gray)
            valid = np.ones(scores.shape, dtype=bool)
            if outgoing:
                yy, xx = np.indices(scores.shape)
                valid &= (twidth-(xx+tw) <= 80*s*factor)
                valid &= (theight-(yy+th) <= 150*s*factor)
            ranked = np.where(valid, scores, -1).astype("float32")
            score = float(ranked.max())
            if score > best_score:
                best_score, best_length = score, length
            if index == coarse_count-1 and best_length is not None:
                lengths.extend(best_length*r for r in (.96, .98, 1.02, 1.04))
            for _ in range(4):
                _, score, _, (x, y) = cv2.minMaxLoc(ranked)
                if score < (.96 if flat else .80):
                    break
                patch = target[y:y+th, x:x+tw].astype("int16")
                prior = old[y:y+th, x:x+tw].astype("int16")
                expected = expected_rgb.astype("int16")
                changed = float((abs(patch-prior).max(axis=2) > 25).mean()) > .08
                color_match = float(abs(patch-expected).mean()) < (12 if flat else 45)
                if changed and color_match:
                    if outgoing:
                        bounds = tuple(round(v/factor) for v in (x, y, x+tw, y+th))
                        if self.send_failure_near(after, bounds):
                            return False
                        # A moved old image must not count as a new send.
                        threshold = max(.78, score-.06)
                        old_scores = similarity(old, old_gray)
                        kernel = np.ones((max(3, th//2), max(3, tw//2)), dtype="uint8")
                        def peaks(values):
                            values = np.where(valid, values, -1).astype("float32")
                            return int(((values >= threshold) &
                                        (values >= cv2.dilate(values, kernel)-1e-6)).sum())
                        if peaks(scores) <= peaks(old_scores):
                            return False
                    return True
                ranked[max(0, y-th//2):y+th//2+1, max(0, x-tw//2):x+tw//2+1] = -1
        return False

    def new_image_message(self, before, after, path):
        return self.match_image_change(before, after, path, outgoing=True)

    def submission_preflight(self, baseline, name, kind, content):
        self.verify_header(name)
        image = self.capture()
        draft = self.draft_crop(image)
        if kind == "text":
            matched, score, length = self.check_text_draft(draft, content)
            if not matched:
                self.save_draft_diagnostic(content, score, length)
                raise DraftReviewNeeded("点击前无法再次核对文字草稿，未发送。", draft.copy())
        else:
            self._image_preview_cache = None
            if not (self.image_present(baseline, draft) and self.image_preview_matches(image, content)):
                raise DraftReviewNeeded("点击前图片预览已变化，未点击发送。", draft.copy())
        # Validate copying the actual, already-checked draft before trusting
        # an unchanged clipboard as evidence of an empty editor.
        verified = getattr(self, "_editor_copy_verified", set())
        if kind not in verified and not (kind == "text" and
                getattr(self, "_last_text_check_method", "") == "visible_content"):
            result = self.editor_copy_probe(kind, content)
            self._last_copy_probe = result
            if kind == "text" and result == "content":
                raise DraftReviewNeeded("复制的文字与发送内容不同，未发送。", draft.copy())
            if result == "matched":
                self._editor_copy_verified = verified | {kind}
            image = self.capture()
            self.verify_header(name)
            draft = self.draft_crop(image)
            if kind == "text":
                if not self.check_text_draft(draft, content)[0]:
                    raise DraftReviewNeeded("核验剪贴板后文字草稿发生变化，未发送。", draft.copy())
            else:
                self._image_preview_cache = None
                if not (self.image_present(baseline, draft) and self.image_preview_matches(image, content)):
                    raise DraftReviewNeeded("核验剪贴板后图片预览发生变化，未发送。", draft.copy())
        self._prepared_draft = draft.copy() if kind == "text" else None
        self._prepared_editor = draft.copy()
        # Trust an empty UIA value only after this editor has exposed a
        # visibly verified draft as nonempty.
        self._uia_validated = (self.uia_editor_state(force=True) == "nonempty" and
                               (getattr(self, "_uia_empty_seen", False) or
                                getattr(self, "_uia_validated", False)))
        self.verify_send_button(image)
        area = self.message_area(image, full=kind == "image")
        before = image.crop(area)
        self.guard()
        return area, before

    def submit(self, baseline, name, kind, content):
        try:
            area, before = self.submission_preflight(baseline, name, kind, content)
        except DraftReviewNeeded:
            raise
        except DriverError as exc:
            raise NotSentError(f"发送前检查未通过，尚未点击发送。{exc}") from exc
        self.click(self.point(6))
        self._last_sent_kind = kind
        self._bubble_ocr_cache = {}
        last_image_key, last_image_match = None, False
        confirmed_frames = 0
        draft_empty = False
        review_send = getattr(self.control, "review_send", None)
        for attempt in range(24):
            self.control.wait(.5)
            image = self.capture()
            draft_empty = self.editor_cleared(baseline, self.draft_crop(image))
            if not draft_empty and attempt in (2, 8, 16, 23):
                if kind in getattr(self, "_editor_copy_verified", set()):
                    self.verify_header(name)
                    draft_empty = self.confirm_editor_copy_empty()
                    image = self.capture()
            after = image.crop(area)
            if kind == "text" and (self.new_text_bubble(before, after, content) or
                                    self.new_text_bubble_by_ocr(before, after, content)):
                confirmed_frames += 1
                if confirmed_frames >= 2:
                    self.remember_sent_handoff(name, baseline)
                    return "自动确认" if draft_empty else "已确认新文字气泡"
                continue
            if kind == "image":
                key = hash(after.tobytes())
                if key != last_image_key:
                    last_image_match = self.new_image_message(before, after, content)
                    last_image_key = key
                if last_image_match:
                    confirmed_frames += 1
                else:
                    confirmed_frames = 0
                if confirmed_frames >= 2:
                    self.remember_sent_handoff(name, baseline)
                    return "自动确认" if draft_empty else "已确认新图片气泡"
                continue
            confirmed_frames = 0
        # A failed visual check never triggers another send. Let the user
        # inspect the actual conversation and editor before continuing.
        bubble_seen = False
        if kind == "text":
            after = image.crop(area)
            bubble_seen = (self.new_text_bubble(before, after, content) or
                           self.new_text_bubble_by_ocr(before, after, content))
        try:
            folder = Path(__file__).resolve().parent / "diagnostics"
            folder.mkdir(exist_ok=True)
            (folder / "latest-send.json").write_text(json.dumps({
                "kind": kind, "draft_appeared_empty": bool(draft_empty),
                "matching_text_bubble_in_last_frame": bubble_seen if kind == "text" else None,
                "editor_method": getattr(self, "_last_editor_method", "unavailable"),
                "uia_state": getattr(self, "_last_uia_state", "unavailable"),
                "uia_validated": bool(getattr(self, "_uia_validated", False)),
                "copy_verified_kinds": sorted(getattr(self, "_editor_copy_verified", set())),
                "last_copy_probe": getattr(self, "_last_copy_probe", "not_attempted"),
                "draft_bounds": self._draft_bounds, "message_bounds": area,
                "window_size": [image.width, image.height], "dpi_scale": self.ui_scale(),
            }, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
        s = self.ui_scale()
        _, sy = self.point(6)
        top = max(0, self._draft_bounds[1]-round(350*s))
        review = image.crop((max(0, self.point(3)[0]), top, image.width,
                             min(image.height, sy+round(25*s))))
        if not draft_empty:
            reason = "输入区未确认清空，需人工核实。"
        elif kind == "text":
            reason = "未能连续确认匹配的新文字气泡，需人工核实。"
        else:
            reason = "未能确认新图片消息，需人工核实。"
        if review_send and review_send(name, kind):
            self.activate()
            self.verify_header(name)
            fresh = self.draft_crop(self.capture())
            if (self.uia_editor_state(force=True) == "nonempty" and
                    getattr(self, "_uia_validated", False)):
                return PendingSend("人工核实后输入区仍显示有内容，需再次核实。", False, review)
            self._manual_editor = (name, self._draft_bounds, fresh.copy())
            return "人工确认"
        if draft_empty:
            self.remember_empty_editor(name, baseline)
        return PendingSend(reason, draft_empty, review)
