"""Flask 应用：循环水试验水表倍率核查台。

运行：
    本地：DB_PATH=/tmp/... python -m app.server
    Docker：docker compose up --build（见 Dockerfile / docker-compose.yml）
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import replace
from pathlib import Path

from flask import (Flask, Response, abort, flash, redirect, render_template,
                   request, send_from_directory, url_for)

from . import db as dbmod
from .balance import (Fraction, Segment, analyze, check_round, fraction_text,
                      parse_int_liters, parse_multiplier)
from .csvio import parse_round_csv, render_round_csv
from .seed import ensure_seed

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = PROJECT_ROOT / "samples"

SAMPLE_FILE_INFO = {
    "round_1.csv": "样例第 1 轮（与种子数据一致，可用于重复上传/更换）",
    "round_2.csv": "样例第 2 轮（高负荷）",
    "round_3.csv": "样例第 3 轮（中负荷）",
    "round_4_good.csv": "第 4 轮·可配平新报：上传后应被接受，分析结果更新",
    "round_4_bad.csv": "第 4 轮·按标定倍率无法配平的新报：上传后应被退回，原试验与结论不变",
}


def create_app(db_path: str | None = None) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(Path(__file__).parent / "templates"),
        static_folder=str(Path(__file__).parent / "static"),
    )
    app.config["DB_PATH"] = (
        db_path
        or os.environ.get("DB_PATH")
        or str(dbmod.DEFAULT_DB_PATH)
    )
    # flash 消息依赖签名会话；本地/容器默认值仅用于单机核查台，可用 SECRET_KEY 覆盖。
    app.config["SECRET_KEY"] = os.environ.get(
        "SECRET_KEY", "circulating-water-meter-check-local-secret-2026"
    )
    app.config["MAX_CONTENT_LENGTH"] = 4 * 1024 * 1024  # 4 MB
    dbmod.init_app(app)
    ensure_seed(app.config["DB_PATH"])

    @app.template_filter("frac")
    def _frac(value: Fraction | None) -> str:
        return "" if value is None else fraction_text(value)

    @app.template_filter("dec")
    def _dec(value: Fraction | None) -> str:
        if value is None:
            return ""
        return f"{float(value):.4f}".rstrip("0").rstrip(".")

    # ------------------------------------------------------------------ 首页

    @app.route("/")
    def index():
        conn = dbmod.get_db()
        cards = []
        for exp in dbmod.list_experiments(conn):
            segs = dbmod.load_segments_objects(conn, exp["id"])
            rounds = dbmod.load_rounds_objects(conn, exp["id"])
            analysis = analyze(segs, rounds) if rounds else None
            cards.append({
                "exp": exp,
                "n_seg": len(segs),
                "n_round": len(rounds),
                "n_unique": sum(1 for m in analysis["meters"] if m.unique) if analysis else 0,
                "n_ambiguous": len(analysis["ambiguous"]) if analysis else 0,
                "rank": analysis["rank"] if analysis else 0,
            })
        return render_template("index.html", cards=cards)

    @app.route("/experiments", methods=["POST"])
    def create_experiment():
        name = (request.form.get("name") or "").strip()
        description = (request.form.get("description") or "").strip()
        if not name:
            flash("试验名称不能为空。", "danger")
            return redirect(url_for("index"))
        conn = dbmod.get_db()
        try:
            cur = conn.execute(
                "INSERT INTO experiment (name, description) VALUES (?, ?)",
                (name, description),
            )
            dbmod.add_log(conn, cur.lastrowid, "experiment_created", "info",
                          "新建试验", filename="")
            conn.commit()
            exp_id = cur.lastrowid
        except sqlite3.IntegrityError:
            flash(f"试验名称 {name!r} 已存在，请换一个名称。", "danger")
            return redirect(url_for("index"))
        flash(f"试验 {name!r} 已创建，请先添加管段（表号、起终节点、标定倍率）。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id))

    # ------------------------------------------------------------------ 详情

    @app.route("/experiments/<int:exp_id>")
    def experiment_detail(exp_id: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        if exp is None:
            abort(404)
        seg_rows = dbmod.list_segments(conn, exp_id)
        round_rows = dbmod.list_rounds(conn, exp_id)
        segments = [Segment.from_row(r) for r in seg_rows]
        rounds = [dbmod.load_round_data(conn, r) for r in round_rows]
        analysis = analyze(segments, rounds)

        report_by_round = {rep["round_id"]: rep for rep in analysis["cal_reports"]}
        reading_map: dict[int, dict[int, int]] = {}
        makeup_map: dict[int, dict[str, int]] = {}
        for r in round_rows:
            rd = dbmod.load_round_data(conn, r)
            reading_map[r["id"]] = rd.readings
            makeup_map[r["id"]] = rd.makeup

        round_views = []
        for r in round_rows:
            rdata = dbmod.load_round_data(conn, r)
            rep = report_by_round.get(r["id"])
            rows = []
            for seg in segments:
                liters = rdata.readings.get(seg.id, 0)
                rows.append({
                    "seg": seg,
                    "liters": liters,
                    "corrected": Fraction(liters) * seg.cal,
                })
            mk_rows = [{"node": n, "liters": rdata.makeup.get(n, 0)}
                       for n in analysis["nodes"]]
            round_views.append({
                "row": r,
                "readings": rows,
                "makeups": mk_rows,
                "report": rep,
            })

        logs = dbmod.list_logs(conn, exp_id, limit=15)
        return render_template(
            "experiment_detail.html",
            exp=exp, segments=segments, seg_rows=seg_rows,
            round_views=round_views, analysis=analysis, logs=logs,
        )

    @app.route("/experiments/<int:exp_id>/conclusion", methods=["POST"])
    def save_conclusion(exp_id: int):
        conn = dbmod.get_db()
        if dbmod.get_experiment(conn, exp_id) is None:
            abort(404)
        conclusion = (request.form.get("conclusion") or "").strip()
        conn.execute("UPDATE experiment SET conclusion = ? WHERE id = ?",
                     (conclusion, exp_id))
        dbmod.add_log(conn, exp_id, "conclusion_saved", "info", "归档结论已人工保存")
        conn.commit()
        flash("归档结论已保存。退回的新报不会改动本结论。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#conclusion")

    # ------------------------------------------------------------------ 管段

    @app.route("/experiments/<int:exp_id>/segments/add", methods=["POST"])
    def add_segment(exp_id: int):
        conn = dbmod.get_db()
        if dbmod.get_experiment(conn, exp_id) is None:
            abort(404)
        meter_no = (request.form.get("meter_no") or "").strip()
        start_node = (request.form.get("start_node") or "").strip()
        end_node = (request.form.get("end_node") or "").strip()
        cal_text = request.form.get("cal") or ""
        if not meter_no or not start_node or not end_node:
            flash("表号、起节点、终节点均不能为空。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        if start_node == end_node:
            flash(f"管段 {meter_no} 的起节点与终节点不能相同。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        try:
            cal = parse_multiplier(cal_text)
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

        max_order = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM segment WHERE experiment_id = ?",
            (exp_id,),
        ).fetchone()[0]
        try:
            conn.execute(
                "INSERT INTO segment (experiment_id, meter_no, start_node, end_node,"
                " cal_num, cal_den, sort_order) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (exp_id, meter_no, start_node, end_node, cal.numerator, cal.denominator,
                 max_order + 10),
            )
            dbmod.add_log(conn, exp_id, "segment_added", "info",
                          f"新增管段 {meter_no}：{start_node}→{end_node}，标定倍率 {fraction_text(cal)}")
            conn.commit()
        except sqlite3.IntegrityError:
            flash(f"本试验中表号 {meter_no!r} 已存在，表号不能重复。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        flash(f"管段 {meter_no} 已添加。历史轮次中该表读数按 0 计，可在轮次中补填或上传 CSV。",
              "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

    @app.route("/experiments/<int:exp_id>/segments/<int:sid>/edit", methods=["POST"])
    def edit_segment(exp_id: int, sid: int):
        conn = dbmod.get_db()
        seg_row = conn.execute(
            "SELECT * FROM segment WHERE id = ? AND experiment_id = ?", (sid, exp_id)
        ).fetchone()
        if seg_row is None:
            abort(404)
        meter_no = (request.form.get("meter_no") or "").strip()
        start_node = (request.form.get("start_node") or "").strip()
        end_node = (request.form.get("end_node") or "").strip()
        try:
            cal = parse_multiplier(request.form.get("cal") or "")
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        if not meter_no or not start_node or not end_node or start_node == end_node:
            flash("表号/节点填写有误：节点不能为空且起终不能相同。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        dup = conn.execute(
            "SELECT 1 FROM segment WHERE experiment_id = ? AND meter_no = ? AND id <> ?",
            (exp_id, meter_no, sid),
        ).fetchone()
        if dup:
            flash(f"表号 {meter_no!r} 已被其他管段占用。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

        # 用修改后的管段对全部历史轮次复算标定配平；不通过则拒绝修改，保持原数据。
        segments = dbmod.load_segments_objects(conn, exp_id)
        updated = []
        for s in segments:
            if s.id == sid:
                updated.append(type(s)(s.id, meter_no, start_node, end_node, cal))
            else:
                updated.append(s)
        rounds = dbmod.load_rounds_objects(conn, exp_id)
        failures = []
        for rnd in rounds:
            rep = check_round(updated, rnd, [s.cal for s in updated])
            if not rep["balanced"]:
                bad = "；".join(f"{n} 残差 {fraction_text(r)}" for n, r in rep["bad"].items())
                failures.append(f"第 {rnd.round_no} 轮：{bad}")
        if failures:
            reason = "修改管段将使历史轮次不再按标定倍率配平，已拒绝修改：" + " | ".join(failures[:3])
            dbmod.add_log(conn, exp_id, "segment_edit_rejected", "rejected", reason,
                          filename=seg_row["meter_no"])
            conn.commit()
            flash(reason + "。请先调整相关轮次后再修改管段。", "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

        conn.execute(
            "UPDATE segment SET meter_no=?, start_node=?, end_node=?,"
            " cal_num=?, cal_den=? WHERE id=?",
            (meter_no, start_node, end_node, cal.numerator, cal.denominator, sid),
        )
        dbmod.add_log(conn, exp_id, "segment_edited", "info",
                      f"修改管段 {seg_row['meter_no']} -> {meter_no}，"
                      f"标定倍率 {fraction_text(Fraction(seg_row['cal_num'], seg_row['cal_den']))}"
                      f" -> {fraction_text(cal)}")
        conn.commit()
        flash(f"管段 {meter_no} 已更新，全部历史轮次仍按新标定倍率配平。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

    @app.route("/experiments/<int:exp_id>/segments/<int:sid>/delete", methods=["POST"])
    def delete_segment(exp_id: int, sid: int):
        conn = dbmod.get_db()
        seg_row = conn.execute(
            "SELECT * FROM segment WHERE id = ? AND experiment_id = ?", (sid, exp_id)
        ).fetchone()
        if seg_row is None:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        remaining = [s for s in segments if s.id != sid]
        rounds = dbmod.load_rounds_objects(conn, exp_id)
        failures = []
        for rnd in rounds:
            r2 = replace(rnd, readings={k: v for k, v in rnd.readings.items() if k != sid})
            rep = check_round(remaining, r2, [s.cal for s in remaining])
            if not rep["balanced"]:
                bad = "；".join(f"{n} 残差 {fraction_text(r)}" for n, r in rep["bad"].items())
                failures.append(f"第 {rnd.round_no} 轮：{bad}")
        if failures:
            reason = "删除管段将破坏历史轮次配平，已拒绝：" + " | ".join(failures[:3])
            dbmod.add_log(conn, exp_id, "segment_delete_rejected", "rejected", reason,
                          filename=seg_row["meter_no"])
            conn.commit()
            flash(reason, "danger")
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")
        conn.execute("DELETE FROM segment WHERE id = ?", (sid,))  # 级联删除读数
        dbmod.add_log(conn, exp_id, "segment_deleted", "info",
                      f"删除管段 {seg_row['meter_no']}（其读数一并删除）")
        conn.commit()
        flash(f"管段 {seg_row['meter_no']} 已删除。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#segments")

    # ------------------------------------------------------------------ 轮次手工录入

    def _parse_manual_form(form, segments, nodes):
        errors: list[str] = []
        readings: dict[int, int] = {}
        reading_values: dict[int, str] = {}
        for seg in segments:
            raw = form.get(f"reading_{seg.id}", "")
            reading_values[seg.id] = raw
            try:
                readings[seg.id] = parse_int_liters(raw, field_name=f"表 {seg.meter_no} 的读数")
            except ValueError as exc:
                errors.append(str(exc))
                readings[seg.id] = 0
        makeup: dict[str, int] = {}
        makeup_values: dict[str, str] = {}
        node_list = form.getlist("node")
        for i, node in enumerate(node_list):
            raw = form.get(f"makeup_{i}", "")
            makeup_values[node] = raw
            try:
                makeup[node] = parse_int_liters(
                    raw, field_name=f"节点 {node} 的净补水量", allow_negative=True)
            except ValueError as exc:
                errors.append(str(exc))
                makeup[node] = 0
        return readings, makeup, reading_values, makeup_values, errors

    def _balance_failure_reason(rep) -> str:
        return "按标定倍率无法配平：" + "；".join(
            f"节点 {n} 残差 {fraction_text(r)} 升（残差=校正流出−校正流入−净补水，应为 0）"
            for n, r in rep["bad"].items()
        )

    @app.route("/experiments/<int:exp_id>/rounds/new")
    def new_round(exp_id: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        if exp is None:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        next_no = conn.execute(
            "SELECT COALESCE(MAX(round_no), 0) + 1 FROM round WHERE experiment_id = ?",
            (exp_id,),
        ).fetchone()[0]
        return render_template(
            "round_edit.html", exp=exp, segments=segments, nodes=nodes,
            round_row=None, round_no=next_no,
            reading_values={s.id: "0" for s in segments},
            makeup_values={n: "0" for n in nodes},
            errors=[], mode="new",
        )

    @app.route("/experiments/<int:exp_id>/rounds", methods=["POST"])
    def create_round(exp_id: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        if exp is None:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        try:
            round_no = parse_int_liters(request.form.get("round_no"), field_name="轮次号")
            if round_no < 1:
                raise ValueError("轮次号必须为正整数")
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("new_round", exp_id=exp_id))
        if dbmod.get_round_by_no(conn, exp_id, round_no) is not None:
            flash(f"第 {round_no} 轮已存在，请在该轮编辑页修改或用 CSV 更换。", "warning")
            existing = dbmod.get_round_by_no(conn, exp_id, round_no)
            return redirect(url_for("edit_round", exp_id=exp_id, rid=existing["id"]))

        readings, makeup, rv, mv, errors = _parse_manual_form(request.form, segments, nodes)
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template(
                "round_edit.html", exp=exp, segments=segments, nodes=nodes,
                round_row=None, round_no=round_no, reading_values=rv,
                makeup_values=mv, errors=errors, mode="new",
            )

        candidate = type("R", (), {"id": None, "round_no": round_no,
                                   "readings": readings, "makeup": makeup})()
        rep = check_round(segments, candidate)
        if not rep["balanced"]:
            reason = _balance_failure_reason(rep)
            dbmod.add_log(conn, exp_id, "manual_rejected", "rejected", reason,
                          round_no=round_no, filename="手工录入")
            conn.commit()
            flash("新报" + reason + "。已退回，未保存任何数据，原试验与结论不变。", "danger")
            return render_template(
                "round_edit.html", exp=exp, segments=segments, nodes=nodes,
                round_row=None, round_no=round_no, reading_values=rv,
                makeup_values=mv, errors=[reason], mode="new",
            )

        cur = conn.execute(
            "INSERT INTO round (experiment_id, round_no, source) VALUES (?, ?, 'manual')",
            (exp_id, round_no),
        )
        rid = cur.lastrowid
        for seg in segments:
            conn.execute(
                "INSERT INTO reading (round_id, segment_id, liters) VALUES (?, ?, ?)",
                (rid, seg.id, readings[seg.id]),
            )
        for node in nodes:
            conn.execute(
                "INSERT INTO node_makeup (round_id, node, liters) VALUES (?, ?, ?)",
                (rid, node, makeup[node]),
            )
        dbmod.add_log(conn, exp_id, "manual_saved", "accepted",
                      f"手工录入第 {round_no} 轮，标定配平通过", round_no=round_no)
        conn.commit()
        flash(f"第 {round_no} 轮已保存并通过标定配平校验，可唯一性分析已更新。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#rounds")

    @app.route("/experiments/<int:exp_id>/rounds/<int:rid>/edit")
    def edit_round(exp_id: int, rid: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        rrow = dbmod.get_round(conn, rid)
        if exp is None or rrow is None or rrow["experiment_id"] != exp_id:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        rdata = dbmod.load_round_data(conn, rrow)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        for n in rdata.makeup:
            if n not in nodes:
                nodes.append(n)
        return render_template(
            "round_edit.html", exp=exp, segments=segments, nodes=nodes,
            round_row=rrow, round_no=rrow["round_no"],
            reading_values={s.id: str(rdata.readings.get(s.id, 0)) for s in segments},
            makeup_values={n: str(rdata.makeup.get(n, 0)) for n in nodes},
            errors=[], mode="edit",
        )

    @app.route("/experiments/<int:exp_id>/rounds/<int:rid>", methods=["POST"])
    def update_round(exp_id: int, rid: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        rrow = dbmod.get_round(conn, rid)
        if exp is None or rrow is None or rrow["experiment_id"] != exp_id:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        readings, makeup, rv, mv, errors = _parse_manual_form(request.form, segments, nodes)
        if errors:
            for e in errors:
                flash(e, "danger")
            return render_template(
                "round_edit.html", exp=exp, segments=segments, nodes=nodes,
                round_row=rrow, round_no=rrow["round_no"], reading_values=rv,
                makeup_values=mv, errors=errors, mode="edit",
            )
        candidate = type("R", (), {"id": rid, "round_no": rrow["round_no"],
                                   "readings": readings, "makeup": makeup})()
        rep = check_round(segments, candidate)
        if not rep["balanced"]:
            reason = _balance_failure_reason(rep)
            dbmod.add_log(conn, exp_id, "manual_rejected", "rejected", reason,
                          round_no=rrow["round_no"], filename="手工修改")
            conn.commit()
            flash("修改后" + reason + "。本次修改已退回，保留原轮次数据与原结论。", "danger")
            return render_template(
                "round_edit.html", exp=exp, segments=segments, nodes=nodes,
                round_row=rrow, round_no=rrow["round_no"], reading_values=rv,
                makeup_values=mv, errors=[reason], mode="edit",
            )

        conn.execute("DELETE FROM reading WHERE round_id = ?", (rid,))
        conn.execute("DELETE FROM node_makeup WHERE round_id = ?", (rid,))
        for seg in segments:
            conn.execute(
                "INSERT INTO reading (round_id, segment_id, liters) VALUES (?, ?, ?)",
                (rid, seg.id, readings[seg.id]),
            )
        for node in nodes:
            conn.execute(
                "INSERT INTO node_makeup (round_id, node, liters) VALUES (?, ?, ?)",
                (rid, node, makeup[node]),
            )
        conn.execute("UPDATE round SET updated_at = datetime('now','localtime') WHERE id = ?",
                     (rid,))
        dbmod.add_log(conn, exp_id, "manual_saved", "accepted",
                      f"手工修改第 {rrow['round_no']} 轮，标定配平通过",
                      round_no=rrow["round_no"], filename=rrow["filename"])
        conn.commit()
        flash(f"第 {rrow['round_no']} 轮修改已保存并通过配平校验。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#rounds")

    @app.route("/experiments/<int:exp_id>/rounds/<int:rid>/delete", methods=["POST"])
    def delete_round(exp_id: int, rid: int):
        conn = dbmod.get_db()
        rrow = dbmod.get_round(conn, rid)
        if rrow is None or rrow["experiment_id"] != exp_id:
            abort(404)
        rn = rrow["round_no"]
        conn.execute("DELETE FROM round WHERE id = ?", (rid,))
        dbmod.add_log(conn, exp_id, "round_deleted", "info", f"删除第 {rn} 轮", round_no=rn)
        conn.commit()
        flash(f"第 {rn} 轮已删除，可唯一性分析已重新计算。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#rounds")

    # ------------------------------------------------------------------ CSV 上传/更换

    @app.route("/experiments/<int:exp_id>/upload")
    def upload_page(exp_id: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        if exp is None:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        rounds = dbmod.list_rounds(conn, exp_id)
        next_no = (max((r["round_no"] for r in rounds), default=0)) + 1
        try:
            preset = int(request.args.get("round_no") or next_no)
        except ValueError:
            preset = next_no
        sample_files = [
            {"name": name, "desc": SAMPLE_FILE_INFO.get(name, "")}
            for name in sorted(SAMPLE_FILE_INFO) if (SAMPLES_DIR / name).exists()
        ]
        return render_template("upload.html", exp=exp, segments=segments, nodes=nodes,
                               rounds=rounds, preset_round=preset,
                               sample_files=sample_files)

    @app.route("/experiments/<int:exp_id>/upload", methods=["POST"])
    def upload_csv(exp_id: int):
        conn = dbmod.get_db()
        exp = dbmod.get_experiment(conn, exp_id)
        if exp is None:
            abort(404)
        try:
            round_no = parse_int_liters(request.form.get("round_no"), field_name="轮次号")
            if round_no < 1:
                raise ValueError("轮次号必须为正整数")
        except ValueError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("upload_page", exp_id=exp_id))

        upload = request.files.get("csv_file")
        if upload is None or not upload.filename:
            flash("请选择要上传的 CSV 文件。", "danger")
            return redirect(url_for("upload_page", exp_id=exp_id, round_no=round_no))
        filename = Path(upload.filename).name
        if not filename.lower().endswith(".csv"):
            flash("仅支持 .csv 文件。", "danger")
            return redirect(url_for("upload_page", exp_id=exp_id, round_no=round_no))
        raw = upload.read()
        if not raw.strip():
            flash("CSV 文件为空。", "danger")
            return redirect(url_for("upload_page", exp_id=exp_id, round_no=round_no))

        parsed = parse_round_csv(raw)
        if parsed.errors:
            reason = "CSV 格式/数值错误：" + "；".join(parsed.errors[:8])
            dbmod.add_log(conn, exp_id, "csv_rejected", "rejected", reason,
                          round_no=round_no, filename=filename)
            conn.commit()
            flash(reason + " 本次上传已退回，未改动任何数据。", "danger")
            return redirect(url_for("upload_page", exp_id=exp_id, round_no=round_no))

        segments = dbmod.load_segments_objects(conn, exp_id)
        topo_nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in topo_nodes:
                    topo_nodes.append(n)
        meter_by_no = {s.meter_no: s for s in segments}

        unknown_meters = [m for m in parsed.readings_by_meter if m not in meter_by_no]
        unknown_nodes = [n for n in parsed.makeup_by_node if n not in topo_nodes]
        missing_meters = [s.meter_no for s in segments if s.meter_no not in parsed.readings_by_meter]
        missing_nodes = [n for n in topo_nodes if n not in parsed.makeup_by_node]
        mapping_errors = []
        if unknown_meters:
            mapping_errors.append("CSV 中存在本试验未登记的表号：" + "、".join(unknown_meters))
        if unknown_nodes:
            mapping_errors.append("CSV 中存在拓扑里没有的节点：" + "、".join(unknown_nodes))
        if missing_meters:
            mapping_errors.append("CSV 缺少这些表的读数行：" + "、".join(missing_meters))
        if missing_nodes:
            mapping_errors.append("CSV 缺少这些节点的净补水行：" + "、".join(missing_nodes))
        if mapping_errors:
            reason = "CSV 与管段/节点台账不一致：" + "；".join(mapping_errors)
            dbmod.add_log(conn, exp_id, "csv_rejected", "rejected", reason,
                          round_no=round_no, filename=filename)
            conn.commit()
            flash(reason + " 本次上传已退回，未改动任何数据。", "danger")
            return redirect(url_for("upload_page", exp_id=exp_id, round_no=round_no))

        readings = {meter_by_no[m].id: v for m, v in parsed.readings_by_meter.items()}
        makeup = {n: parsed.makeup_by_node[n] for n in topo_nodes}
        existing = dbmod.get_round_by_no(conn, exp_id, round_no)
        candidate = type("R", (), {"id": existing["id"] if existing else None,
                                     "round_no": round_no,
                                     "readings": readings, "makeup": makeup})()
        rep = check_round(segments, candidate)
        if not rep["balanced"]:
            reason = _balance_failure_reason(rep)
            action = "csv_replace_rejected" if existing else "csv_rejected"
            dbmod.add_log(conn, exp_id, action, "rejected", reason,
                          round_no=round_no, filename=filename)
            conn.commit()
            flash(
                f"第 {round_no} 轮新报{reason}。按规程退回该新报，"
                "原试验的各轮数据、可唯一性结论与归档结论均保持不变。",
                "danger",
            )
            return redirect(url_for("experiment_detail", exp_id=exp_id) + "#logs")

        text = raw.decode("utf-8", errors="replace")
        if existing:
            rid = existing["id"]
            conn.execute("DELETE FROM reading WHERE round_id = ?", (rid,))
            conn.execute("DELETE FROM node_makeup WHERE round_id = ?", (rid,))
            conn.execute(
                "UPDATE round SET source='csv', filename=?, csv_text=?,"
                " updated_at=datetime('now','localtime') WHERE id=?",
                (filename, text, rid),
            )
            action = "csv_replaced"
            ok_msg = f"第 {round_no} 轮 CSV 已更换并通过标定配平校验，旧数据已被替换。"
            log_reason = f"更换 CSV（{filename}），配平通过"
        else:
            cur = conn.execute(
                "INSERT INTO round (experiment_id, round_no, source, filename, csv_text)"
                " VALUES (?, ?, 'csv', ?, ?)",
                (exp_id, round_no, filename, text),
            )
            rid = cur.lastrowid
            action = "csv_accepted"
            ok_msg = f"第 {round_no} 轮 CSV（{filename}）已上传并通过标定配平校验。"
            log_reason = f"上传 CSV（{filename}），配平通过"
        for seg in segments:
            conn.execute(
                "INSERT INTO reading (round_id, segment_id, liters) VALUES (?, ?, ?)",
                (rid, seg.id, readings[seg.id]),
            )
        for node in topo_nodes:
            conn.execute(
                "INSERT INTO node_makeup (round_id, node, liters) VALUES (?, ?, ?)",
                (rid, node, makeup[node]),
            )
        dbmod.add_log(conn, exp_id, action, "accepted", log_reason,
                      round_no=round_no, filename=filename)
        conn.commit()
        flash(ok_msg + " 可唯一性分析已按全部已接受轮次重新计算。", "success")
        return redirect(url_for("experiment_detail", exp_id=exp_id) + "#rounds")

    @app.route("/experiments/<int:exp_id>/template.csv")
    def csv_template(exp_id: int):
        conn = dbmod.get_db()
        if dbmod.get_experiment(conn, exp_id) is None:
            abort(404)
        segments = dbmod.load_segments_objects(conn, exp_id)
        nodes = []
        for s in segments:
            for n in (s.start_node, s.end_node):
                if n not in nodes:
                    nodes.append(n)
        round_no = request.args.get("round_no")
        readings = None
        makeup = None
        fname = "round_template.csv"
        if round_no and round_no.isdigit():
            rrow = dbmod.get_round_by_no(conn, exp_id, int(round_no))
            if rrow:
                rdata = dbmod.load_round_data(conn, rrow)
                readings = rdata.readings
                makeup = rdata.makeup
                fname = f"round_{rrow['round_no']}_template.csv"
        content = render_round_csv(segments, nodes, readings=readings, makeup=makeup,
                                   round_no=round_no)
        return Response(
            content,
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    @app.route("/experiments/<int:exp_id>/rounds/<int:rid>/csv")
    def round_csv_download(exp_id: int, rid: int):
        conn = dbmod.get_db()
        rrow = dbmod.get_round(conn, rid)
        if rrow is None or rrow["experiment_id"] != exp_id or not rrow["csv_text"]:
            abort(404)
        fname = rrow["filename"] or f"round_{rrow['round_no']}.csv"
        return Response(
            rrow["csv_text"],
            mimetype="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )

    # ------------------------------------------------------------------ 样例文件与方法

    @app.route("/samples/<path:filename>")
    def sample_file(filename: str):
        if not filename.lower().endswith(".csv") or "/" in filename or "\\" in filename:
            abort(404)
        if not (SAMPLES_DIR / filename).is_file():
            abort(404)
        return send_from_directory(str(SAMPLES_DIR), filename, as_attachment=True)

    @app.route("/method")
    def method():
        return render_template("method.html")

    @app.route("/healthz")
    def healthz():
        return {"status": "ok"}

    @app.errorhandler(404)
    def not_found(_e):
        return render_template("404.html"), 404

    return app


app = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
