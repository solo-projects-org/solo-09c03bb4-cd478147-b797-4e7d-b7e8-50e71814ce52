#!/usr/bin/env python3
"""关键功能端到端自检（Flask 测试客户端 + 临时 SQLite，不触碰仓库数据）。

用法：
    python scripts/selfcheck.py
全部通过时退出码 0，否则 1。
"""

from __future__ import annotations

import io
import os
import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DB_PATH", str(Path(tempfile.mkdtemp(prefix="cwh-self-")) / "module.db"))

from app.server import create_app  # noqa: E402
from app.balance import analyze  # noqa: E402
from app.db import load_rounds_objects, load_segments_objects  # noqa: E402
from app.seed import SAMPLE_ROUND_4_GOOD  # noqa: E402

CHECKS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    CHECKS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))


def main() -> int:
    db_path = Path(tempfile.mkdtemp(prefix="cwh-selfcheck-")) / "selfcheck.db"
    app = create_app(str(db_path))
    client = app.test_client()
    samples = ROOT / "samples"

    try:
        r = client.get("/healthz")
        check("健康检查 /healthz", r.status_code == 200 and r.get_json() == {"status": "ok"})

        r = client.get("/")
        check("首页列出样例试验", r.status_code == 200 and "循环水系统归档核查样例".encode() in r.data)

        r = client.get("/experiments/1")
        body = r.data.decode("utf-8")
        check("详情页渲染判定/示例/日志区块",
              all(t in body for t in ("不能唯一确定", "替代配平示例", "标准容器复测", "上传与退回日志")))
        check("详情页给出 M03/M07 示例新值", "3/2" in body and "3/4" in body)

        # 直接核对分析结论
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        segs = load_segments_objects(conn, 1)
        rounds = load_rounds_objects(conn, 1)
        a = analyze(segs, rounds)
        uniq = {m.segment.meter_no for m in a["meters"] if m.unique}
        amb = {m.segment.meter_no for m in a["meters"] if not m.unique}
        check("数学分析：秩6/零空间1，唯一=M01,M02,M04,M05,M06",
              a["rank"] == 6 and a["nullity"] == 1 and uniq == {"M01", "M02", "M04", "M05", "M06"}
              and amb == {"M03", "M07"}, f"rank={a['rank']} amb={sorted(amb)}")
        for sid, alt in a["alternatives"].items():
            check(f"反例(segment {sid}) 全正/改值/精确配平",
                  all(k > 0 for k in alt["k_alt"]) and alt["equation_residual_max"] == 0)
        conn.close()

        # 保存结论
        client.post("/experiments/1/conclusion", data={"conclusion": "自检保留结论"})

        # 坏新报 -> 退回
        bad = (samples / "round_4_bad.csv").read_bytes()
        r = client.post("/experiments/1/upload",
                        data={"round_no": "4", "csv_file": (io.BytesIO(bad), "round_4_bad.csv")},
                        content_type="multipart/form-data", follow_redirects=True)
        b = r.data.decode("utf-8")
        conn = sqlite3.connect(str(db_path))
        n_rounds = conn.execute("SELECT COUNT(*) FROM round WHERE experiment_id=1").fetchone()[0]
        log = conn.execute("SELECT status, reason FROM submission_log ORDER BY id DESC LIMIT 1").fetchone()
        conclusion = conn.execute("SELECT conclusion FROM experiment WHERE id=1").fetchone()[0]
        conn.close()
        check("坏 CSV 被退回且不入库", "已退回" in b and n_rounds == 3 and log[0] == "rejected"
              and "N3" in log[1], f"rounds={n_rounds} reason={log[1][:60]}")
        check("退回后归档结论保持不变", conclusion == "自检保留结论")

        # 好新报 -> 接受
        good = (samples / "round_4_good.csv").read_bytes()
        r = client.post("/experiments/1/upload",
                       data={"round_no": "4", "csv_file": (io.BytesIO(good), "round_4_good.csv")},
                       content_type="multipart/form-data", follow_redirects=True)
        check("好 CSV 被接受", r.status_code == 200 and "已上传" in r.data.decode("utf-8"))
        conn = sqlite3.connect(str(db_path))
        r4 = conn.execute("SELECT id FROM round WHERE experiment_id=1 AND round_no=4").fetchone()
        m04 = conn.execute("SELECT id FROM segment WHERE experiment_id=1 AND meter_no='M04'").fetchone()[0]
        lit = conn.execute("SELECT liters FROM reading WHERE round_id=? AND segment_id=?",
                           (r4[0], m04)).fetchone()[0]
        conn.close()
        check("第4轮读数正确入库(M04=678)", lit == 678, f"lit={lit}")

        # 对已存在的第 4 轮上传坏 CSV = 更换被拒，原好数据保留
        r = client.post("/experiments/1/upload",
                        data={"round_no": "4", "csv_file": (io.BytesIO(bad), "round_4_bad.csv")},
                        content_type="multipart/form-data", follow_redirects=True)
        conn = sqlite3.connect(str(db_path))
        lit2 = conn.execute(
            "SELECT r.liters FROM reading r JOIN round rd ON r.round_id=rd.id"
            " JOIN segment s ON r.segment_id=s.id"
            " WHERE rd.experiment_id=1 AND rd.round_no=4 AND s.meter_no='M04'").fetchone()[0]
        action = conn.execute("SELECT action FROM submission_log ORDER BY id DESC LIMIT 1").fetchone()[0]
        conn.close()
        check("更换坏 CSV 被拒且保留原第4轮", "已退回" in r.data.decode("utf-8") and lit2 == 678
              and action == "csv_replace_rejected", f"M04={lit2} action={action}")

        # 手工录入第 5 轮（合法）
        conn = sqlite3.connect(str(db_path))
        segs_rows = conn.execute("SELECT id, meter_no FROM segment WHERE experiment_id=1 ORDER BY id").fetchall()
        conn.close()
        form = {"round_no": "5", "node": ["N1", "N2", "N3", "N4", "N5"]}
        for sid, meter in segs_rows:
            form[f"reading_{sid}"] = str(SAMPLE_ROUND_4_GOOD["readings"][meter])
        for i, n in enumerate(["N1", "N2", "N3", "N4", "N5"]):
            form[f"makeup_{i}"] = str(SAMPLE_ROUND_4_GOOD["makeup"][n])
        r = client.post("/experiments/1/rounds", data=form, follow_redirects=True)
        check("手工合法轮次保存通过", "已保存并通过标定配平" in r.data.decode("utf-8"))

        # 模板与样例下载
        check("CSV 模板下载", client.get("/experiments/1/template.csv").status_code == 200)
        check("样例文件下载", client.get("/samples/round_4_bad.csv").status_code == 200)
        check("方法页", client.get("/method").status_code == 200)

    except Exception:  # noqa: BLE001
        check("自检过程无异常", False, traceback.format_exc().splitlines()[-1])

    print("\n" + "=" * 64)
    passed = sum(1 for _, ok, _ in CHECKS if ok)
    print(f"自检结果：{passed}/{len(CHECKS)} 项通过")
    if passed != len(CHECKS):
        print("失败项：")
        for name, ok, detail in CHECKS:
            if not ok:
                print(f"  - {name}: {detail}")
        return 1
    print("全部关键功能自检通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
