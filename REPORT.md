# 交付报告：循环水试验水表标定倍率核查台

日期：2026-12-06 ｜ 技术栈：Flask 3.1 + SQLite（标准库 sqlite3）+ 原生 Jinja2/CSS + Docker Compose

## 一、实现内容（对照需求逐条）

| 需求 | 实现 | 位置 |
|---|---|---|
| Flask 网页 | Flask 应用工厂、中文页面、表单/上传/重定向/Flash 提示、404 页、`/healthz` | `app/server.py`、`app/templates/`、`app/static/style.css` |
| SQLite 保存管段的表号、起终节点、标定倍率（正分数） | `segment` 表存 `meter_no/start_node/end_node/cal_num/cal_den`，`CHECK` 分子分母为正；倍率解析接受 `3/2`、`2`、`1.25` 并拒绝 0/负数/非法值 | `app/db.py`、`app/balance.py:parse_multiplier` |
| 按轮上传或更换 CSV | 长表 CSV（`kind,code,value`，兼容中文表头 `类型,编号,数值`、UTF-8-BOM/GB18030）；表单指定轮次号，已有轮次号即整轮更换；提供模板下载、原 CSV 下载、随仓样例下载 | `app/csvio.py`、`server.py:upload_csv`、`templates/upload.html` |
| 填各表读数和各节点净补水量，整数升 | 轮次编辑页逐表整数输入、逐节点整数输入（净补水允许负）；解析器强制整数（容忍 `1200.0` 这类整数值写法） | `templates/round_edit.html`、`balance.py:parse_int_liters` |
| 每表各轮共用一个倍率，读数×倍率=校正水量 | 倍率只存于管段台账；分析时把所有轮次方程中同一列乘同一 `k_j`；轮次明细页展示 `读数×倍率=校正水量`（分数） | `app/balance.py:build_system`、详情页轮次折叠表 |
| 每轮每节点 校正流入+净补水=校正流出 | 方程 `Σ起 r·k − Σ终 r·k = b`；按 `Fraction` 精确求逐节点残差，残差全 0 才配平 | `balance.py:check_round/node_residuals` |
| 逐表标明倍率是否能唯一确定 | 堆叠 `Ak=b` 后精确高斯-约当消元求秩与零空间基；坐标在所有零空间向量分量恒 0 即唯一；详情页汇总卡 + 每表徽章（唯一确定/不能唯一确定/尚无轮次） | `balance.py:solve_system/analyze`、详情页 |
| 对每只不能定值的表给一套“该表倍率≠标定值、各倍率为正、各轮仍配平”的例子 | 对每个不可定值表取零空间方向（缩放互质整数、翻转使目标分量为正），以标定正解为基点按安全步长一半构造 `k′=k⁰+λz`；自动校验全正、目标改值、`A k′=b` 残差 0、逐轮配平；页面每表一张示例卡（全量表、Δ、z、λ、逐轮复核） | `balance.py:build_alternative`、详情页示例卡 |
| 新报按标定倍率无法配平就退回，沿用原试验和结论 | CSV 上传/更换与手工保存/修改统一走标定配平闸门：不平则不写任何数据，写 `submission_log(rejected)`，页面红字提示残差；归档结论独立保存、退回流程绝不触碰；管段倍率/端点修改、删管段同样有历史轮次配平闸门 | `server.py` 各写路由、`submission_log` 表 |
| Docker Compose 启动带样例的操作网页 | `Dockerfile`（python:3.12-slim + gunicorn + curl 健康检查）、`docker-compose.yml`（8000 端口、`./data` 卷）、`docker-entrypoint.sh`（先 `python -m app.seed` 幂等灌样例再启 gunicorn）；首次启动自动建库并写入样例试验与结论 | 根目录部署文件、`app/seed.py` |
| 带样例 | 样例试验 7 表 5 节点 3 轮（精确配平）+ 5 个 CSV（含可接受第 4 轮与必退回坏第 4 轮）；种子与 CSV 由同一权威数据生成 | `app/seed.py`、`samples/`、`scripts/make_samples.py` |

其他工程内容：

- `tests/test_balance.py`（12 个用例）、`tests/test_web.py`（11 个用例，Flask 测试客户端 + 临时 SQLite）。
- `scripts/selfcheck.py`：16 项端到端自检（临时库，不污染仓库）。
- `.gitignore`/`.dockerignore`（排除 `data/`、`__pycache__` 等）、`run.sh` 本地启动脚本、`README.md`、本报告。
- 页面为纯服务端渲染 + 少量 `confirm` 内联脚本，无外部 CDN 依赖，离线可用。

## 二、实测结果

测试环境：本机 Python 3.11.2（系统）+ 隔离 venv（Flask 3.1.3、gunicorn 23.0.0、PyYAML）；
沙箱无 Docker 守护进程（见“未完成项”）。

### 1. 自动化测试（最终一次完整运行）

```
$ python -m py_compile app/*.py scripts/*.py tests/*.py
COMPILE OK
$ python -m unittest discover -s tests
Ran 23 tests in 2.497s
OK            # 退出码 0
$ python scripts/selfcheck.py
[PASS] 健康检查 /healthz
[PASS] 首页列出样例试验
[PASS] 详情页渲染判定/示例/日志区块
[PASS] 详情页给出 M03/M07 示例新值
[PASS] 数学分析：秩6/零空间1，唯一=M01,M02,M04,M05,M06 — rank=6 amb=['M03', 'M07']
[PASS] 反例(segment 3) 全正/改值/精确配平
[PASS] 反例(segment 7) 全正/改值/精确配平
[PASS] 坏 CSV 被退回且不入库 — rounds=3 reason=…节点 N3 残差 10…节点 N5 残差 -10…
[PASS] 退回后归档结论保持不变
[PASS] 好 CSV 被接受
[PASS] 第4轮读数正确入库(M04=678) — lit=678
[PASS] 更换坏 CSV 被拒且保留原第4轮 — M04=678 action=csv_replace_rejected
[PASS] 手工合法轮次保存通过
[PASS] CSV 模板下载
[PASS] 样例文件下载
[PASS] 方法页
自检结果：16/16 项通过
```

关键数学用例还覆盖：倍率文本解析（分数/整数/小数/非法）、单表非零补水→唯一、
坏轮残差符号、零轮次边界（0 方程时全部不可定值且不构造反例）、反例构造器正性双保险。

### 2. 真实 WSGI/HTTP 冒烟（与 Docker CMD 相同的 gunicorn 入口）

以 `DB_PATH=/tmp/live-cw/cw.db gunicorn --bind 127.0.0.1:8011 app.server:app` 启动成功
（`Listening at http://127.0.0.1:8011`，`GET /healthz → {"status":"ok"}`，首页 HTTP 200），
并用 curl 走完真实 multipart 上传：

- `GET /experiments/1` → 200（39,750 字节），页面含两张“替代配平示例”卡（M03、M07）。
- 上传 `samples/round_4_bad.csv`（第 4 轮）→ 跟随重定向后页面出现：
  > 第 4 轮新报按标定倍率无法配平：节点 N3 残差 10 升…节点 N5 残差 -10 升…按规程退回该新报，原试验的各轮数据、可唯一性结论与归档结论均保持不变。
  直接查 SQLite：轮次仍只有 1/2/3；最新日志 `('csv_rejected','rejected',…)`。
- 上传 `samples/round_4_good.csv`（第 4 轮）→ “第 4 轮 CSV（round_4_good.csv）已上传并通过标定配平校验”；
  库中第 4 轮 `M04=678`。
- 再对已存在的第 4 轮上传坏 CSV 做“更换”→ 被拒（`csv_replace_rejected`），第 4 轮仍为
  `round_4_good.csv`、`M04=678`。
- 接受第 4 轮后详情页（46,308 字节）：4 个轮次块、秩仍为 6、零空间维数 1；
  两张示例卡渲染的方向/步长为
  `z=(0,0,2,0,0,0,-1), λ=1/4`（M03 卡：M03 1→3/2、M07 1/2→1/4）与
  `z=(0,0,-2,0,0,0,1), λ=1/4`（M07 卡：M03 1→1/2、M07 1/2→3/4）；
  每张卡 4 轮复核徽章全“配平通过”，`全方程最大绝对残差：0`。
- `/method`、`/experiments/1/upload`、`/experiments/1/rounds/new`、
  `/samples/round_4_good.csv`、`/experiments/1/template.csv` 均 HTTP 200；
  `/experiments/999` 返回自定义 404。
- 另用 `DB_PATH=/tmp/live-cw/flask.db python -m app.server`（即 `run.sh` 路径）启动
  Flask 开发服务器，`/healthz` 与详情页均 200，验证后已停止。

### 3. 部署与数据兼容性核对

- `python -m app.seed` 对全新库输出 `seeded=True`，再次执行 `seeded=False`（幂等）。
- `docker-compose.yml` 经 PyYAML 解析：服务 `web`、端口 `8000:8000`、卷 `./data:/app/data`。
- CSV 解析额外验证：GB18030 编码 + 中文表头 `类型,编号,数值` + `水表/节点` 类型可正确解析；
  英文表头、带引号数值、BOM 均正常；`scripts/make_samples.py` 由种子数据重新生成了
  `samples/round_1..3.csv`、`round_4_good.csv`、`round_4_bad.csv`，与种子数值一致。
- 改动核对：全部 Python 文件 `py_compile` 通过；最终测试 23/23、自检 16/16；
  工作区新增文件即上方目录树（仓库初始提交为空提交，未代为 git commit）。

## 三、样例的预期核查结论（页面实际输出）

样例共 7 表、3 轮（接受坏报演示前）/ 可追加第 4 轮好报；5 节点 × 轮方程 15 行，
系数矩阵秩 6、零空间维数 1。

- **可唯一确定且与标定一致**：M01(1)、M02(3/2)、M04(1)、M05(5/4)、M06(1)。
- **不能唯一确定，归档前须用标准容器复测**：
  - **M03**（N2→N4，标定 1）：与 M07 并联且三轮读数恒为 M07=2×M03，
    平衡只约束 `k_M03 + 2·k_M07 = 2`；示例 `k_M03=3/2, k_M07=1/4`（目标表已改值，全正，三轮配平）。
  - **M07**（N2→N4，标定 1/2）：同一关系；示例 `k_M03=1/2, k_M07=3/4`（目标表已改值，全正，三轮配平）。
- `samples/round_4_bad.csv` 按标定倍率在 N3/N5 产生 +10/−10 升残差，用于演示退回；
  `round_4_good.csv` 为第 4 轮合法数据，上传后秩与歧义结构不变。

## 四、未完成项 / 限制（如实说明）

1. **未在本机实际执行 `docker compose up --build`**：当前沙箱没有 Docker/Podman 二进制、
   没有 `/var/run/docker.sock`，当前用户非 root 且无 sudo，无法启动守护进程。
   已做的等价验证：用与 `Dockerfile` CMD 完全一致的
   `gunicorn==23.0.0 app.server:app`（Flask 3.1.3）真实启动并完成 HTTP/上传冒烟；
   验证了入口脚本调用的 `python -m app.seed` 幂等性与 Compose YAML 语法。
   在有 Docker 的环境应补跑 `docker compose up --build` 并访问 `http://localhost:8000`
   确认镜像构建、健康检查与卷持久化（构建期需能访问 PyPI 拉取 Flask/gunicorn）。
2. 未做真实浏览器截图/视觉走查；页面渲染由测试客户端断言、curl HTML 内容核对与 CSS 静态检查覆盖。
3. 定位为单机内网核查工具：**无登录/权限/多用户**；`SECRET_KEY` 内置了仅用于演示的默认值，
   正式部署请通过环境变量 `SECRET_KEY` 覆盖（Compose 可在 environment 中增补）。
4. 替代倍率示例仅作为“不可定值”的数学反例展示与下载/记录用途，**未提供一键改写标定倍率**
   （需求要求示例不同于标定值；真实倍率应以标准容器复测结果为准，避免把反例误当新标定）。
5. CSV 仅支持本应用定义的长表格式（已兼容常见中文表头/编码）；未支持 Excel `.xlsx`
   与一次上传多轮的打包文件——需求为“按轮上传”，每轮一个 CSV。
6. 未提供数据库备份/审计导出界面；SQLite 文件位于 `./data/circulating_water.db`，可直接备份。
7. 本次未创建 git commit（用户未要求）；所有交付文件位于 `/workspace` 工作区，
   `data/`、`__pycache__/` 等运行产物已被 `.gitignore` 排除。
