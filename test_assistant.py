import unittest
from unittest.mock import MagicMock, patch

from batch import run_batch
from logic import Box, SearchResult, exact_candidates, normalize, parse_contacts, parse_names
from wechat_driver import DraftReviewNeeded, DriverError, MatchError, NotSentError, PendingSend, WeChatDriver


def box(text, y, x=55, score=.99):
    return Box(text, score, x, y, x+80, y+18)


class ContactTests(unittest.TestCase):
    def test_voice_placeholder_is_not_a_draft(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, object()
        driver.ui_scale = lambda: 1.5
        driver.uia_editor_state = lambda: "unavailable"
        driver.recognize = lambda image: [Box("长按鼠标 语音输入", .99, 12, 8, 200, 40)]
        blank = Image.new("RGB", (700, 95), (250, 250, 250))
        hint = blank.copy()
        ImageDraw.Draw(hint).rectangle((20, 15, 195, 34), fill=(202, 202, 206))
        self.assertTrue(driver.initial_editor_empty(hint))
        self.assertTrue(driver.editor_cleared(blank, hint))
        self.assertTrue(driver.draft_cleared(hint, blank))
        prepared = blank.copy()
        ImageDraw.Draw(prepared).rectangle((20, 15, 90, 34), fill="#222222")
        self.assertTrue(driver.editor_clear_after_sent(hint, prepared, hint))
        self.assertFalse(driver.editor_clear_after_sent(hint, prepared, prepared))
        occupied = hint.copy()
        ImageDraw.Draw(occupied).rectangle((250, 15, 310, 35), fill="#222222")
        self.assertFalse(driver.initial_editor_empty(occupied))
        self.assertFalse(driver.editor_clear_after_sent(hint, prepared, occupied))

    def test_unrecognized_or_dark_placeholder_is_preserved(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, object()
        driver.ui_scale = lambda: 1
        driver.uia_editor_state = lambda: "unavailable"
        driver.recognize = lambda image: [Box("其他内容", .99, 10, 5, 150, 30)]
        frame = Image.new("RGB", (600, 80), (250, 250, 250))
        ImageDraw.Draw(frame).rectangle((12, 10, 140, 25), fill=(202, 202, 206))
        self.assertIs(driver.without_editor_placeholder(frame), frame)
        self.assertFalse(driver.initial_editor_empty(frame))
        driver.recognize = lambda image: [Box("长按鼠标语音输入", .99, 10, 5, 150, 30)]
        ImageDraw.Draw(frame).rectangle((12, 10, 140, 25), fill="#222222")
        self.assertIs(driver.without_editor_placeholder(frame), frame)
        self.assertFalse(driver.initial_editor_empty(frame))

    def test_real_ocr_voice_placeholder(self):
        from pathlib import Path
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        if not font_path.exists():
            self.skipTest("Windows Chinese font unavailable")
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from rapidocr_onnxruntime import RapidOCR
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, RapidOCR()
        driver.ui_scale = lambda: 1.5
        driver.uia_editor_state = lambda: "unavailable"
        frame = Image.new("RGB", (700, 95), (250, 250, 250))
        ImageDraw.Draw(frame).text((20, 8), "长按鼠标 语音输入",
                                   font=ImageFont.truetype(str(font_path), 22), fill=(202, 202, 206))
        self.assertTrue(driver.initial_editor_empty(frame))

    def test_uia_probe_timeout_and_disabled_are_safe(self):
        import subprocess
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.hwnd, driver.rect = 12, (0, 0, 1704, 1087)
        driver._draft_bounds = (490, 870, 1550, 950)
        driver.proc = MagicMock()
        driver.proc.GetWindowThreadProcessId.return_value = (1, 42)
        driver.ui_scale = lambda: 1.5
        with patch("wechat_driver.subprocess.run", side_effect=subprocess.TimeoutExpired("probe", 2.5)):
            self.assertEqual(driver.uia_editor_state(force=True), "unavailable")
        driver.use_uia = False
        with patch("wechat_driver.subprocess.run") as run:
            self.assertEqual(driver.uia_editor_state(force=True), "unavailable")
            run.assert_not_called()

    def test_editor_methods_and_uia_validation(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        image = Image.new("RGB", (700, 90), "white")
        driver.uia_editor_state = lambda: "empty"
        driver.text_editor_clear = lambda *args: False
        driver.editor_empty_by_content = lambda *args: False
        driver._uia_validated = False
        self.assertFalse(driver.editor_cleared(image, image))
        driver._uia_validated = True
        self.assertTrue(driver.editor_cleared(image, image))
        driver.uia_editor_state = lambda: "nonempty"
        driver.text_editor_clear = lambda *args: True
        self.assertFalse(driver.editor_cleared(image, image))
        driver.uia_editor_state = lambda: "unavailable"
        driver.text_editor_clear = lambda *args: False
        driver.editor_empty_by_content = lambda *args: True
        self.assertTrue(driver.editor_cleared(image, image))

    def test_content_check_ignores_outline_but_rejects_draft(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        frame = Image.new("RGB", (1060, 90), "#f8f8f8")
        draw = ImageDraw.Draw(frame)
        draw.rectangle((0, 0, 1059, 89), outline="#888888", width=2)
        draw.line((15, 20, 15, 42), fill="#222222", width=2)
        self.assertTrue(driver.editor_empty_by_content(frame))
        draw.rectangle((45, 20, 90, 40), fill="#222222")
        self.assertFalse(driver.editor_empty_by_content(frame))

    def test_ocr_route_requires_new_outgoing_text(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        before = Image.new("RGB", (700, 300), "white")
        after = before.copy()
        ImageDraw.Draw(after).rectangle((600, 245, 665, 275), fill="#95ec69")
        driver.recognize = lambda image: ([Box("hello", .99, 610, 250, 650, 268)]
                                          if image.getpixel((605, 250)) != (255, 255, 255) else [])
        self.assertTrue(driver.new_text_bubble_by_ocr(before, after, "hello"))
        self.assertFalse(driver.new_text_bubble_by_ocr(after, after, "hello"))
        self.assertFalse(driver.new_text_bubble_by_ocr(before, after, "other"))

    def test_recent_and_contact_matches_are_both_listed(self):
        items = [
            box("最常使用", 0, 20), box("张嘉城", 35, 75),
            box("联系人", 80, 20),
            Box("张嘉城", .99, 75, 115, 120, 133),
            Box("大", .98, 121, 114, 136, 132),
            box("群聊", 160, 20), box("张嘉城群", 190, 75),
        ]
        result = parse_contacts(items, "张嘉城")
        self.assertTrue(result.complete)
        self.assertEqual([b.text for b in result.candidates], ["张嘉城", "张嘉城大"])
        self.assertEqual([b.section for b in result.candidates], ["最常使用", "联系人"])

    def test_recent_only_does_not_include_groups(self):
        result = parse_contacts([box("最近使用", 0, 20), box("张三", 35, 75),
                                 box("群聊", 80, 20), box("张三群", 110, 75)], "张三")
        self.assertEqual([b.text for b in result.candidates], ["张三"])

    def test_pasted_names(self):
        self.assertEqual(parse_names(" 张三\n\n李四\n张三\nＡＢＣ\nabc "), ["张三", "李四", "ＡＢＣ"])
        self.assertEqual(normalize(" 张 三 "), "张三")

    def test_sections_are_not_mixed(self):
        result = parse_contacts([box("功能", 0, 10), box("文件传输助手", 25),
                                 box("联系人", 55, 10), box("张三", 80),
                                 box("张三同学", 110), box("群聊", 140, 10),
                                 box("张三群", 165)])
        self.assertTrue(result.complete)
        self.assertEqual([b.text for b in result.candidates], ["张三", "张三同学"])
        self.assertEqual(len(exact_candidates(result, "张三")), 1)

    def test_old_crop_and_background_text(self):
        result = parse_contacts([
            box("联系人", 15, 19), box("张嘉豪", 62, 65),
            box("群聊", 111, 18), box("张嘉豪群", 150, 65),
            box("其他联系人", 220, 65)], "张嘉豪")
        self.assertTrue(result.complete)
        self.assertEqual([b.text for b in result.candidates], ["张嘉豪"])

    def test_unmatched_display_name_requires_review(self):
        result = parse_contacts([box("联系人", 15, 19), box("张三", 62, 65)],
                                "zhangsan")
        self.assertFalse(result.complete)
        self.assertEqual(result.candidates[0].text, "张三")

    def test_unknown_heading_and_low_confidence_fail_closed(self):
        self.assertFalse(parse_contacts([box("张三", 20)]).complete)
        result = parse_contacts([box("联系人", 0, 10), box("张三", 30),
                                 box("模糊", 60, score=.5)])
        self.assertFalse(result.complete)

    def test_truncated_and_duplicate(self):
        result = parse_contacts([box("联系人", 0, 10), box("张三", 30),
                                 box("查看更多", 60)])
        self.assertFalse(result.complete)
        duplicate = SearchResult([box("张三", 30), box("张三", 60)], True, "")
        self.assertEqual(len(exact_candidates(duplicate, "张三")), 2)

    def test_file_helper_is_explicit_only(self):
        items = [box("功能", 0, 10), box("文件传输助手", 30),
                 box("聊天记录", 60, 10)]
        self.assertFalse(parse_contacts(items).complete)
        self.assertTrue(parse_contacts(items, "文件传输助手").complete)
        self.assertFalse(parse_contacts(items, "文件").complete)

    def test_draft_checks(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        blank = Image.new("RGB", (400, 100), "white")
        draft = blank.copy()
        ImageDraw.Draw(draft).rectangle((5, 5, 100, 30), fill="black")
        self.assertTrue(driver.blank(blank))
        self.assertFalse(driver.blank(draft))
        self.assertTrue(driver.changed(blank, draft))
        self.assertFalse(driver.changed(blank, blank))
        self.assertTrue(driver.image_present(blank, draft))
        cursor = blank.copy()
        ImageDraw.Draw(cursor).line((5, 5, 5, 20), fill="black")
        self.assertFalse(driver.image_present(blank, cursor))

    def test_blinking_caret_is_empty_but_text_is_not(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        image = Image.new("RGB", (600, 80), "#f8f8f8")
        ImageDraw.Draw(image).line((3, 4, 3, 22), fill="#07c160", width=2)
        self.assertTrue(driver.blank(image))
        ImageDraw.Draw(image).rectangle((15, 5, 27, 17), fill="#222222")
        self.assertFalse(driver.blank(image))

    def test_cleared_editor_uses_verified_background(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        baseline = Image.new("RGB", (700, 85), "#f8f8f8")
        ImageDraw.Draw(baseline).line((0, 0, 699, 0), fill="#999999", width=2)
        cleared = baseline.copy()
        ImageDraw.Draw(cleared).line((10, 8, 10, 30), fill="#07c160", width=2)
        self.assertFalse(driver.blank(cleared))
        self.assertTrue(driver.draft_cleared(baseline, cleared))
        text = cleared.copy()
        ImageDraw.Draw(text).rectangle((25, 10, 55, 26), fill="#222222")
        self.assertFalse(driver.draft_cleared(baseline, text))
        image = cleared.copy()
        ImageDraw.Draw(image).rectangle((25, 10, 120, 70), fill="#65a7df")
        self.assertFalse(driver.draft_cleared(baseline, image))
        self.assertFalse(driver.draft_cleared(baseline, cleared.crop((0, 0, 600, 85))))

    def test_cleared_editor_ignores_focus_outline_and_black_caret(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        baseline = Image.new("RGB", (1060, 86), "#f8f8f8")
        focused = baseline.copy()
        draw = ImageDraw.Draw(focused)
        draw.rectangle((0, 0, 1059, 85), outline="#07c160", width=2)
        draw.line((12, 14, 12, 37), fill="#222222", width=2)
        self.assertTrue(driver.draft_cleared(baseline, focused))
        draw.rectangle((25, 15, 70, 32), fill="#222222")
        self.assertFalse(driver.draft_cleared(baseline, focused))

    def test_text_editor_clear_rejects_text_and_image(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        baseline = Image.new("RGB", (1060, 86), "#f8f8f8")
        focused = baseline.copy()
        draw = ImageDraw.Draw(focused)
        draw.rectangle((0, 0, 1059, 85), outline="#07c160", width=2)
        draw.line((12, 14, 12, 37), fill="#222222", width=2)
        self.assertTrue(driver.text_editor_clear(baseline, focused))
        draw.rectangle((40, 18, 80, 35), fill="#222222")
        self.assertFalse(driver.text_editor_clear(baseline, focused))
        focused = baseline.copy()
        ImageDraw.Draw(focused).rectangle((40, 18, 150, 65), fill="#65a7df")
        self.assertFalse(driver.text_editor_clear(baseline, focused))

    def test_message_area_includes_right_edge_of_window(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.ui_scale = lambda: 1.5
        driver.point = lambda index: (506, 60) if index == 3 else (1618, 1019)
        driver._draft_bounds = (483, 868, 1550, 953)
        area = driver.message_area(Image.new("RGB", (1704, 1087)))
        self.assertGreaterEqual(area[2], 1680)
        self.assertEqual(area[3], 860)

    def test_text_draft_requires_whole_message(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver.recognize = lambda image, factor=1: [box("测试消息", 0)]
        image = Image.new("RGB", (700, 80), "white")
        self.assertFalse(driver.check_text_draft(image, "测试消息")[0])
        ImageDraw.Draw(image).rectangle((12, 8, 65, 22), fill="#222222")
        self.assertTrue(driver.check_text_draft(image, "测试消息")[0])
        self.assertFalse(driver.check_text_draft(image, "测试消息请回复")[0])
        self.assertFalse(driver.check_text_draft(image, "测试消失")[0])

    def test_prepare_waits_for_text_instead_of_first_pixel_change(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        image = Image.new("RGB", (100, 50), "white")
        driver.control = FakeControl()
        driver.verify_header = lambda name: None
        driver.capture = lambda: image
        driver.draft_bounds = lambda image: (0, 0, 100, 50)
        driver.draft_crop = lambda image: image
        driver.initial_editor_empty = lambda image: True
        driver.ui_scale = lambda: 1
        driver.click = lambda point: None
        driver.paste_text = lambda content: None
        driver.verify_send_button = lambda image: None
        checks = iter([(False, 0, 0), (False, .5, 2), (True, 1, 4)])
        driver.check_text_draft = lambda image, content: next(checks)
        driver.prepare("测试联系人", "text", "测试消息")
        with self.assertRaises(StopIteration):
            next(checks)

    def test_real_ocr_on_simulated_draft(self):
        from pathlib import Path
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        if not font_path.exists():
            self.skipTest("Windows Chinese font unavailable")
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from rapidocr_onnxruntime import RapidOCR
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, RapidOCR()
        driver.ui_scale = lambda: 1.5
        image = Image.new("RGB", (1050, 120), "#f8f8f8")
        ImageDraw.Draw(image).text((12, 8), "我买了东西回家的时候记得帮我拿",
                                   font=ImageFont.truetype(str(font_path), 22), fill="#191919")
        matched, score, length = driver.check_text_draft(image, "我买了东西回家的时候记得帮我拿")
        self.assertTrue(matched, (score, length))
        self.assertFalse(driver.check_text_draft(image, "这是另一条消息")[0])

    def test_new_bubble_requires_visual_change_and_matching_text(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver.recognize = lambda image, factor=1: [Box("text", .99, 1, 1, 20, 10)]
        before = Image.new("RGB", (700, 300), "#f5f5f5")
        after = before.copy()
        ImageDraw.Draw(after).rounded_rectangle((600, 200, 664, 234), radius=5, fill="#95ec69")
        ImageDraw.Draw(after).text((610, 210), "text", fill="#222222")
        self.assertTrue(driver.new_text_bubble(before, after, "text"))
        self.assertFalse(driver.new_text_bubble(before, after, "different"))
        self.assertFalse(driver.new_text_bubble(after, after, "text"))

    def test_short_sent_message_uses_glyphs_and_rejects_moved_old_bubble(self):
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from pathlib import Path
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        if not font_path.exists():
            self.skipTest("Windows font unavailable")
        font = ImageFont.truetype(str(font_path), 22)
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        driver.recognize = lambda image, factor=1: []
        draft = Image.new("RGB", (500, 80), "#f8f8f8")
        ImageDraw.Draw(draft).text((10, 8), "6", font=font, fill="#191919")
        driver._prepared_draft = draft
        different = Image.new("RGB", (500, 80), "#f8f8f8")
        ImageDraw.Draw(different).text((10, 8), "8", font=font, fill="#191919")
        self.assertFalse(driver.same_glyphs(draft, different))
        blank = Image.new("RGB", (700, 300), "#f5f5f5")
        def bubble_at(y):
            image = blank.copy()
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((620, y, 670, y+43), radius=7, fill="#95ec69")
            draw.text((635, y+7), "6", font=font, fill="#191919")
            return image
        latest = bubble_at(245)
        self.assertTrue(driver.new_text_bubble(blank, latest, "6"))
        self.assertFalse(driver.new_text_bubble(bubble_at(100), latest, "6"))
        self.assertFalse(driver.new_text_bubble(latest, latest, "6"))
        ImageDraw.Draw(latest).ellipse((598, 257, 611, 270), fill="#fa5151")
        self.assertFalse(driver.new_text_bubble(blank, latest, "6"))

    def test_real_ocr_on_simulated_sent_bubble(self):
        from pathlib import Path
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        if not font_path.exists():
            self.skipTest("Windows Chinese font unavailable")
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from rapidocr_onnxruntime import RapidOCR
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, RapidOCR()
        driver.ui_scale = lambda: 1
        before = Image.new("RGB", (700, 300), "#f5f5f5")
        after = before.copy()
        draw = ImageDraw.Draw(after)
        draw.rounded_rectangle((580, 220, 680, 255), radius=6, fill="#95ec69")
        draw.text((593, 225), "测试消息", font=ImageFont.truetype(str(font_path), 16), fill="#222222")
        self.assertTrue(driver.new_text_bubble(before, after, "测试消息"))

    def test_new_image_requires_matching_pixels_and_change(self):
        import io
        import numpy as np
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        rng = np.random.default_rng(7)
        source = Image.fromarray(rng.integers(0, 256, (40, 50, 3), dtype="uint8"))
        stream = io.BytesIO()
        source.save(stream, "PNG")
        stream.seek(0)
        before = Image.new("RGB", (350, 200), "white")
        after = before.copy()
        after.paste(source, (290, 130))
        self.assertTrue(driver.new_image_message(before, after, stream))
        stream.seek(0)
        self.assertFalse(driver.new_image_message(after, after, stream))

    def test_image_preview_requires_the_selected_image(self):
        import io
        import numpy as np
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        rng = np.random.default_rng(42)
        source = Image.fromarray(rng.integers(0, 256, (40, 50, 3), dtype="uint8"))
        stream = io.BytesIO()
        source.save(stream, "PNG")
        before = Image.new("RGB", (400, 240), "#f8f8f8")
        preview = before.copy()
        preview.paste(source.resize((100, 80)), (12, 120))
        self.assertTrue(driver.match_image_change(before, preview, stream))
        self.assertFalse(driver.match_image_change(preview, preview, stream))
        wrong = before.copy()
        wrong.paste(Image.fromarray(rng.integers(0, 256, (80, 100, 3), dtype="uint8")), (12, 120))
        self.assertFalse(driver.match_image_change(before, wrong, stream))

    def test_moved_old_image_is_not_a_new_send(self):
        import io
        import numpy as np
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        source = Image.fromarray(np.random.default_rng(8).integers(0, 256, (40, 50, 3), dtype="uint8"))
        stream = io.BytesIO()
        source.save(stream, "PNG")
        before = Image.new("RGB", (350, 200), "white")
        after = before.copy()
        before.paste(source, (290, 110))
        after.paste(source, (290, 145))
        self.assertFalse(driver.new_image_message(before, after, stream))

    def test_flat_color_image_and_existing_editor_content(self):
        import io
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        source = Image.new("RGB", (50, 40), "#e02965")
        stream = io.BytesIO()
        source.save(stream, "PNG")
        before = Image.new("RGB", (350, 200), "#f8f8f8")
        after = before.copy()
        after.paste(source, (290, 140))
        self.assertTrue(driver.new_image_message(before, after, stream))
        self.assertTrue(driver.initial_editor_empty(before))
        occupied = before.copy()
        ImageDraw.Draw(occupied).rectangle((15, 15, 65, 55), fill="#e02965")
        self.assertFalse(driver.initial_editor_empty(occupied))
        self.assertFalse(driver.editor_cleared(before, occupied))

    def test_image_after_text_and_consecutive_images(self):
        import io
        import numpy as np
        from PIL import Image, ImageDraw
        from batch import run_batch
        rng = np.random.default_rng(13)
        images = []
        for _ in range(2):
            source = Image.fromarray(rng.integers(0, 256, (40, 50, 3), dtype="uint8"))
            stream = io.BytesIO()
            source.save(stream, "PNG")
            images.append((source, stream))
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ocr = object()
        driver.recognize = lambda image: [Box("长按鼠标 语音输入", .99, 8, 8, 105, 32)]
        driver.ui_scale = lambda: 1
        driver.control = FakeControl()
        driver._verified_editor = None
        state = {"draft": None, "sent": []}
        def capture():
            frame = Image.new("RGB", (700, 400), "#f8f8f8")
            draw = ImageDraw.Draw(frame)
            draw.rectangle((100, 250, 650, 350), outline="#dddddd")
            if state["sent"]:
                last = state["sent"][-1]
                if isinstance(last, str):
                    draw.rectangle((600, 200, 640, 220), fill="#95ec69")
                else:
                    frame.paste(last, (620, 180))
            draft = state["draft"]
            if isinstance(draft, str):
                draw.rectangle((110, 270, 150, 285), fill="#222222")
            elif draft is not None:
                frame.paste(draft, (110, 270))
            else:
                draw.rectangle((112, 265, 195, 275), fill=(200, 200, 204))
            return frame
        def click(point):
            if point == (660, 370):
                state["sent"].append(state["draft"])
                state["draft"] = None
        def paste_image(stream):
            with Image.open(stream) as source:
                state["draft"] = source.convert("RGB").copy()
        driver.capture = capture
        driver.verify_header = lambda name: None
        driver.verify_send_button = lambda image: None
        driver.guard = lambda: None
        driver.point = lambda index: (660, 370) if index == 6 else (100, 20)
        driver.draft_bounds = lambda image: (100, 250, 650, 350)
        driver.image_preview_bounds = lambda image: (100, 180, 650, 350)
        driver.message_area = lambda image, full=False: (100, 10, 680, 230)
        driver.click = click
        driver.paste_text = lambda text: state.update(draft=text)
        driver.paste_image = paste_image
        driver.check_text_draft = lambda image, text: (True, 1, len(text))
        driver.new_text_bubble = lambda *args: True
        driver.open_exact = lambda name: None
        journal = []
        issues = run_batch(driver, ["a"], [("text", "hello")] +
                           [("image", stream) for _, stream in images],
                           FakeControl(), lambda *args: journal.append(args))
        self.assertEqual(issues, [])
        self.assertEqual(len(state["sent"]), 3)
        self.assertEqual(state["sent"][0], "hello")
        self.assertEqual(sum(row[2] == "已确认新消息气泡，输入区已清空" for row in journal), 3)

    def test_images_continue_when_normal_empty_check_fails(self):
        import io
        import numpy as np
        from PIL import Image, ImageDraw
        from batch import run_batch
        rng = np.random.default_rng(24)
        images = []
        for _ in range(2):
            stream = io.BytesIO()
            Image.fromarray(rng.integers(0, 256, (40, 50, 3), dtype="uint8")).save(stream, "PNG")
            images.append(stream)
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver.control = FakeControl()
        state = {"draft": None, "sent": []}
        def capture():
            frame = Image.new("RGB", (700, 400), "#f8f8f8")
            draw = ImageDraw.Draw(frame)
            draw.rectangle((100, 250, 650, 350), outline="#dddddd")
            if state["sent"]:
                last = state["sent"][-1]
                if isinstance(last, str):
                    draw.rectangle((600, 200, 640, 220), fill="#95ec69")
                else:
                    frame.paste(last, (620, 180))
            draft = state["draft"]
            if isinstance(draft, str):
                draw.rectangle((110, 270, 150, 285), fill="#222222")
            elif draft is not None:
                frame.paste(draft, (110, 270))
            return frame
        def click(point):
            if point == (660, 370):
                state["sent"].append(state["draft"])
                state["draft"] = None
        def paste_image(stream):
            with Image.open(stream) as source:
                state["draft"] = source.convert("RGB").copy()
        driver.capture, driver.click = capture, click
        driver.verify_header = driver.verify_send_button = driver.guard = lambda *args: None
        driver.point = lambda index: (660, 370) if index == 6 else (100, 20)
        driver.draft_bounds = lambda image: (100, 250, 650, 350)
        driver.image_preview_bounds = lambda image: (100, 180, 650, 350)
        driver.message_area = lambda image, full=False: (100, 10, 680, 230)
        driver.paste_text = lambda text: state.update(draft=text)
        driver.paste_image = paste_image
        driver.check_text_draft = lambda image, text: (True, 1, len(text))
        driver.new_text_bubble = lambda *args: True
        driver.open_exact = lambda name: None
        normal_check = driver.editor_cleared
        driver.editor_cleared = lambda *args: False if state["sent"] else normal_check(*args)
        journal = []
        issues = run_batch(driver, ["a"], [("text", "hello")] +
                           [("image", stream) for stream in images],
                           FakeControl(), lambda *args: journal.append(args))
        self.assertEqual(issues, [])
        self.assertEqual(len(state["sent"]), 3)
        self.assertTrue(any(row[2] == "已确认新文字气泡" for row in journal))
        self.assertEqual(sum(row[2] == "已确认新图片气泡" for row in journal), 2)

    def test_sent_handoff_rejects_remaining_or_new_draft(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1.5
        blank = Image.new("RGB", (1060, 90), "#f8f8f8")
        prepared = blank.copy()
        ImageDraw.Draw(prepared).rectangle((20, 20, 80, 36), fill="#222222")
        self.assertTrue(driver.editor_clear_after_sent(blank, prepared, blank))
        self.assertFalse(driver.editor_clear_after_sent(blank, prepared, prepared))
        other = blank.copy()
        ImageDraw.Draw(other).rectangle((120, 20, 180, 36), fill="#222222")
        self.assertFalse(driver.editor_clear_after_sent(blank, prepared, other))
        self.assertFalse(driver.editor_clear_after_sent(blank, blank, blank))

    def test_draft_bounds_include_first_characters(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.rect = (0, 0, 1124, 720)
        driver.ui_scale = lambda: 1
        driver.layout = {"points": [[.145, .077], [.078, .108], [.345, .437],
                                   [.294, .058], [.971, .774], [.322, .805], [.949, .942]]}
        image = Image.new("RGB", (1124, 720), "#eeeeee")
        ImageDraw.Draw(image).rectangle((328, 572, 1108, 704),
                                        fill="#f8f8f8", outline="#dcdcdc")
        left, top, right, bottom = driver.draft_bounds(image)
        self.assertLessEqual(left, 340)
        self.assertLessEqual(top, 583)
        self.assertGreater(top, 572)
        driver._draft_bounds = (left, top, right, bottom)
        baseline = driver.draft_crop(image)
        ImageDraw.Draw(image).rectangle((340, 584, 368, 598), fill="#222222")
        self.assertTrue(driver.changed(baseline, driver.draft_crop(image)))

    def test_search_region_expands_old_calibration(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.rect = (0, 0, 1124, 720)
        driver.layout = {"points": [[.145, .077], [.078, .108], [.345, .437]]}
        driver.ui_scale = lambda: 1
        crop, (x, y) = driver.search_region(Image.new("RGB", (1124, 720)))
        self.assertLess(x, 74)
        self.assertLess(y, 71)
        self.assertGreater(x+crop.width, 393)
        self.assertGreater(y+crop.height, 425)

    def test_search_outline_measures_dpi(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.hwnd, driver._detected_scale = np, 0, None
        driver.rect = (0, 0, 1704, 1087)
        driver.layout = {"points": [[247/1704, 84/1087]]}
        image = Image.new("RGB", (1704, 1087), "#eeeeee")
        ImageDraw.Draw(image).rounded_rectangle(
            (112, 64, 410, 105), radius=8, fill="white", outline="#07c160", width=2)
        self.assertTrue(driver.search_has_focus(image))
        self.assertAlmostEqual(driver.ui_scale(), 1.5, delta=.03)

    def test_search_outline_ignores_unrelated_green(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.hwnd, driver._detected_scale = np, 0, None
        driver.rect = (0, 0, 1704, 1087)
        driver.layout = {"points": [[247/1704, 84/1087]]}
        image = Image.new("RGB", (1704, 1087), "#eeeeee")
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((112, 64, 410, 105), radius=8, fill="white",
                               outline="#07c160", width=2)
        draw.rectangle((65, 120, 390, 140), fill="#07c160")
        self.assertTrue(driver.search_has_focus(image))
        self.assertAlmostEqual(driver.ui_scale(), 1.5, delta=.03)

    def test_real_ocr_on_simulated_wechat_results(self):
        from pathlib import Path
        font_path = Path("C:/Windows/Fonts/msyh.ttc")
        if not font_path.exists():
            self.skipTest("Windows Chinese font unavailable")
        import numpy as np
        from PIL import Image, ImageDraw, ImageFont
        from rapidocr_onnxruntime import RapidOCR
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np, driver.ocr = np, RapidOCR()
        driver.rect = (0, 0, 1124, 720)
        driver.layout = {"points": [[.145, .077], [.078, .108], [.345, .437]]}
        driver.ui_scale = lambda: 1
        image = Image.new("RGB", (1124, 720), "#eeeeee")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(str(font_path), 14)
        draw.rectangle((74, 71, 393, 425), fill="#f5f5f5")
        draw.rectangle((74, 103, 393, 165), fill="#e8e8e8")
        draw.text((84, 81), "联系人", font=font, fill="#777777")
        draw.text((128, 127), "张嘉豪", font=font, fill="#00a66b")
        draw.text((84, 177), "群聊", font=font, fill="#777777")
        draw.text((128, 217), "家人", font=font, fill="#222222")
        crop, _ = driver.search_region(image)
        boxes = driver.recognize(crop)
        result = parse_contacts(boxes, "张嘉豪")
        import json
        diagnostic = json.dumps([(b.text, round(b.score, 2), round(b.x), round(b.y)) for b in boxes])
        self.assertEqual([b.text for b in result.candidates], ["张嘉豪"], diagnostic)
        self.assertTrue(result.complete)

    def test_preview_selections(self):
        from app import App
        app = App.__new__(App)
        rows = []
        app.clear_table = lambda: None
        app.add_row = lambda *args: rows.append(args)
        class Status:
            def set(self, value):
                pass
        app.status = Status()
        app.show_results(["张三", "李"], [
            ("张三", SearchResult([box("张三", 20)], True, "")),
            ("李", SearchResult([box("李一", 20), box("李二", 50)], True, ""))])
        self.assertEqual([row[3] for row in rows], [True, False, False])


class FakeControl:
    def checkpoint(self):
        pass

    def wait(self, seconds):
        pass


class SendConfirmationTests(unittest.TestCase):
    def test_manual_review_never_reclicks(self):
        from PIL import Image
        image = Image.new("RGB", (700, 400), "white")
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.control = FakeControl()
        driver.control.review_send = MagicMock(return_value=True)
        driver.submission_preflight = lambda *args: ((100, 20, 650, 300), image.crop((100, 20, 650, 300)))
        driver.point = lambda index: (650, 370) if index == 6 else (100, 20)
        driver.click = MagicMock()
        driver.capture = lambda: image
        driver.draft_crop = lambda frame: frame
        driver.editor_cleared = lambda *args: False
        driver.new_text_bubble = lambda *args: False
        driver.ui_scale = lambda: 1
        driver._draft_bounds = (100, 300, 650, 350)
        driver.activate = MagicMock()
        driver.verify_header = MagicMock()
        driver.uia_editor_state = lambda force=False: "unavailable"
        with patch("pathlib.Path.mkdir"), patch("pathlib.Path.write_text"):
            result = driver.submit(image, "a", "text", "hello")
        self.assertEqual(result, "人工确认")
        driver.click.assert_called_once()
        driver.control.review_send.assert_called_once_with("a", "text")
        self.assertEqual(driver._manual_editor[:2], ("a", driver._draft_bounds))

    def test_text_fallback_requires_two_matching_bubble_frames(self):
        from PIL import Image
        image = Image.new("RGB", (700, 400), "white")
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.control = FakeControl()
        driver.submission_preflight = lambda *args: ((100, 20, 650, 300), image.crop((100, 20, 650, 300)))
        driver.point = lambda index: (650, 370)
        driver.click = MagicMock()
        driver.capture = lambda: image
        driver.draft_crop = lambda frame: frame
        driver._draft_bounds = (0, 0, 700, 400)
        driver.draft_cleared = lambda *args: False
        driver.text_editor_clear = lambda *args: True
        driver.new_text_bubble = MagicMock(return_value=True)
        self.assertEqual(driver.submit(image, "a", "text", "hello"), "自动确认")
        self.assertEqual(driver.new_text_bubble.call_count, 2)
        driver.click.assert_called_once()

    def test_confirmation_requires_cleared_editor_and_two_matching_frames(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        image = Image.new("RGB", (700, 400), "white")
        driver.control = FakeControl()
        driver.submission_preflight = lambda *args: ((100, 20, 650, 300), image.crop((100, 20, 650, 300)))
        driver.point = lambda index: (650, 370)
        driver.click = MagicMock()
        driver.capture = lambda: image
        driver.draft_crop = lambda frame: frame
        driver._draft_bounds = (0, 0, 700, 400)
        driver.editor_cleared = MagicMock(side_effect=[False, True, True])
        driver.new_text_bubble = MagicMock(return_value=True)
        self.assertEqual(driver.submit(image, "a", "text", "hello"), "自动确认")
        driver.click.assert_called_once()
        self.assertEqual(driver.new_text_bubble.call_count, 2)

    def test_unrecognized_send_requires_review_without_reclicking(self):
        import numpy as np
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        image = Image.new("RGB", (700, 400), "white")
        driver.control = FakeControl()
        driver.submission_preflight = lambda *args: ((100, 20, 650, 300), image.crop((100, 20, 650, 300)))
        clicks = []
        driver.click = lambda point: clicks.append(point)
        driver.point = lambda index: (650, 370) if index == 6 else (100, 20)
        driver.capture = lambda: image
        driver.draft_crop = lambda image: image
        driver.blank = lambda image: True
        driver.new_text_bubble = lambda *args: False
        driver.ui_scale = lambda: 1
        driver._draft_bounds = (100, 300, 650, 350)
        with patch("pathlib.Path.mkdir"), patch("pathlib.Path.write_text"):
            result = driver.submit(image, "a", "text", "hello")
        self.assertIsInstance(result, PendingSend)
        self.assertTrue(result.draft_empty)
        self.assertEqual(len(clicks), 1)

    def test_preflight_failure_never_clicks(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        def fail(*args):
            raise DriverError("草稿已变化")
        driver.submission_preflight = fail
        driver.click = MagicMock()
        with self.assertRaises(NotSentError):
            driver.submit(None, "a", "text", "hello")
        driver.click.assert_not_called()


class FakeDriver:
    def __init__(self, fail_submit=False):
        self.sent = []
        self.fail_submit = fail_submit

    def open_exact(self, name):
        if name == "ambiguous":
            raise MatchError("同名")

    def prepare(self, name, kind, content):
        return (kind, content)

    def submit(self, baseline, name, kind, content):
        self.sent.append((name, baseline[0]))
        if self.fail_submit:
            raise RuntimeError("状态不明")
        return "自动确认"


class BatchTests(unittest.TestCase):
    def test_preflight_failure_is_recorded_as_not_clicked(self):
        driver, journal = FakeDriver(), []
        def fail_preflight(*args):
            raise NotSentError("草稿已变化")
        driver.submit = fail_preflight
        with self.assertRaises(NotSentError):
            run_batch(driver, ["a"], [("text", "hello")], FakeControl(),
                      lambda *args: journal.append(args))
        self.assertEqual(journal[-1][2], "未点击发送")
        self.assertEqual(driver.sent, [])

    def test_pending_confirmation_continues_without_retry(self):
        driver, journal = FakeDriver(), []
        def submit(baseline, name, kind, content):
            driver.sent.append((name, kind))
            return PendingSend("未识别", True) if name == "a" else "自动确认"
        driver.submit = submit
        issues = run_batch(driver, ["a", "b"], [("text", "hello")], FakeControl(),
                           lambda *args: journal.append(args))
        self.assertEqual(driver.sent, [("a", "text"), ("b", "text")])
        self.assertEqual(len(issues), 1)
        self.assertTrue(issues[0].attempted)
        self.assertEqual(issues[0].name, "a")

    def test_uncleared_draft_skips_remaining_items_for_that_contact(self):
        driver, journal = FakeDriver(), []
        def submit(baseline, name, kind, content):
            driver.sent.append((name, kind))
            return PendingSend("未清空", False) if name == "a" else "自动确认"
        driver.submit = submit
        issues = run_batch(driver, ["a", "b"], [("text", "hello"), ("image", "x")],
                           FakeControl(), lambda *args: journal.append(args))
        self.assertEqual(driver.sent, [("a", "text"), ("b", "text"), ("b", "image")])
        self.assertEqual([i.attempted for i in issues], [True, False])

    def test_unverified_draft_is_not_sent_and_next_contact_continues(self):
        driver, journal = FakeDriver(), []
        def prepare(name, kind, content):
            if name == "a":
                raise DraftReviewNeeded("草稿无法核对")
            return kind, content
        driver.prepare = prepare
        issues = run_batch(driver, ["a", "b"], [("text", "hello")], FakeControl(),
                           lambda *args: journal.append(args))
        self.assertEqual(driver.sent, [("b", "text")])
        self.assertEqual(issues[0].status, "未点击发送")
        self.assertFalse(issues[0].attempted)

    def test_order_and_skip(self):
        driver, journal = FakeDriver(), []
        run_batch(driver, ["a", "ambiguous", "b"], [("image", "x"), ("text", "y")],
                  FakeControl(), lambda *args: journal.append(args))
        self.assertEqual(driver.sent, [("a", "image"), ("a", "text"), ("b", "image"), ("b", "text")])
        self.assertTrue(any(row[2] == "跳过，未点击发送" for row in journal))

    def test_unknown_stops_without_retry(self):
        driver, journal = FakeDriver(True), []
        with self.assertRaises(RuntimeError):
            run_batch(driver, ["a", "b"], [("text", "hello")],
                      FakeControl(), lambda *args: journal.append(args))
        self.assertEqual(driver.sent, [("a", "text")])
        self.assertEqual([row[2] for row in journal], ["准备点击发送", "状态不明，需人工核实", "未处理"])

    def test_journal_failure_prevents_click(self):
        driver = FakeDriver()
        def fail_record(*args):
            raise OSError("磁盘不可写")
        with self.assertRaises(OSError):
            run_batch(driver, ["a"], [("text", "hello")], FakeControl(), fail_record)
        self.assertEqual(driver.sent, [])


class ReviewTests(unittest.TestCase):
    def test_closing_review_releases_screenshots(self):
        from batch import BatchIssue
        from review import release_previews
        from PIL import Image
        image = Image.new("RGB", (20, 20), "white")
        issue = BatchIssue("a", "text", "hello", "待核实", "原因", preview=image)
        release_previews([issue])
        self.assertIsNone(issue.preview)
        with self.assertRaises(ValueError):
            image.getpixel((0, 0))
        release_previews([issue])

    def test_bulk_marks_only_selected_and_records_issue_ids(self):
        from batch import BatchIssue
        from review import BatchReview
        a = BatchIssue("a", "text", "hello", "待核实", "原因", attempted=True)
        b = BatchIssue("b", "text", "hello", "待核实", "原因", attempted=True)
        view = BatchReview.__new__(BatchReview)
        view.issues = {a.id: a, b.id: b}
        view.checked = {a.id, b.id}
        view.resolved = {}
        view.record = MagicMock()
        view.tree = MagicMock()
        view.summary = MagicMock()
        view.mark("人工确认已发送")
        self.assertEqual(set(view.resolved), {a.id, b.id})
        self.assertEqual(view.record.call_count, 2)
        self.assertEqual(view.checked, set())
        view.checked = {a.id}
        view.mark("保留待核实")
        self.assertNotIn(a.id, view.resolved)

    def test_cannot_mark_unattempted_as_sent(self):
        from batch import BatchIssue
        from review import BatchReview
        a = BatchIssue("a", "text", "hello", "未点击发送", "原因")
        view = BatchReview.__new__(BatchReview)
        view.issues, view.checked = {a.id: a}, {a.id}
        view.record = MagicMock()
        with patch("review.messagebox.showwarning") as warning:
            view.mark("人工确认已发送")
        warning.assert_called_once()
        view.record.assert_not_called()


class ClipboardProbeTests(unittest.TestCase):
    def probe(self, kind=None, expected=None, copied=None, image_match=False):
        from contextlib import contextmanager
        import win32clipboard as cb
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._draft_bounds = (100, 200, 600, 280)
        driver.ui_scale = lambda: 1
        driver.point = lambda index: (120, 220)
        driver.control = FakeControl()
        driver.pg = MagicMock()
        driver.click = MagicMock()
        driver.guard = MagicMock()
        marker = {}
        @contextmanager
        def set_marker(fmt, value):
            marker["value"] = value
            yield
        def snapshot(include_image=False):
            if "read" not in marker:
                marker["read"] = True
                return (10, marker["value"], False)
            return (10, marker["value"], False) if copied is None else copied
        with patch("clipboard_win.clipboard_data", set_marker), \
             patch("clipboard_win.clipboard_snapshot", snapshot), \
             patch("clipboard_win.clipboard_image_matches", return_value=image_match):
            result = driver.editor_copy_probe(kind, expected)
        driver.pg.hotkey.assert_any_call("ctrl", "a")
        driver.pg.hotkey.assert_any_call("ctrl", "c")
        driver.pg.press.assert_called_once_with("right")
        return result

    def test_copy_validates_text_and_distinguishes_unchanged_marker(self):
        self.assertEqual(self.probe("text", "111", (11, "111", False)), "matched")
        self.assertEqual(self.probe("text", "111", (11, "222", False)), "content")
        self.assertEqual(self.probe(), "empty")
        self.assertEqual(self.probe(copied=(11, None, True)), "content")

    def test_image_copy_requires_matching_picture(self):
        self.assertEqual(self.probe("image", "picture.png", (11, None, True), True), "matched")
        self.assertEqual(self.probe("image", "picture.png", (11, None, True), False), "content")

    def test_empty_requires_validated_type_and_two_probes(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._last_sent_kind = "text"
        driver._editor_copy_verified = {"text"}
        driver.control = FakeControl()
        driver.editor_copy_probe = MagicMock(side_effect=["empty", "content"])
        self.assertFalse(driver.confirm_editor_copy_empty())
        driver.editor_copy_probe = MagicMock(side_effect=["empty", "empty"])
        self.assertTrue(driver.confirm_editor_copy_empty())
        driver._last_sent_kind = "image"
        driver.editor_copy_probe.reset_mock()
        self.assertFalse(driver.confirm_editor_copy_empty())
        driver.editor_copy_probe.assert_not_called()

    def test_verified_empty_allows_batch_to_continue_without_claiming_sent(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        frame = Image.new("RGB", (700, 400), "white")
        driver.control = FakeControl()
        driver._editor_copy_verified = {"text"}
        driver._draft_bounds = (100, 250, 650, 350)
        driver.submission_preflight = lambda *args: ((100, 20, 650, 230), frame.crop((100, 20, 650, 230)))
        driver.click = MagicMock()
        driver.point = lambda index: (650, 370)
        driver.capture = lambda: frame
        driver.draft_crop = lambda image: image.crop(driver._draft_bounds)
        driver.editor_cleared = lambda *args: False
        driver.editor_copy_probe = lambda *args: "empty"
        driver.verify_header = lambda name: None
        driver.new_text_bubble = driver.new_text_bubble_by_ocr = lambda *args: False
        driver.ui_scale = lambda: 1
        with patch("pathlib.Path.mkdir"), patch("pathlib.Path.write_text"):
            result = driver.submit(frame, "a", "text", "hello")
        self.assertIsInstance(result, PendingSend)
        self.assertTrue(result.draft_empty)
        driver.click.assert_called_once()

    def test_image_preparation_uses_verified_copy_when_visual_check_fails(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        frame = Image.new("RGB", (700, 400), "white")
        driver.control = FakeControl()
        driver.ui_scale = lambda: 1
        driver.capture = lambda: frame
        driver.draft_bounds = lambda image: (100, 250, 650, 350)
        driver.initial_editor_empty = lambda image: False
        driver._last_sent_kind = "text"
        driver._editor_copy_verified = {"text"}
        driver.editor_copy_probe = MagicMock(side_effect=["empty", "empty"])
        driver.verify_header = driver.click = lambda *args: None
        driver.image_preview_bounds = lambda image: (100, 180, 650, 350)
        driver.paste_image = MagicMock(side_effect=ValueError("reached image paste"))
        with self.assertRaisesRegex(ValueError, "reached image paste"):
            driver.prepare("a", "image", "picture.png")
        self.assertEqual(driver.editor_copy_probe.call_count, 2)
        driver.paste_image.assert_called_once_with("picture.png")

    def test_validated_uia_nonempty_vetoes_copy_fallback(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._last_sent_kind = "text"
        driver._editor_copy_verified = {"text"}
        driver._last_editor_method = "uia_nonempty"
        driver.editor_copy_probe = MagicMock(return_value="empty")
        self.assertFalse(driver.confirm_editor_copy_empty())
        driver.editor_copy_probe.assert_not_called()


class ClipboardTests(unittest.TestCase):
    def test_owner_and_unicode_and_bitmap(self):
        from clipboard_win import write_clipboard
        api, cb, gui = MagicMock(), MagicMock(), MagicMock()
        api.GetModuleHandle.return_value = 12
        gui.CreateWindowEx.return_value = 123
        cb.CF_UNICODETEXT = 13
        with patch.dict("sys.modules", {"win32api": api, "win32clipboard": cb, "win32gui": gui}):
            write_clipboard(13, "测试文字 🎉")
            cb.OpenClipboard.assert_called_once_with(123)
            cb.SetClipboardText.assert_called_once_with("测试文字 🎉", 13)
            cb.CloseClipboard.assert_called_once()
            gui.DestroyWindow.assert_called_once_with(123)
            write_clipboard(8, b"bitmap")
            cb.SetClipboardData.assert_called_once_with(8, b"bitmap")

    def test_cleanup_on_write_failure(self):
        from clipboard_win import write_clipboard
        api, cb, gui = MagicMock(), MagicMock(), MagicMock()
        gui.CreateWindowEx.return_value = 123
        cb.CF_UNICODETEXT = 13
        cb.SetClipboardText.side_effect = RuntimeError("write failed")
        with patch.dict("sys.modules", {"win32api": api, "win32clipboard": cb, "win32gui": gui}):
            with self.assertRaises(RuntimeError):
                write_clipboard(13, "test")
        cb.CloseClipboard.assert_called_once()
        gui.DestroyWindow.assert_called_once_with(123)


if __name__ == "__main__":
    unittest.main()
