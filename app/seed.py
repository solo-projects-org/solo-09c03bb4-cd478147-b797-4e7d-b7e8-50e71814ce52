"""样例试验种子数据。

样例网络：N1(集水池/供水) -> N2(泵房) 后分两路：
  N2 -> N3 -> N5（M02、M04）
  N2 -> N4 -> N5（M03、M05，另有并联旁路表 M07 与 M03 同起终节点）
N5 -> N1 回流（M06）。
M03 与 M07 在三轮中读数恒为 1:2，导致两列系数成固定倍数，
于是 M03/M07 的倍率不可分别唯一确定，正好演示“需标准容器复测”的判定。
"""

from __future__ import annotations

import os
import sqlite3
from fractions import Fraction
from pathlib import Path

from . import db as dbmod
from .balance import Segment
from .csvio import render_round_csv

SAMPLE_EXPERIMENT = {
    "name": "循环水系统归档核查样例",
    "description": (
        "7 只水表、5 个节点、3 轮读数与净补水量（整数升）。"
        "M03/M07 为同路径并联表且读数比例固定，用于演示倍率不可唯一确定与替代配平示例；"
        "samples/round_4_bad.csv 是按标定倍率无法配平的新报，可上传体验退回流程。"
    ),
    "conclusion": (
        "归档核查结论（样例）：本试验共 7 只水表、3 轮数据，每轮 5 个节点；"
        "各轮按标定倍率逐节点配平均通过。对全部 15 个节点方程做精确分数线性分析，"
        "系数矩阵秩为 6、零空间维数 1。M01、M02、M04、M05、M06 的倍率可被各轮数据"
        "唯一确定，且定值与标定倍率一致；M03 与 M07 同为 N2→N4 并联管段，三轮读数"
        "始终保持 1:2，平衡方程仅能约束 k(M03)+2·k(M07)，两只表的倍率均不能唯一确定，"
        "归档前须用标准容器复测。系统已分别给出这两只表改值后全部倍率为正、三轮仍配平的"
        "示例方案。新报若按标定倍率不能配平，一律退回，本试验数据与本结论保持不变。"
    ),
}

# (表号, 起节点, 终节点, 标定倍率分子, 分母, 排序)
SAMPLE_SEGMENTS = [
    ("M01", "N1", "N2", 1, 1, 10),
    ("M02", "N2", "N3", 3, 2, 20),
    ("M03", "N2", "N4", 1, 1, 30),
    ("M04", "N3", "N5", 1, 1, 40),
    ("M05", "N4", "N5", 5, 4, 50),
    ("M06", "N5", "N1", 1, 1, 60),
    ("M07", "N2", "N4", 1, 2, 70),
]

# readings: 表号 -> 整数升；makeup: 节点 -> 净补水（补水-外排，整数升）
SAMPLE_ROUNDS = [
    {
        "round_no": 1,
        "filename": "round_1.csv",
        "readings": {"M01": 1000, "M02": 400, "M03": 200, "M04": 620,
                     "M05": 328, "M06": 1000, "M07": 400},
        "makeup": {"N1": 0, "N2": 0, "N3": 20, "N4": 10, "N5": -30},
    },
    {
        "round_no": 2,
        "filename": "round_2.csv",
        "readings": {"M01": 1500, "M02": 600, "M03": 300, "M04": 930,
                     "M05": 496, "M06": 1500, "M07": 600},
        "makeup": {"N1": 0, "N2": 0, "N3": 30, "N4": 20, "N5": -50},
    },
    {
        "round_no": 3,
        "filename": "round_3.csv",
        "readings": {"M01": 1200, "M02": 480, "M03": 250, "M04": 745,
                     "M05": 412, "M06": 1230, "M07": 500},
        "makeup": {"N1": -30, "N2": 20, "N3": 25, "N4": 15, "N5": -30},
    },
]

# 供 samples/ 目录生成的第 4 轮：good 可配平；bad 为故意制造读数错误的退回样例
SAMPLE_ROUND_4_GOOD = {
    "round_no": 4,
    "filename": "round_4_good.csv",
    "readings": {"M01": 1100, "M02": 440, "M03": 220, "M04": 678,
                 "M05": 360, "M06": 1100, "M07": 440},
    "makeup": {"N1": 0, "N2": 0, "N3": 18, "N4": 10, "N5": -28},
}
SAMPLE_ROUND_4_BAD = {
    "round_no": 4,
    "filename": "round_4_bad.csv",
    # M04 读数由 678 误录为 688，按标定倍率在 N3/N5 产生 +10/-10 残差
    "readings": {"M01": 1100, "M02": 440, "M03": 220, "M04": 688,
                 "M05": 360, "M06": 1100, "M07": 440},
    "makeup": {"N1": 0, "N2": 0, "N3": 18, "N4": 10, "N5": -28},
}


def insert_sample(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        "INSERT INTO experiment (name, description, conclusion) VALUES (?, ?, ?)",
        (SAMPLE_EXPERIMENT["name"], SAMPLE_EXPERIMENT["description"],
         SAMPLE_EXPERIMENT["conclusion"]),
    )
    exp_id = cur.lastrowid

    meter_id: dict[str, int] = {}
    for meter_no, start, end, num, den, order in SAMPLE_SEGMENTS:
        scur = conn.execute(
            "INSERT INTO segment (experiment_id, meter_no, start_node, end_node,"
            " cal_num, cal_den, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (exp_id, meter_no, start, end, num, den, order),
        )
        meter_id[meter_no] = scur.lastrowid

    segments = [
        Segment(id=meter_id[m], meter_no=m, start_node=s, end_node=e,
                 cal=Fraction(n, d))
        for (m, s, e, n, d, _o) in SAMPLE_SEGMENTS
    ]
    nodes = []
    for _m, s, e, *_ in SAMPLE_SEGMENTS:
        for node in (s, e):
            if node not in nodes:
                nodes.append(node)

    for rdef in SAMPLE_ROUNDS:
        rcur = conn.execute(
            "INSERT INTO round (experiment_id, round_no, source, filename, csv_text)"
            " VALUES (?, ?, 'csv', ?, ?)",
            (exp_id, rdef["round_no"], rdef["filename"],
             render_round_csv(segments, nodes,
                              readings={meter_id[m]: v for m, v in rdef["readings"].items()},
                              makeup=rdef["makeup"])),
        )
        round_id = rcur.lastrowid
        for meter_no, liters in rdef["readings"].items():
            conn.execute(
                "INSERT INTO reading (round_id, segment_id, liters) VALUES (?, ?, ?)",
                (round_id, meter_id[meter_no], liters),
            )
        for node, liters in rdef["makeup"].items():
            conn.execute(
                "INSERT INTO node_makeup (round_id, node, liters) VALUES (?, ?, ?)",
                (round_id, node, liters),
            )
    dbmod.add_log(conn, exp_id, "seed", "info",
                  "系统启动时写入带样例的试验（3 个已接受轮次）",
                  round_no=None, filename="seed")
    conn.commit()
    return exp_id


def seed_sample_if_empty(conn: sqlite3.Connection) -> bool:
    count = conn.execute("SELECT COUNT(*) FROM experiment").fetchone()[0]
    if count > 0:
        return False
    insert_sample(conn)
    return True


def ensure_seed(db_path: str | Path | None = None) -> None:
    path = Path(db_path) if db_path is not None else Path(
        os.environ.get("DB_PATH", dbmod.DEFAULT_DB_PATH)
    )
    dbmod.init_db(path)
    conn = sqlite3.connect(str(path))
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        seeded = seed_sample_if_empty(conn)
        print(f"[seed] database={path} seeded={seeded}")
    finally:
        conn.close()


def main() -> None:
    ensure_seed()


if __name__ == "__main__":
    main()
