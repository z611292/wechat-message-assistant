"""Write immediate clipboard data using a real, hidden owner window.

Create and destroy the window on the calling thread. Windows owns the
allocated clipboard data after SetClipboardData succeeds.
"""
from contextlib import contextmanager
import time


@contextmanager
def clipboard_data(fmt, value):
    import win32api
    import win32clipboard as cb
    import win32gui

    owner = win32gui.CreateWindowEx(
        0, "STATIC", "WeChatAssistantClipboardOwner", 0,
        0, 0, 0, 0, 0, 0, win32api.GetModuleHandle(None), None)
    opened = False
    try:
        for attempt in range(12):
            try:
                cb.OpenClipboard(owner)
                opened = True
                break
            except Exception:
                if attempt == 11:
                    raise
                time.sleep(.08)
        try:
            cb.EmptyClipboard()
            if fmt == cb.CF_UNICODETEXT:
                cb.SetClipboardText(value, cb.CF_UNICODETEXT)
            else:
                cb.SetClipboardData(fmt, value)
        finally:
            cb.CloseClipboard()
            opened = False
        # Keep the owner alive until the target application has read the data.
        yield owner
    finally:
        try:
            if opened:
                cb.CloseClipboard()
        finally:
            win32gui.DestroyWindow(owner)


def write_clipboard(fmt, value):
    with clipboard_data(fmt, value):
        pass


def clipboard_snapshot(include_image=False):
    """Read clipboard metadata in memory. Return None when it is busy."""
    import win32clipboard as cb
    for _ in range(8):
        try:
            cb.OpenClipboard()
        except Exception:
            time.sleep(.05)
            continue
        try:
            text = (cb.GetClipboardData(cb.CF_UNICODETEXT)
                    if cb.IsClipboardFormatAvailable(cb.CF_UNICODETEXT) else None)
            image = False
            if include_image:
                formats = (cb.CF_BITMAP, cb.CF_DIB, cb.CF_DIBV5,
                           cb.RegisterClipboardFormat("PNG"))
                image = any(cb.IsClipboardFormatAvailable(f) for f in formats)
                if not image:
                    html = cb.RegisterClipboardFormat("HTML Format")
                    if cb.IsClipboardFormatAvailable(html):
                        data = cb.GetClipboardData(html)
                        image = b"<img" in data.lower() if isinstance(data, bytes) else "<img" in str(data).lower()
            return cb.GetClipboardSequenceNumber(), text, image
        except Exception:
            return None
        finally:
            cb.CloseClipboard()
    return None


def clipboard_image_matches(path):
    """Check that copying the selected image yielded the intended picture."""
    from PIL import Image, ImageChops, ImageGrab, ImageStat
    try:
        copied = ImageGrab.grabclipboard()
        if not isinstance(copied, Image.Image):
            return False
        with Image.open(path) as source:
            def flatten(im):
                rgba = im.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                return rgb
            expected, actual = flatten(source), flatten(copied)
            if abs(expected.width/expected.height - actual.width/actual.height) > .03*expected.width/expected.height:
                return False
            size = (64, 64)
            difference = ImageChops.difference(expected.resize(size), actual.resize(size))
            return max(ImageStat.Stat(difference).mean) <= 20
    except (OSError, ValueError, ZeroDivisionError):
        return False
