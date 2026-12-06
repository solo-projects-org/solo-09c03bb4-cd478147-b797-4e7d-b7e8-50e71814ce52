# 循环水试验 · 水表标定倍率核查台

归档前核查循环水试验中**哪些水表的标定倍率还需用标准容器复测**的 Flask + SQLite 网页应用。

- 管段（水表）台账：表号、起节点、终节点、标定倍率（**正分数**，如 `3/2`、`5/4`、`1/2`）。
- **按轮上传或更换 CSV**，也可在网页表单中填写各表读数与各节点净补水量（补水−外排），均为**整数升**。
- 每只表所有轮次共用一个倍率；`校正水量 = 读数 × 倍率`。
- 每轮每个节点满足：**校正流入 + 净补水 = 校正流出**（精确分数判定，无浮点误差）。
- 逐表标明倍率能否由各轮平衡方程**唯一确定**；对每只不能定值的表，给出一套
  **该表倍率不同于标定值、所有倍率为正、各轮仍全部配平**的替代示例（含逐轮残差复核）。
- 新报若按标定倍率无法配平 → **整份退回**：不入库、不覆盖原轮次、不改动归档结论，只记日志；原试验与结论继续沿用。
- `docker compose up` 即启动并自动载入带完整样例的操作网页。

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000
```

- 首次启动自动建库（`./data/circulating_water.db`，挂载卷持久化）并写入样例试验
  “循环水系统归档核查样例”（7 只表、5 个节点、3 轮已接受数据 + 归档结论）。
- 容器内置健康检查 `GET /healthz`。
- 停止：`docker compose down`；清空数据：删除 `./data` 后重新启动。

## 本地运行（无 Docker 时）

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m app.server            # 默认 http://127.0.0.1:8000
# 或 gunicorn -b 0.0.0.0:8000 app.server:app
```

环境变量：`DB_PATH`（SQLite 路径，默认 `data/circulating_water.db`）、
`SECRET_KEY`（Flash 会话签名）、`PORT`（仅 `python -m app.server` 使用）。

## 样例与退回演示

样例网络（箭头为管段方向）：

```
N1 ──M01──▶ N2 ──M02(3/2)──▶ N3 ──M04(1)──▶ N5
              │                              ▲
              ├──M03(1)──▶ N4 ──M05(5/4)────┤
              └──M07(1/2)▶ N4（与 M03 并联，三轮读数恒为 1:2）
N5 ──M06(1)──▶ N1
```

- 3 轮样例按标定倍率逐节点配平；15 个节点方程矩阵秩为 6、零空间维数 1。
- **M01、M02、M04、M05、M06** 倍率可唯一确定且与标定一致；
  **M03、M07** 是同路径并联且读数比例固定的一对，方程只能约束
  `k(M03) + 2·k(M07)`，故均不能唯一确定 → 页面为每只表给出独立的全正替代示例：
  - 针对 M03：`M03 1 → 3/2`、`M07 1/2 → 1/4`（三轮仍配平）；
  - 针对 M07：`M07 1/2 → 3/4`、`M03 1 → 1/2`（三轮仍配平）。
- `samples/` 附带可直接下载/上传的 CSV：
  - `round_1.csv` / `round_2.csv` / `round_3.csv`：样例三轮（与种子一致，可重复上传/更换）；
  - `round_4_good.csv`：可配平的第 4 轮新报（上传后接受，分析刷新）；
  - `round_4_bad.csv`：M04 读数故意误录（678→688）的**不平新报**，
    上传到第 4 轮可看到“已退回 + N3/N5 残差 +10/−10”，且原数据与结论不变。
  - 网页“上传 / 更换 CSV”页也提供这些文件的下载链接。

## CSV 格式

长表，每行一条表读数或一个节点净补水（UTF-8 带 BOM 或 GB18030；兼容中文表头）：

```csv
kind,code,value
meter,M01,1000
meter,M02,400
node,N1,0
node,N2,-30
```

- `kind`：`meter`/`表`/`水表`/`读数` 或 `node`/`节点`/`补水`；
- `code`：表号或节点名；`value`：整数升（表读数 ≥ 0，节点净补水可负）。
- 上传时轮次号由表单指定；轮次号已存在即**更换**该轮。
- 本试验台账要求 CSV 覆盖全部已登记表与全部拓扑节点（页面可下载预填模板）。

## 判定原理（摘要，页面 `/method` 有完整说明）

方程（残差 = 校正流出 − 校正流入 − 净补水）：

```
Σ_{起节点=n} x_rj·k_j − Σ_{终节点=n} x_rj·k_j = b_rn
```

堆叠为 `A k = b`（Fraction 精确高斯-约当消元）。某坐标在零空间所有基向量分量上
恒为 0 时其倍率唯一确定；否则以标定倍率向量（已通过配平，是严格正解）为基点，
沿零空间方向取安全小步构造 `k′ = k⁰ + λz`，保证全正、目标表改值且 `A k′ = b`。

## 测试与自检

```bash
python -m unittest discover -s tests -v     # 23 个用例：数学核心 + Web 全流程
python scripts/selfcheck.py                 # 16 项端到端关键功能自检
python scripts/make_samples.py             # 由种子权威数据重新生成 samples/*.csv
```

## 目录

```
app/
  server.py      # Flask 路由与业务闸门（上传/退回/管段与轮次管理/分析装配）
  db.py           # SQLite schema、连接、查询
  balance.py     # 分数线性代数、配平校验、唯一性、替代示例
  csvio.py        # CSV 解析（中英文表头/编码）与模板生成
  seed.py         # 样例试验种子与 python -m app.seed 入口
  templates/      # 中文页面（列表/详情/录入/上传/方法/404）
  static/style.css
samples/         # 随样例的 5 个 CSV
scripts/         # make_samples.py、selfcheck.py
tests/           # test_balance.py、test_web.py
Dockerfile、docker-compose.yml、docker-entrypoint.sh、requirements.txt
REPORT.md        # 实现内容 / 实测结果 / 未完成项
```
