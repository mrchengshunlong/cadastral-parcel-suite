import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "code"))
from settings import boundary_owner_text, choose_target, load_profile, owner_text


class ProfileTests(unittest.TestCase):
    def test_field_mapping_targets_renamed_columns_without_changing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "local.json"
            path.write_text(json.dumps({"fields": {"parcel_id": "地块代码", "owner": "权利人",
                                                    "village": "村", "group": "组"}}, ensure_ascii=False), encoding="utf-8")
            profile = load_profile(path)
        items = [{"attributes": {"地块代码": "A", "权利人": "甲", "村": "新村", "组": "新村一组"}},
                 {"attributes": {"地块代码": "B", "权利人": "乙"}}]
        before = json.dumps(items, ensure_ascii=False)
        self.assertIs(choose_target(items, "A", profile), items[0])
        self.assertEqual(owner_text(items[0], profile), "新村一组")
        self.assertEqual(owner_text(items[1], profile), "乙")
        self.assertEqual(json.dumps(items, ensure_ascii=False), before)
        with self.assertRaises(ValueError):
            choose_target(items, None, profile)

    def test_bad_or_misspelled_parameters_fail_instead_of_silently_using_defaults(self):
        for override in ({"drawing": {"clearence_mm": 0.3}}, {"drawing": {"point_text_mm": -1}},
                         {"drawing": {"scales": [500, 100]}}, {"drawing": {"frame_mm": [400, 200]}},
                         {"drawing": {"tiny_hole_min_diameter_mm": 3}},
                         {"drawing": {"tiny_hole_diameter_fraction": 1.2}},
                         {"drawing": {"tiny_hole_symbols": "yes"}}):
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "bad.json"
                path.write_text(json.dumps(override), encoding="utf-8")
                with self.assertRaises(ValueError):
                    load_profile(path)

    def test_boundary_state_land_aliases_change_display_only_and_use_exact_matches(self):
        profile = load_profile()
        for value in ("", "国有", "国家", "国家所有", " 国有 "):
            feature = {"attributes": {"QLRMC": value}}
            self.assertEqual(boundary_owner_text(feature, profile), "国有土地")
            self.assertEqual(owner_text(feature, profile), value.strip())
            self.assertEqual(feature["attributes"]["QLRMC"], value)
        for value in ("国有土地", "国家电网某公司", "国有农场一组", "某村第一村民小组"):
            feature = {"attributes": {"QLRMC": value}}
            self.assertEqual(boundary_owner_text(feature, profile), value)


if __name__ == "__main__":
    unittest.main()
