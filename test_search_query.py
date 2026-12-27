import unittest
from unittest.mock import Mock

from batch import run_batch
from logic import (Box, SearchResult, keyword_related, normalize, parse_contacts,
                   resolve_selected_contact)
from wechat_driver import DriverError, MatchError, WeChatDriver


class SearchQueryTests(unittest.TestCase):
    def test_open_uses_original_query_and_checks_selected_name(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        name = "26新能源2 林小明"
        box = Box(name, .99, 40, 20, 150, 40)
        driver.search = Mock(return_value=SearchResult([box], True, "已识别"))
        driver.capture = Mock()
        driver.search_region = Mock(return_value=(None, (0, 0)))
        driver.click = Mock()
        driver.control = Mock()
        driver.verify_header = Mock()
        driver.open_exact(name, query="林小明")
        driver.search.assert_called_once_with("林小明")
        driver.verify_header.assert_called_once_with(name)
        driver.click.assert_called_once()
        self.assertEqual(driver._header_target, (normalize(name), "林小明", True))

    def test_batch_passes_query_for_each_selected_name(self):
        driver = Mock()
        driver.open_exact.side_effect = MatchError("跳过")
        name = "26新能源2 林小明"
        issues = run_batch(driver, [name], [], Mock(), Mock(),
                           search_queries={normalize(name): "林小明"})
        driver.open_exact.assert_called_once_with(name, query="林小明")
        self.assertEqual(len(issues), 1)

    def test_different_result_is_not_opened(self):
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.search = Mock(return_value=SearchResult(
            [Box("另一位联系人", .99, 40, 20, 150, 40)], True, "已识别"))
        driver.click = Mock()
        driver.save_contact_match_diagnostic = Mock()
        with self.assertRaises(MatchError):
            driver.open_exact("26新能源2 林小明", query="林小明")
        driver.click.assert_not_called()

    def test_unique_keyword_verifies_title_with_different_suffix(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        name = "吴小明26新能源Z"
        driver._header_target = (normalize(name), "吴小明", True)
        driver.capture = Mock()
        driver.crop = Mock(return_value=Image.new("RGB", (300, 60)))
        driver.ui_scale = Mock(return_value=1)
        driver.recognize = Mock(return_value=[Box("吴小明 26 新能源2", .95, 0, 0, 150, 25)])
        driver.verify_header(name)

    def test_shared_keyword_cannot_verify_a_different_contact(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        name = "吴小明26新能源2"
        driver._header_target = (normalize(name), "吴小明", False)
        driver.capture = Mock()
        driver.crop = Mock(return_value=Image.new("RGB", (300, 60)))
        driver.ui_scale = Mock(return_value=1)
        driver.recognize = Mock(return_value=[Box("吴小明其他联系人", .95, 0, 0, 150, 25)])
        with self.assertRaises(DriverError):
            driver.verify_header(name)

    def test_unique_keyword_allows_suffix_ocr_difference(self):
        box = Box("新能源2杨小名", .96, 40, 20, 150, 40)
        result = SearchResult([box], True, "已识别")
        self.assertIs(resolve_selected_contact(result, "新能源2杨小名", "杨昊", True), box)
        driver = WeChatDriver.__new__(WeChatDriver)
        driver.search = Mock(return_value=result)
        driver.capture = Mock()
        driver.search_region = Mock(return_value=(None, (0, 0)))
        driver.click = Mock()
        driver.control = Mock()
        driver.verify_header = Mock()
        driver.open_exact("新能源2杨小名", query="杨昊", keyword_unique=True)
        self.assertTrue(driver._header_target[2])
        driver.click.assert_called_once()

    def test_keyword_cannot_replace_ambiguous_or_incomplete_results(self):
        a = Box("陈明26新能源2", .96, 40, 20, 150, 40)
        b = Box("陈明另一个", .96, 40, 50, 150, 70)
        self.assertIsNone(resolve_selected_contact(SearchResult([a, b], True, ""),
                                                  "陈明旧名称", "陈明", True))
        self.assertIsNone(resolve_selected_contact(SearchResult([a], False, ""),
                                                  "陈明旧名称", "陈明", True))
        self.assertIsNone(resolve_selected_contact(SearchResult([a], True, ""),
                                                  "陈明旧名称", "陈明", False))

    def test_batch_preserves_preview_uniqueness(self):
        driver = Mock()
        driver.open_exact.side_effect = MatchError("跳过")
        name = "陈明26新能源2"
        run_batch(driver, [name], [], Mock(), Mock(), search_queries={normalize(name): "陈明"},
                  unique_queries={normalize(name)})
        driver.open_exact.assert_called_once_with(name, query="陈明", keyword_unique=True)

    def test_keyword_allows_one_ocr_error(self):
        self.assertTrue(keyword_related("陈小明", "陈明26新能源2"))
        self.assertTrue(keyword_related("杨小明", "新能源2杨小名"))
        self.assertFalse(keyword_related("陈明", "张宇26新能源2"))
        self.assertFalse(keyword_related("陈小明", "张文26新能源2"))
        boxes = [Box("联系人", .99, 0, 0, 30, 10),
                 Box("陈明26新能源2", .98, 45, 20, 150, 40)]
        result = parse_contacts(boxes, "陈小明")
        self.assertTrue(result.complete)
        self.assertEqual(len(result.candidates), 1)
        self.assertIs(resolve_selected_contact(result, "陈明26新能源2", "陈小明", True), result.candidates[0])

    def test_approximate_title_requires_unique_selected_contact(self):
        from PIL import Image
        driver = WeChatDriver.__new__(WeChatDriver)
        driver._header_target = (normalize("陈明26新能源2"), "陈小明", True)
        driver.capture = Mock()
        driver.crop = Mock(return_value=Image.new("RGB", (300, 60)))
        driver.ui_scale = Mock(return_value=1)
        driver.recognize = Mock(return_value=[Box("陈明26新能源2", .95, 0, 0, 150, 25)])
        driver.verify_header("陈明26新能源2")


if __name__ == "__main__":
    unittest.main()

