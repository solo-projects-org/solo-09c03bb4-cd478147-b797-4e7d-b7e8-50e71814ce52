"""轮次 CSV 的解析与模板生成。

规范的长表格式（每行一条读数或一个节点净补水）：

    kind,code,value
    meter,M01,1000
    node,N1,0

也接受中文表头 ``类型,编号,数值`` 以及常见别名；kind 可取
``meter/表/水表/读数`` 与 ``node/节点/补水/净补水``。
数值均为整数升；节点净补水允许负数（补水减外排），表读数不允许负数。
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from .balance import parse_int_liters

METER_KINDS = {"meter", "m", "表", "水表", "表计", "读数", "meter_reading"}
NODE_KINDS = {"node", "n", "节点", "结点", "补水", "净补水", "净补水量", "makeup"}

HEADER_ALIASES = {
    "kind": {"kind", "type", "类别", "类型", "项目", "数据类型", "记录类型"},
    "code": {"code", "id", "no", "编号", "表号", "节点", "名称", "代码", "表号/节点", "meter"},
    "value": {"value", "val", "数值", "值", "读数", "读数(升)", "读数（升）",
              "读数整数升", "净补水量", "净补水", "补水量", "升", "liters", "litre", "liters"},
}


def _norm_header(h: str) -> str:
    return (h or "").strip().lower().replace(" ", "").replace("　", "") \
        .replace("（", "(").replace("）", ")")


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


@dataclass
class ParsedCsv:
    readings_by_meter: dict[str, int] = field(default_factory=dict)
    makeup_by_node: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    row_count: int = 0


def parse_round_csv(raw: bytes | str) -> ParsedCsv:
    """解析上传的轮次 CSV。只做格式层面的解析与整数校验，不做拓扑/配平校验。"""
    if isinstance(raw, bytes):
        text = _decode(raw)
    else:
        text = raw
    # 去掉可能的 BOM
    if text.startswith("﻿"):
        text = text[1:]

    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames is None:
        return ParsedCsv(errors=["CSV 为空或缺少表头行"])

    # 建立 逻辑列 -> 实际表头
    col_map: dict[str, str] = {}
    normalized = {_norm_header(h): h for h in reader.fieldnames if h is not None}
    for logical, aliases in HEADER_ALIASES.items():
        for alias in aliases:
            key = _norm_header(alias)
            if key in normalized:
                col_map[logical] = normalized[key]
                break
    if "kind" not in col_map or "code" not in col_map or "value" not in col_map:
        return ParsedCsv(
            errors=["CSV 表头无法识别：需要包含 类型(kind)、编号(code)、数值(value) 三列；"
                    "可下载页面上的 CSV 模板按格式填写"]
        )

    parsed = ParsedCsv()
    for lineno, row in enumerate(reader, start=2):  # 表头是第 1 行
        if row is None:
            continue
        kind_raw = (row.get(col_map["kind"]) or "").strip()
        code = (row.get(col_map["code"]) or "").strip()
        value_raw = row.get(col_map["value"])
        if not kind_raw and not code and (value_raw is None or not str(value_raw).strip()):
            continue  # 跳过空行
        parsed.row_count += 1
        kind_key = _norm_header(kind_raw)
        if not code:
            parsed.errors.append(f"第 {lineno} 行：编号（表号/节点）为空")
            continue
        try:
            if kind_key in METER_KINDS:
                liters = parse_int_liters(value_raw, field_name=f"表 {code} 的读数")
                if code in parsed.readings_by_meter:
                    parsed.errors.append(f"第 {lineno} 行：表号 {code} 重复出现")
                parsed.readings_by_meter[code] = liters
            elif kind_key in NODE_KINDS:
                liters = parse_int_liters(value_raw, field_name=f"节点 {code} 的净补水量",
                                          allow_negative=True)
                if code in parsed.makeup_by_node:
                    parsed.errors.append(f"第 {lineno} 行：节点 {code} 重复出现")
                parsed.makeup_by_node[code] = liters
            else:
                parsed.errors.append(
                    f"第 {lineno} 行：类型 {kind_raw!r} 无法识别，"
                    "应为 水表(meter) 或 节点(node)"
                )
        except ValueError as exc:
            parsed.errors.append(f"第 {lineno} 行：{exc}")
    if parsed.row_count == 0 and not parsed.errors:
        parsed.errors.append("CSV 中没有任何数据行")
    return parsed


def render_round_csv(segments: list, nodes: list[str],
                     readings: dict[int, int] | None = None,
                     makeup: dict[str, int] | None = None,
                     round_no: int | None = None) -> str:
    """生成轮次 CSV 文本（UTF-8 with BOM，方便 Excel 直接打开）。"""
    readings = readings or {}
    makeup = makeup or {}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(["kind", "code", "value"])
    for seg in segments:
        value = readings.get(seg.id, 0)
        writer.writerow(["meter", seg.meter_no, int(value)])
    for node in nodes:
        writer.writerow(["node", node, int(makeup.get(node, 0))])
    return "﻿" + buf.getvalue()


def csv_filename(round_no: int) -> str:
    return f"round_{round_no}.csv"
