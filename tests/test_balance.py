"""balance.py 数学核心的单元测试（精确分数 + 可唯一性 + 反例构造）。"""

import sys
import unittest
from fractions import Fraction as F
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.balance import (Segment, RoundData, analyze, build_alternative,
                         check_round, parse_multiplier, solve_system)
from app.seed import SAMPLE_ROUNDS, SAMPLE_SEGMENTS


def sample_segments():
    return [Segment(id=i + 1, meter_no=m, start_node=s, end_node=e, cal=F(n, d))
            for i, (m, s, e, n, d, _o) in enumerate(SAMPLE_SEGMENTS)]


def sample_rounds():
    segs = sample_segments()
    id_by_meter = {s.meter_no: s.id for s in segs}
    out = []
    for i, rdef in enumerate(SAMPLE_ROUNDS, start=1):
        out.append(RoundData(
            id=i, round_no=rdef["round_no"],
            readings={id_by_meter[m]: v for m, v in rdef["readings"].items()},
            makeup=dict(rdef["makeup"]),
        ))
    return out


class TestMultiplierParse(unittest.TestCase):
    def test_accepts_fraction_integer_decimal(self):
        self.assertEqual(parse_multiplier("3/2"), F(3, 2))
        self.assertEqual(parse_multiplier("2"), F(2))
        self.assertEqual(parse_multiplier("1.25"), F(5, 4))
        self.assertEqual(parse_multiplier("  5/4 "), F(5, 4))

    def test_rejects_bad(self):
        for bad in ("", "0", "-1/2", "abc", "1/0", "3//2"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    parse_multiplier(bad)


class TestSampleDesign(unittest.TestCase):
    def setUp(self):
        self.segs = sample_segments()
        self.rounds = sample_rounds()
        self.result = analyze(self.segs, self.rounds)

    def test_seed_rounds_balance_with_calibration(self):
        for rep in self.result["cal_reports"]:
            self.assertTrue(rep["balanced"], msg=f"round {rep['round_no']}: {rep['bad']}")
        self.assertTrue(self.result["cal_feasible"])
        self.assertTrue(self.result["consistent"])

    def test_rank_and_uniqueness(self):
        # 3 轮 × 5 节点 = 15 行；并联固定比例对造成 1 个列依赖 -> 秩 6、零空间 1
        self.assertEqual(self.result["n_rows"], 15)
        self.assertEqual(self.result["rank"], 6)
        self.assertEqual(self.result["nullity"], 1)
        unique = {ma.segment.meter_no for ma in self.result["meters"] if ma.unique}
        ambiguous = {ma.segment.meter_no for ma in self.result["meters"] if not ma.unique}
        self.assertEqual(unique, {"M01", "M02", "M04", "M05", "M06"})
        self.assertEqual(ambiguous, {"M03", "M07"})

    def test_null_direction_is_parallel_pair(self):
        basis = self.result["null_basis"]
        self.assertEqual(len(basis), 1)
        z = basis[0]
        by_meter = {s.meter_no: z[i] for i, s in enumerate(self.segs)}
        self.assertEqual(by_meter["M01"], 0)
        self.assertEqual(by_meter["M02"], 0)
        self.assertEqual(by_meter["M04"], 0)
        self.assertEqual(by_meter["M05"], 0)
        self.assertEqual(by_meter["M06"], 0)
        # col(M07) = 2 col(M03)，零方向满足 z_M03 + 2 z_M07 = 0
        self.assertEqual(by_meter["M03"] + 2 * by_meter["M07"], 0)

    def test_alternatives_are_positive_different_and_balanced(self):
        A, b = self.result["A"], self.result["b"]
        cal = [s.cal for s in self.segs]
        for ma in self.result["meters"]:
            if ma.unique:
                continue
            alt = ma.alternative
            self.assertIsNotNone(alt)
            k = alt["k_alt"]
            self.assertTrue(all(x > 0 for x in k), msg="示例倍率必须全正")
            j = self.segs.index(ma.segment)
            self.assertNotEqual(k[j], cal[j], msg=f"{ma.segment.meter_no} 示例必须不同于标定值")
            # 精确验证 A k = b
            for i, row in enumerate(A):
                residual = sum(row[t] * k[t] for t in range(len(k))) - b[i]
                self.assertEqual(residual, 0)
            # 逐轮 check_round 同样配平
            for vr in alt["verify_rounds"]:
                self.assertTrue(vr["balanced"], msg=f"{ma.segment.meter_no} round {vr['round_no']}")
            # 示例中目标表确实改了，且改法符合零空间族
            self.assertEqual(alt["equation_residual_max"], 0)

    def test_each_ambiguous_has_distinct_targeted_example(self):
        # 两张表各自构造的示例都应把自己改掉（构造器按目标翻转方向）
        alt_m03 = self.result["alternatives"][3]["k_alt"]  # segment id M03 = 3
        alt_m07 = self.result["alternatives"][7]["k_alt"]  # segment id M07 = 7
        self.assertNotEqual(alt_m03[2], F(1))    # M03 标定 1
        self.assertNotEqual(alt_m07[6], F(1, 2))  # M07 标定 1/2
        # 两个示例都满足组合约束 k_M03 + 2 k_M07 = 2（标定组合值）
        self.assertEqual(alt_m03[2] + 2 * alt_m03[6], 2)
        self.assertEqual(alt_m07[2] + 2 * alt_m07[6], 2)


class TestSimpleNetwork(unittest.TestCase):
    def test_single_meter_with_nonzero_makeup_unique(self):
        segs = [Segment(1, "M1", "N1", "N2", F(1))]
        # N1: r*k = b_N1 = 100；N2: -r*k = b_N2 = -100；r=100 -> k=1
        rnd = RoundData(1, 1, {1: 100}, {"N1": 100, "N2": -100})
        res = analyze(segs, [rnd])
        self.assertEqual(res["rank"], 1)
        self.assertTrue(res["meters"][0].unique)
        self.assertEqual(res["meters"][0].determined, F(1))

    def test_bad_round_detected(self):
        segs = [Segment(1, "M1", "N1", "N2", F(1))]
        rnd = RoundData(1, 1, {1: 100}, {"N1": 101, "N2": -100})  # 不平
        rep = check_round(segs, rnd)
        self.assertFalse(rep["balanced"])
        self.assertIn("N1", rep["bad"])
        self.assertEqual(rep["bad"]["N1"], F(-1))  # out-in-b = 100-0-101 = -1


class TestZeroRounds(unittest.TestCase):
    def test_no_equations_means_nothing_identified(self):
        segs = sample_segments()
        res = analyze(segs, [])
        self.assertFalse(res["has_rounds"])
        self.assertEqual(res["rank"], 0)
        self.assertEqual(res["nullity"], len(segs))
        self.assertTrue(all(not m.unique for m in res["meters"]))
        self.assertTrue(all(m.alternative is None for m in res["meters"]))


class TestAlternativeBuilderGuards(unittest.TestCase):
    def test_no_null_direction_raises(self):
        with self.assertRaises(ValueError):
            build_alternative([F(1)], [], 0)

    def test_positivity_with_negative_direction(self):
        # k0=(1, 1/2)，z=(-2, 1)：安全步长 lambda <= (1/2)/1 ... 由构造器取半
        k0 = [F(1), F(1, 2)]
        alt = build_alternative(k0, [[F(-2), F(1)]], target_index=1)
        k = alt["k_alt"]
        self.assertTrue(all(x > 0 for x in k))
        self.assertNotEqual(k[1], k0[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
