import unittest
from unittest.mock import Mock

from wechat_driver import WeChatDriver


class LongDraftTests(unittest.TestCase):
    def test_full_copied_text_verifies_scrolled_draft(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._text_copy_enabled = True
        driver.editor_copy_probe = Mock(return_value="matched")
        driver.draft_ocr_image = Mock(side_effect=AssertionError("OCR should not be needed"))
        content = "第一段\n\n" + "长文字内容 " * 100
        self.assertEqual(driver.check_text_draft(None, content), (True, 1.0, len(content)))
        driver.editor_copy_probe.assert_called_once_with("text", content)
        self.assertIn("text", driver._editor_copy_verified)

    def test_copied_mismatch_cannot_be_overridden_by_visible_text(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._text_copy_enabled = True
        driver.editor_copy_probe = Mock(return_value="content")
        driver.draft_ocr_image = Mock(side_effect=AssertionError("Unexpected OCR"))
        self.assertFalse(driver.check_text_draft(None, "完整文字")[0])

    def test_visible_text_can_confirm_paste_when_copy_is_unavailable(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver._text_copy_enabled = True
        driver._text_paste_baseline = Image.new("RGB", (300, 80), "white")
        driver.editor_copy_probe = Mock(return_value="unknown")
        driver.without_editor_placeholder = lambda image: image
        driver.draft_ocr_image = Mock(side_effect=AssertionError("OCR should not be needed"))
        image = driver._text_paste_baseline.copy()
        ImageDraw.Draw(image).rectangle((30, 20, 40, 35), fill="black")
        self.assertTrue(driver.check_text_draft(image, "完整长文字")[0])
        self.assertEqual(driver._last_text_check_method, "visible_content")

    def test_unchanged_editor_is_not_visible_text(self):
        import numpy as np
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver.without_editor_placeholder = lambda image: image
        image = Image.new("RGB", (300, 80), "white")
        driver._text_paste_baseline = image.copy()
        self.assertFalse(driver.visible_text_after_paste(image))

    def test_caret_alone_is_not_paste(self):
        import numpy as np
        from PIL import Image, ImageDraw
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.np = np
        driver.ui_scale = lambda: 1
        driver.without_editor_placeholder = lambda image: image
        driver._text_paste_baseline = Image.new("RGB", (300, 80), "white")
        image = driver._text_paste_baseline.copy()
        ImageDraw.Draw(image).line((20, 20, 20, 35), fill="black", width=1)
        self.assertFalse(driver.visible_text_after_paste(image))


if __name__ == "__main__":
    unittest.main()
