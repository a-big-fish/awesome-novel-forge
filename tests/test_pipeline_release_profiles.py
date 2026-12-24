from __future__ import annotations
import unittest
from pipeline.release_profiles import parse_release_material
from pipeline.errors import ValidationError

SAMPLE = """ > 格式版本：1
> 目标平台：番茄小说
> 作品类型：长篇
> 核验：测试

# 书本名称：测试书名

- 作者/笔名：测试笔名
- 签约模式：完本模式
- 目标读者：女频
- 主角1：甲
- 主角2：乙

## 封面

- 模式：平台自动生成
- 提示词：现代都市女频职场封面，克制锋利，留白构图
- 图片：

## 阅读标签

- 主分类：女频职场
- 主题：女性成长

## 内容标签

- 情节：逆袭

## 作品简介

""" + ("这是一段用于单元测试的完整作品简介，描述女主主动重建事业并守住边界。" * 3) + "\n" + """


## 待作者确认

- 分类候选待确认

## 待平台核实

- 无
""".lstrip()


class ReleaseMaterialParserTests(unittest.TestCase):
    def test_parses_fields_prompt_and_suggested_pending_states(self):
        parsed = parse_release_material(SAMPLE)
        self.assertEqual(parsed["fields"]["book_title"], "测试书名")
        self.assertEqual(parsed["fields"]["mode"], "完本模式")
        self.assertEqual(parsed["fields"]["reading_tags"]["主分类"], "女频职场")
        self.assertIn("现代都市", parsed["cover_prompt"])
        self.assertEqual(parsed["field_states"]["book_title"], "suggested")
        self.assertEqual(parsed["field_states"]["protagonist1"], "suggested")
        self.assertEqual(parsed["cover_strategy"], "platform_auto_cover")
        self.assertTrue(parsed["fields"]["pending_author"])

    def test_missing_header_or_placeholder_title_is_rejected(self):
        with self.assertRaises(ValidationError):
            parse_release_material("## 作品简介\n正文")
        with self.assertRaises(ValidationError):
            parse_release_material(SAMPLE.replace("# 书本名称：测试书名", "# 书本名称：<书名>"))

    def test_empty_fields_are_pending(self):
        parsed = parse_release_material(SAMPLE.replace("- 主角2：乙", "- 主角2："))
        self.assertEqual(parsed["field_states"]["protagonist2"], "pending")


if __name__ == "__main__": unittest.main()
