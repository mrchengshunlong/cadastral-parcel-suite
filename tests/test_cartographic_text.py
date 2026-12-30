import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from cartographic_text import wrap_owner_name,display_owner_identity


class NameWrappingTests(unittest.TestCase):
    def test_display_alias_only_removes_an_explicit_group_collective_suffix(self):
        stem='示例市示例区示例镇示例村村民委员会第二村民小组'
        self.assertEqual(display_owner_identity(stem+'农民集体'),stem)
        self.assertNotEqual(display_owner_identity(stem+'农民集体'),display_owner_identity(stem.replace('第二','第一')))
        self.assertEqual(display_owner_identity('示例村农民集体'),'示例村农民集体')
        self.assertEqual(display_owner_identity('示例村村民委员会农民集体'),'示例村村民委员会农民集体')

    def test_keeps_administrative_and_group_names_whole(self):
        value = "示例市示例区示例街道示例社区第五村民小组农民集体"
        lines = wrap_owner_name(value, 8)
        self.assertEqual("".join(lines), value)
        for name in ("示例市", "示例区", "示例街道", "示例社区", "第五村民小组", "农民集体"):
            self.assertTrue(any(name in line for line in lines), (name, lines))

    def test_long_name_remains_whole_and_state_land_is_not_split(self):
        self.assertEqual(wrap_owner_name("国有土地", 2), ["国有土地"])
        self.assertEqual(wrap_owner_name("非常长的专有名称村", 4), ["非常长的专有名称村"])

    def test_preserves_duplicate_source_prefixes_and_explicit_rows(self):
        value = "示例市示例市示例区\n示例街道二组"
        lines = wrap_owner_name(value, 8)
        self.assertEqual("".join(lines), value.replace("\n", ""))

    def test_suffix_character_inside_a_name_does_not_force_a_single_character_row(self):
        self.assertEqual(wrap_owner_name("示例街道示例村村民委员会", 4), ["示例街道", "示例村", "村民委员会"])


if __name__ == "__main__":
    unittest.main()
