"""Check live IO/estimate parity and additive advance contributions."""
from decimal import Decimal
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".eu5-base/ai_gui_assessment/renderer"))
from eu5_gui_renderer.pdx import parse

MOD = "tv_wonder_monthly_progress_modifier"

def nodes(path):
    return parse((ROOT / path).read_text(encoding="utf-8-sig"))

def child(items, key):
    matches = [n for n in items if n.key == key]
    assert len(matches) == 1, (key, matches)
    return matches[0].value

def walk(items):
    for n in items:
        yield n
        if isinstance(n.value, list):
            yield from walk(n.value)

def factor(block, bonus):
    value = Decimal(0)
    for n in block:
        if n.key in ("desc", "format", "desc_sort_order"):
            continue
        amount = bonus if n.value.endswith("modifier:" + MOD) else Decimal(n.value)
        if n.key == "value": value = amount
        elif n.key == "add": value += amount
        elif n.key == "min": value = max(value, amount)
        else: raise AssertionError(n.key)
    return value

class ProgressModifierTests(unittest.TestCase):
    def test_advances_match_vanilla_construction_rates(self):
        patches = nodes("src/in_game/common/advances/tv_engineering_department_advances.txt")
        bonuses = []
        for age in ("traditions", "renaissance", "discovery", "reformation", "absolutism", "revolutions"):
            key = "construction_speed_" + age
            patch = child(patches, "INJECT:" + key)
            self.assertEqual([n.key for n in patch], [MOD])
            vanilla = child(nodes(f".eu5-base/reference_game_files/game/in_game/common/advances/0_age_of_{age}.txt"), key)
            self.assertEqual(Decimal(child(patch, MOD)), Decimal(child(vanilla, "global_construction_speed")))
            bonuses.append(Decimal(child(patch, MOD)))
        self.assertEqual(sum(bonuses), Decimal("0.55"))

    def test_estimate_and_actual_use_identical_final_multiplier(self):
        io = child(nodes("src/in_game/common/international_organizations/tv_engineering_department.txt"), "tv_engineering_department")
        monthly = next(n.value for n in walk(io) if n.key == "tv_wonder_construction_progress")
        monthly = child(monthly, "monthly_change")
        self.assertFalse(any(n.key == "format" and n.value == "MULTIPLIER_CHANGE_FORMAT" for n in walk(monthly)))
        limit_block = child(monthly[-1].value, "limit")
        leader_guard = child(limit_block, "leader_country")
        not_block = child(leader_guard, "NOT")
        self.assertEqual(child(not_block, f"modifier:{MOD}"), "0")
        actual = child(monthly[-1].value, "multiply")
        effects = nodes("src/in_game/common/scripted_effects/tv_engineering_department_effects.txt")
        effect = child(effects, "tv_wonder_update_logistics_metrics_effect")
        adjustments = [n.value for n in walk(effect) if n.key == "change_variable" and any(c.key == "name" and c.value == "tv_wonder_monthly_construction_progress" for c in n.value)]
        self.assertEqual(len(adjustments), 1)
        estimate = child(adjustments[0], "multiply")
        for bonus, expected in (("0", "1"), ("0.05", "1.05"), ("0.15", "1.15"), ("0.55", "1.55"), ("-1.2", "0")):
            with self.subTest(bonus=bonus):
                self.assertEqual(factor(actual, Decimal(bonus)), Decimal(expected))
                self.assertEqual(factor(estimate, Decimal(bonus)), Decimal(expected))
                # Includes inactive/zero-supply months and the old baseline cap.
                for baseline in (0, 6000, 150000):
                    self.assertEqual(baseline * factor(actual, Decimal(bonus)), baseline * factor(estimate, Decimal(bonus)))

if __name__ == "__main__":
    unittest.main()
