"""Web 层关键流程测试：页面渲染、CSV 上传接受/退回/更换、手工录入、
管段变更配平闸门、结论保留、模板与样例下载。"""

import io
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="cwh-test-")
os.environ["DB_PATH"] = str(Path(_TMP) / "module_app.db")

from app.server import create_app  # noqa: E402
from app.seed import SAMPLE_ROUND_4_BAD, SAMPLE_ROUND_4_GOOD, SAMPLE_SEGMENTS  # noqa: E402


class WebFlowTest(unittest.TestCase):
    def setUp(self):
        self.db_path = Path(tempfile.mkdtemp(prefix="cwh-web-")) / "test.db"
        self.app = create_app(str(self.db_path))
        self.client = self.app.test_client()
        self.samples = ROOT / "samples"

    def conn(self):
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        return c

    def sample_bytes(self, name):
        return (self.samples / name).read_bytes()

    # ---- 页面渲染 -------------------------------------------------------

    def test_home_and_detail_render_sample(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("循环水系统归档核查样例".encode(), r.data)

        r = self.client.get("/experiments/1")
        self.assertEqual(r.status_code, 200)
        body = r.data.decode("utf-8")
        for token in ("M01", "M07", "不能唯一确定", "标准容器复测",
                      "替代配平示例", "归档结论", "上传与退回日志"):
            self.assertIn(token, body, msg=f"详情页缺少 {token}")
        # M03 目标示例把 M03 改为 3/2；M07 目标示例把 M07 改为 3/4
        self.assertIn("3/2", body)
        self.assertIn("3/4", body)
        # 汇总：7 表、3 轮、秩 6
        self.assertIn(">6<", body)

    def test_method_health_template_sample(self):
        self.assertEqual(self.client.get("/method").status_code, 200)
        r = self.client.get("/healthz")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json(), {"status": "ok"})

        r = self.client.get("/experiments/1/template.csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn("kind,code,value", r.data.decode("utf-8-sig"))
        self.assertIn("M07", r.data.decode("utf-8-sig"))

        r = self.client.get("/samples/round_4_bad.csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"M04,688", r.data)
        self.assertEqual(self.client.get("/samples/../server.py").status_code, 404)

    def test_round_csv_download_and_upload_page(self):
        r = self.client.get("/experiments/1/rounds/1/csv")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers.get("Content-Disposition", ""))
        self.assertIn(b"kind,code,value", r.data)
        self.assertEqual(self.client.get("/experiments/1/rounds/999/csv").status_code, 404)

        r = self.client.get("/experiments/1/upload?round_no=2")
        self.assertEqual(r.status_code, 200)
        body = r.data.decode("utf-8")
        self.assertIn("round_4_bad.csv", body)
        self.assertIn('name="round_no"', body)

    # ---- CSV 新报退回 ---------------------------------------------------

    def test_bad_csv_is_rejected_and_state_unchanged(self):
        # 先保存一个自定义归档结论
        r = self.client.post("/experiments/1/conclusion",
                             data={"conclusion": "保留的原结论-ABC"}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)

        before = self.conn().execute("SELECT COUNT(*) FROM round").fetchone()[0]
        self.assertEqual(before, 3)

        r = self.client.post(
            "/experiments/1/upload",
            data={"round_no": "4",
                  "csv_file": (io.BytesIO(self.sample_bytes("round_4_bad.csv")),
                               "round_4_bad.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        body = r.data.decode("utf-8")
        self.assertIn("已退回", body)
        self.assertIn("N3", body)  # 残差节点出现在原因中
        self.assertIn("原试验", body)

        # 第 4 轮没有入库；轮次数仍为 3
        c = self.conn()
        self.assertIsNone(c.execute(
            "SELECT * FROM round WHERE experiment_id=1 AND round_no=4").fetchone())
        self.assertEqual(c.execute("SELECT COUNT(*) FROM round").fetchone()[0], 3)
        log = c.execute(
            "SELECT * FROM submission_log WHERE action='csv_rejected' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(log)
        self.assertEqual(log["status"], "rejected")
        self.assertIn("N3", log["reason"])
        # 结论未被改动
        exp = c.execute("SELECT conclusion FROM experiment WHERE id=1").fetchone()
        self.assertEqual(exp["conclusion"], "保留的原结论-ABC")
        c.close()

    def test_good_csv_accepted_then_replacement(self):
        r = self.client.post(
            "/experiments/1/upload",
            data={"round_no": "4",
                  "csv_file": (io.BytesIO(self.sample_bytes("round_4_good.csv")),
                               "round_4_good.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertEqual(r.status_code, 200)
        self.assertIn("已上传", r.data.decode("utf-8"))
        c = self.conn()
        r4 = c.execute("SELECT * FROM round WHERE experiment_id=1 AND round_no=4").fetchone()
        self.assertIsNotNone(r4)
        self.assertEqual(r4["source"], "csv")
        self.assertEqual(r4["filename"], "round_4_good.csv")
        self.assertEqual(c.execute("SELECT COUNT(*) FROM round").fetchone()[0], 4)
        # M04 读数 678 已入库
        sid_m04 = c.execute("SELECT id FROM segment WHERE experiment_id=1 AND meter_no='M04'").fetchone()["id"]
        lit = c.execute("SELECT liters FROM reading WHERE round_id=? AND segment_id=?",
                        (r4["id"], sid_m04)).fetchone()["liters"]
        self.assertEqual(lit, SAMPLE_ROUND_4_GOOD["readings"]["M04"])
        c.close()

        # 用 round_1.csv 更换已有第 1 轮 -> 接受且仍为 4 轮
        r = self.client.post(
            "/experiments/1/upload",
            data={"round_no": "1",
                  "csv_file": (io.BytesIO(self.sample_bytes("round_1.csv")), "round_1.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn("已更换", r.data.decode("utf-8"))
        c = self.conn()
        self.assertEqual(c.execute("SELECT COUNT(*) FROM round WHERE experiment_id=1").fetchone()[0], 4)
        log = c.execute(
            "SELECT action FROM submission_log WHERE experiment_id=1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertEqual(log["action"], "csv_replaced")
        c.close()

        # 接受第 4 轮后分析页仍正常，且并联表仍不可唯一（比例依赖保持）
        body = self.client.get("/experiments/1").data.decode("utf-8")
        self.assertIn("M03", body)
        self.assertIn("不能唯一确定", body)

    def test_malformed_csv_rejected(self):
        bad = "kind,code,value\nmeter,M01,not-an-int\n".encode()
        r = self.client.post(
            "/experiments/1/upload",
            data={"round_no": "9", "csv_file": (io.BytesIO(bad), "x.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn("CSV 格式/数值错误", r.data.decode("utf-8"))
        self.assertIsNone(self.conn().execute(
            "SELECT * FROM round WHERE experiment_id=1 AND round_no=9").fetchone())

    def test_csv_unknown_meter_rejected(self):
        data = ["kind,code,value"]
        for m, *_ in SAMPLE_SEGMENTS:
            data.append(f"meter,{m},100")
        for n in ("N1", "N2", "N3", "N4", "N5"):
            data.append(f"node,{n},0")
        data.append("meter,M999,10")  # 未登记表号
        raw = ("\n".join(data)).encode()
        r = self.client.post(
            "/experiments/1/upload",
            data={"round_no": "9", "csv_file": (io.BytesIO(raw), "x.csv")},
            content_type="multipart/form-data", follow_redirects=True,
        )
        self.assertIn("未登记的表号", r.data.decode("utf-8"))

    # ---- 手工录入 -------------------------------------------------------

    def _manual_form(self, round_no: int, readings: dict, makeup: dict):
        c = self.conn()
        segs = c.execute("SELECT id, meter_no FROM segment WHERE experiment_id=1 ORDER BY id").fetchall()
        nodes = ["N1", "N2", "N3", "N4", "N5"]
        c.close()
        data = {"round_no": str(round_no)}
        for s in segs:
            data[f"reading_{s['id']}"] = str(readings[s["meter_no"]])
        data["node"] = nodes
        for i, n in enumerate(nodes):
            data[f"makeup_{i}"] = str(makeup[n])
        return data

    def test_manual_create_valid_and_invalid(self):
        form = self._manual_form(5, SAMPLE_ROUND_4_GOOD["readings"],
                                 SAMPLE_ROUND_4_GOOD["makeup"])
        r = self.client.post("/experiments/1/rounds", data=form, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("已保存并通过标定配平", r.data.decode("utf-8"))
        c = self.conn()
        self.assertIsNotNone(c.execute(
            "SELECT * FROM round WHERE experiment_id=1 AND round_no=5").fetchone())
        c.close()

        bad_makeup = dict(SAMPLE_ROUND_4_GOOD["makeup"])
        bad_makeup["N3"] = 999
        form_bad = self._manual_form(6, SAMPLE_ROUND_4_GOOD["readings"], bad_makeup)
        r = self.client.post("/experiments/1/rounds", data=form_bad, follow_redirects=True)
        body = r.data.decode("utf-8")
        self.assertIn("已退回", body)
        self.assertIsNone(self.conn().execute(
            "SELECT * FROM round WHERE experiment_id=1 AND round_no=6").fetchone())

    # ---- 试验与管段管理闸门 ---------------------------------------------

    def test_create_experiment_and_segment(self):
        r = self.client.post("/experiments",
                             data={"name": "  测试试验 T1  ", "description": "d"},
                             follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("测试试验 T1", r.data.decode("utf-8"))
        c = self.conn()
        eid = c.execute("SELECT id FROM experiment WHERE name='测试试验 T1'").fetchone()["id"]
        c.close()

        r = self.client.post(f"/experiments/{eid}/segments/add",
                             data={"meter_no": "M9", "start_node": "A", "end_node": "B",
                                   "cal": "3/2"}, follow_redirects=True)
        self.assertIn("管段 M9 已添加", r.data.decode("utf-8"))
        c = self.conn()
        row = c.execute("SELECT cal_num, cal_den FROM segment WHERE experiment_id=? AND meter_no='M9'",
                        (eid,)).fetchone()
        self.assertEqual((row["cal_num"], row["cal_den"]), (3, 2))
        # 重复表号
        r = self.client.post(f"/experiments/{eid}/segments/add",
                             data={"meter_no": "M9", "start_node": "A", "end_node": "C",
                                   "cal": "1"}, follow_redirects=True)
        body = r.data.decode("utf-8")
        self.assertIn("M9", body)
        self.assertIn("已存在，表号不能重复", body)
        c.close()

    def test_segment_cal_edit_breaking_balance_rejected(self):
        # M01 标定 1 -> 2 会使三轮全部不平，必须拒绝且原值保留
        r = self.client.post("/experiments/1/segments/1/edit",
                             data={"meter_no": "M01", "start_node": "N1", "end_node": "N2",
                                   "cal": "2"}, follow_redirects=True)
        body = r.data.decode("utf-8")
        self.assertIn("已拒绝修改", body)
        c = self.conn()
        row = c.execute("SELECT cal_num, cal_den FROM segment WHERE id=1").fetchone()
        self.assertEqual((row["cal_num"], row["cal_den"]), (1, 1))
        log = c.execute(
            "SELECT action, status FROM submission_log WHERE action='segment_edit_rejected'"
            " ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNotNone(log)
        c.close()

    def test_delete_segment_with_balancing_readings_rejected(self):
        r = self.client.post("/experiments/1/segments/1/delete", follow_redirects=True)
        self.assertIn("已拒绝", r.data.decode("utf-8"))
        c = self.conn()
        self.assertIsNotNone(c.execute("SELECT * FROM segment WHERE id=1").fetchone())
        c.close()

    def test_round_delete(self):
        # 先接受第 4 轮再删除
        self.client.post(
            "/experiments/1/upload",
            data={"round_no": "4",
                  "csv_file": (io.BytesIO(self.sample_bytes("round_4_good.csv")), "g.csv")},
            content_type="multipart/form-data")
        c = self.conn()
        rid = c.execute("SELECT id FROM round WHERE experiment_id=1 AND round_no=4").fetchone()["id"]
        c.close()
        r = self.client.post(f"/experiments/1/rounds/{rid}/delete", follow_redirects=True)
        self.assertIn("第 4 轮已删除", r.data.decode("utf-8"))
        self.assertIsNone(self.conn().execute(
            "SELECT * FROM round WHERE id=?", (rid,)).fetchone())


if __name__ == "__main__":
    unittest.main(verbosity=2)
