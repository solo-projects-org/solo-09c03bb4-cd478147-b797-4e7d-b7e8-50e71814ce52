"""循环水水量平衡的核心计算（全部使用 fractions.Fraction 精确运算）。

模型
----
管段（水表）j 有方向：起节点 -> 终节点，标定倍率 k_j 为正分数。
第 r 轮水表读数（整数升）为 x_{r,j}，校正水量 = x_{r,j} * k_j。
节点 n 的净补水量 b_{r,n} = 补水 - 外排（整数升，可为负）。

每轮每个节点满足：
    校正流出 - 校正流入 = 净补水
即
    sum_j d_{n,j} * x_{r,j} * k_j = b_{r,n}
其中 d_{n,j} = +1 当 n 是管段 j 的起节点（流出），
              -1 当 n 是管段 j 的终节点（流入），0 否则。

把所有轮次、所有节点的方程堆叠为线性方程组 A k = b。
- 某只表的倍率能被唯一确定，当且仅当它在解仿射空间的所有方向上分量恒为 0，
  即零空间基向量在该坐标上全为 0。
- 对不能唯一确定的表 j，取零空间中一个 z_j != 0 的方向，
  以标定倍率向量 k0（已通过配平校验，是方程组的一个严格正解）为基点，
  沿 z 走一小步得到严格正的 k' = k0 + lambda z，
  则 k' 仍满足 A k' = b，且 k'_j != k0_j —— 这就是要求的反例。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from fractions import Fraction
from math import gcd
from typing import Any, Iterable

F = Fraction


# ---------------------------------------------------------------------------
# 倍率文本
# ---------------------------------------------------------------------------

def parse_multiplier(text: Any) -> Fraction:
    """把标定倍率输入解析为正分数。

    接受 ``3/2``、``2``、``1.5`` 等写法；拒绝空值、0、负数和无法解析的内容。
    """
    if text is None:
        raise ValueError("标定倍率不能为空")
    s = str(text).strip()
    if not s:
        raise ValueError("标定倍率不能为空")
    try:
        if "/" in s:
            num_s, den_s = s.split("/", 1)
            k = F(int(num_s.strip()), int(den_s.strip()))
        else:
            # Fraction 可直接解析整数字符串与小数字符串（如 "1.25" -> 5/4）
            k = F(s)
    except (ValueError, ZeroDivisionError) as exc:
        raise ValueError(f"标定倍率必须是正分数（例如 3/2），收到：{text!r}") from exc
    if k <= 0:
        raise ValueError(f"标定倍率必须为正数，收到：{text!r}")
    return k


def fraction_text(k: Fraction) -> str:
    """分数的简洁显示：整数显示为 ``2``，否则 ``3/2``。"""
    k = F(k)
    if k.denominator == 1:
        return str(k.numerator)
    return f"{k.numerator}/{k.denominator}"


def decimal_text(k: Fraction, digits: int = 6) -> str:
    """分数的十进制近似显示（仅用于展示，不参与判定）。"""
    k = F(k)
    if k.denominator == 1:
        return str(k.numerator)
    return f"{float(k):.{digits}f}".rstrip("0").rstrip(".")


def parse_int_liters(text: Any, *, field_name: str = "数值", allow_negative: bool = False) -> int:
    """解析整数升读数/补水量。"""
    if text is None or str(text).strip() == "":
        raise ValueError(f"{field_name}不能为空（单位：整数升）")
    s = str(text).strip().replace(",", "")
    try:
        value = int(s)
    except ValueError as exc:
        try:
            # 容忍 "1200.0" 这类写法，但要求它确实是整数
            f = F(s)
            if f.denominator != 1:
                raise ValueError
            value = int(f)
        except (ValueError, ZeroDivisionError) as exc2:
            raise ValueError(f"{field_name}必须是整数升，收到：{text!r}") from exc2
    if not allow_negative and value < 0:
        raise ValueError(f"{field_name}不能为负数，收到：{value}")
    return value


# ---------------------------------------------------------------------------
# 数据结构与方程组装
# ---------------------------------------------------------------------------

@dataclass
class Segment:
    id: int
    meter_no: str
    start_node: str
    end_node: str
    cal: Fraction

    @classmethod
    def from_row(cls, row: Any) -> "Segment":
        return cls(
            id=row["id"],
            meter_no=row["meter_no"],
            start_node=row["start_node"],
            end_node=row["end_node"],
            cal=F(row["cal_num"], row["cal_den"]),
        )


@dataclass
class RoundData:
    id: int | None
    round_no: int
    readings: dict[int, int]          # segment_id -> 整数升
    makeup: dict[str, int]           # node -> 净补水整数升

    @classmethod
    def from_rows(cls, round_row: Any, reading_rows: Iterable[Any],
                  makeup_rows: Iterable[Any]) -> "RoundData":
        return cls(
            id=round_row["id"],
            round_no=round_row["round_no"],
            readings={r["segment_id"]: int(r["liters"]) for r in reading_rows},
            makeup={r["node"]: int(r["liters"]) for r in makeup_rows},
        )


def ordered_nodes(segments: list[Segment], rounds: list[RoundData]) -> list[str]:
    """按管段出现顺序收集起终节点，再补充各轮补水中出现的节点。"""
    nodes: list[str] = []
    seen: set[str] = set()

    def add(n: str) -> None:
        n = str(n).strip()
        if n and n not in seen:
            seen.add(n)
            nodes.append(n)

    for seg in segments:
        add(seg.start_node)
        add(seg.end_node)
    for rnd in rounds:
        for node in rnd.makeup:
            add(node)
    return nodes


def build_system(segments: list[Segment], rounds: list[RoundData]
                 ) -> tuple[list[list[Fraction]], list[Fraction], list[tuple[int, str]], list[str]]:
    """组装 A k = b。返回 (A, b, row_meta, nodes)。"""
    nodes = ordered_nodes(segments, rounds)
    m = len(segments)
    A: list[list[Fraction]] = []
    b: list[Fraction] = []
    meta: list[tuple[int, str]] = []

    for rnd in sorted(rounds, key=lambda r: r.round_no):
        for node in nodes:
            row = [F(0) for _ in range(m)]
            for j, seg in enumerate(segments):
                liters = int(rnd.readings.get(seg.id, 0))
                if seg.start_node == node:
                    row[j] += F(liters)          # 流出（起节点）
                if seg.end_node == node:
                    row[j] -= F(liters)          # 流入（终节点）
            A.append(row)
            b.append(F(int(rnd.makeup.get(node, 0))))
            meta.append((rnd.round_no, node))
    return A, b, meta, nodes


# ---------------------------------------------------------------------------
# 配平校验
# ---------------------------------------------------------------------------

def node_residuals(segments: list[Segment], rnd: RoundData, nodes: list[str],
                   multipliers: list[Fraction]) -> dict[str, Fraction]:
    """每个节点的残差 = 校正流出 - 校正流入 - 净补水；配平要求全为 0。"""
    residuals: dict[str, Fraction] = {}
    for node in nodes:
        residual = F(0)
        for j, seg in enumerate(segments):
            liters = int(rnd.readings.get(seg.id, 0))
            if seg.start_node == node:
                residual += F(liters) * multipliers[j]
            if seg.end_node == node:
                residual -= F(liters) * multipliers[j]
        residual -= F(int(rnd.makeup.get(node, 0)))
        residuals[node] = residual
    return residuals


def check_round(segments: list[Segment], rnd: RoundData,
                multipliers: list[Fraction] | None = None) -> dict[str, Any]:
    """校验单轮在给定倍率（默认用各管段标定倍率）下是否逐节点配平。"""
    if multipliers is None:
        multipliers = [seg.cal for seg in segments]
    nodes = ordered_nodes(segments, [rnd])
    residuals = node_residuals(segments, rnd, nodes, multipliers)
    bad = {n: r for n, r in residuals.items() if r != 0}
    return {
        "balanced": not bad,
        "nodes": nodes,
        "residuals": residuals,
        "bad": bad,
    }


def calibration_balance_report(segments: list[Segment],
                                rounds: list[RoundData]) -> list[dict[str, Any]]:
    """对每一轮按当前标定倍率出配平报告。"""
    cal = [seg.cal for seg in segments]
    reports = []
    for rnd in sorted(rounds, key=lambda r: r.round_no):
        rep = check_round(segments, rnd, cal)
        rep["round_no"] = rnd.round_no
        rep["round_id"] = rnd.id
        reports.append(rep)
    return reports


# ---------------------------------------------------------------------------
# 精确高斯-约当消元 / 秩 / 零空间
# ---------------------------------------------------------------------------

def rref(matrix: list[list[Fraction]]) -> tuple[list[list[Fraction]], list[int]]:
    """返回最简行阶梯形与主元列下标列表（只扫描系数列）。"""
    a = [row[:] for row in matrix]
    n_rows = len(a)
    n_cols = len(a[0]) if n_rows else 0
    pivot_cols: list[int] = []
    r = 0
    for c in range(n_cols):
        pivot = next((i for i in range(r, n_rows) if a[i][c] != 0), None)
        if pivot is None:
            continue
        a[r], a[pivot] = a[pivot], a[r]
        pv = a[r][c]
        a[r] = [x / pv for x in a[r]]
        for i in range(n_rows):
            if i != r and a[i][c] != 0:
                factor = a[i][c]
                a[i] = [a[i][k] - factor * a[r][k] for k in range(n_cols)]
        pivot_cols.append(c)
        r += 1
        if r == n_rows:
            break
    return a, pivot_cols


def solve_system(A: list[list[Fraction]], b: list[Fraction],
                 n_vars: int | None = None) -> dict[str, Any]:
    """解 A k = b（精确）。

    返回 consistent、rank、pivot_cols、particular（自由变量取 0 的特解）、
    null_basis（零空间基向量，长度为 n_vars）。
    n_vars 显式传入未知量数，避免 A 为 0 行（尚无轮次）时列数不可推断。
    """
    m = n_vars if n_vars is not None else (len(A[0]) if A else 0)
    aug = [A[i][:] + [b[i]] for i in range(len(A))]
    reduced, pivots = rref(aug)

    consistent = True
    for row in reduced:
        if all(x == 0 for x in row[:m]) and (len(row) > m and row[m] != 0):
            consistent = False
            break

    rank = len(pivots)
    particular: list[Fraction] = [F(0) for _ in range(m)]
    if consistent:
        for k, pc in enumerate(pivots):
            particular[pc] = reduced[k][m]

    free_cols = [c for c in range(m) if c not in pivots]
    null_basis: list[list[Fraction]] = []
    for f in free_cols:
        z = [F(0) for _ in range(m)]
        z[f] = F(1)
        for k, pc in enumerate(pivots):
            z[pc] = -reduced[k][f]
        null_basis.append(z)

    return {
        "consistent": consistent,
        "rank": rank,
        "nullity": m - rank,
        "pivot_cols": pivots,
        "particular": particular,
        "null_basis": null_basis,
        "rref": reduced,
    }


def primitive_integer_vector(z: list[Fraction]) -> list[Fraction]:
    """把有理零空间向量缩放为互质整数向量（仅用于让示例数字更整齐）。"""
    denoms = [F(x).denominator for x in z]
    lcm = 1
    for d in denoms:
        lcm = lcm * d // gcd(lcm, d)
    ints = [int(F(x) * lcm) for x in z]
    g = 0
    for v in ints:
        g = gcd(g, abs(v))
    if g > 1:
        ints = [v // g for v in ints]
    return [F(v) for v in ints]


def build_alternative(k0: list[Fraction], null_basis: list[list[Fraction]],
                      target_index: int) -> dict[str, Any]:
    """为目标表构造一个严格正、且目标坐标不同于 k0 的可行倍率向量。

    要求 k0 本身是 A k = b 的严格正解（应用中即“所有已接受轮次均按标定
    倍率配平”这一不变量）。
    """
    z_raw = next((z for z in null_basis if z[target_index] != 0), None)
    if z_raw is None:
        raise ValueError(f"第 {target_index + 1} 只表的倍率可唯一确定，无需构造反例")
    z = primitive_integer_vector(z_raw)
    # 翻转方向，使目标坐标分量为正（让示例中目标表倍率朝增大方向变化，更易读）。
    if z[target_index] < 0:
        z = [-v for v in z]

    # lambda 的上界：对 z_i < 0 的分量，需 lambda < k0_i / (-z_i)。
    limits = [k0[i] / (-z[i]) for i in range(len(k0)) if z[i] < 0]
    if limits:
        lam = min(limits) / 2  # 取一半，保证所有分量严格为正
    else:
        lam = F(1, 2)

    k_alt = [k0[i] + lam * z[i] for i in range(len(k0))]
    if any(k <= 0 for k in k_alt):  # 理论上不会发生，双保险
        raise RuntimeError("构造出的替代倍率存在非正值")
    if k_alt[target_index] == k0[target_index]:
        raise RuntimeError("构造出的替代倍率与标定值相同")
    return {"k_alt": k_alt, "z": z, "lambda": lam}


# ---------------------------------------------------------------------------
# 总体分析
# ---------------------------------------------------------------------------

@dataclass
class MeterAnalysis:
    segment: Segment
    unique: bool
    determined: Fraction | None = None
    alternative: dict[str, Any] | None = None


def analyze(segments: list[Segment], rounds: list[RoundData]) -> dict[str, Any]:
    """对一个试验的全部已接受轮次做可唯一性分析并生成反例。"""
    A, b, meta, nodes = build_system(segments, rounds)
    m = len(segments)
    solution = solve_system(A, b, n_vars=m)
    k_cal = [seg.cal for seg in segments]

    # 应用不变量：所有已存轮次都应能按当前标定倍率配平。
    cal_reports = calibration_balance_report(segments, rounds)
    cal_feasible = all(rep["balanced"] for rep in cal_reports)
    has_rounds = len(rounds) > 0

    unique_flags: list[bool] = []
    for j in range(m):
        fixed = all(z[j] == 0 for z in solution["null_basis"])
        unique_flags.append(fixed)

    meters: list[MeterAnalysis] = []
    alternatives: dict[int, dict[str, Any]] = {}
    for j, seg in enumerate(segments):
        if unique_flags[j]:
            # 因 k_cal 是解，唯一坐标的定值必然等于标定值。
            determined = k_cal[j] if cal_feasible else solution["particular"][j]
            meters.append(MeterAnalysis(seg, True, determined=determined))
        else:
            alt = None
            # 没有轮次时没有任何方程，谈不上定值也不构造反例。
            if has_rounds and cal_feasible and solution["consistent"]:
                alt = build_alternative(k_cal, solution["null_basis"], j)
                # 精确复核 A * k_alt == b
                residual_max = F(0)
                for i, row in enumerate(A):
                    val = sum(row[k] * alt["k_alt"][k] for k in range(m)) - b[i]
                    if abs(val) > residual_max:
                        residual_max = abs(val)
                alt["equation_residual_max"] = residual_max
                # 逐轮逐节点复核（便于页面展示）
                verify_rounds = []
                for rnd in sorted(rounds, key=lambda r: r.round_no):
                    rep = check_round(segments, rnd, alt["k_alt"])
                    verify_rounds.append({
                        "round_no": rnd.round_no,
                        "balanced": rep["balanced"],
                        "bad": {n: fraction_text(r) for n, r in rep["bad"].items()},
                    })
                alt["verify_rounds"] = verify_rounds
                alternatives[seg.id] = alt
            meters.append(MeterAnalysis(seg, False, alternative=alt))

    ambiguous = [ma for ma in meters if not ma.unique]
    return {
        "nodes": nodes,
        "n_meters": m,
        "n_rounds": len(rounds),
        "has_rounds": has_rounds,
        "n_nodes": len(nodes),
        "n_rows": len(A),
        "rank": solution["rank"],
        "nullity": solution["nullity"],
        "consistent": solution["consistent"],
        "cal_feasible": cal_feasible,
        "A": A,
        "b": b,
        "row_meta": meta,
        "null_basis": solution["null_basis"],
        "meters": meters,
        "ambiguous": ambiguous,
        "alternatives": alternatives,
        "cal_reports": cal_reports,
    }
