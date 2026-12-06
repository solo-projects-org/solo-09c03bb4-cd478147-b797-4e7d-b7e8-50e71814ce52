"""从 app.seed 的权威样例数据生成 samples/ 下的 CSV 文件。

用法（在仓库根目录）：
    python scripts/make_samples.py
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.csvio import render_round_csv  # noqa: E402
from app.seed import (SAMPLE_ROUND_4_BAD, SAMPLE_ROUND_4_GOOD,  # noqa: E402
                      SAMPLE_ROUNDS, SAMPLE_SEGMENTS)

SAMPLES_DIR = ROOT / "samples"


def build() -> None:
    SAMPLES_DIR.mkdir(exist_ok=True)
    seg_objs = [SimpleNamespace(id=i + 1, meter_no=m)
                for i, (m, _s, _e, _n, _d, _o) in enumerate(SAMPLE_SEGMENTS)]
    nodes: list[str] = []
    for _m, s, e, *_ in SAMPLE_SEGMENTS:
        for n in (s, e):
            if n not in nodes:
                nodes.append(n)

    def write(rdef: dict) -> Path:
        readings = {seg_objs[i].id: rdef["readings"][SAMPLE_SEGMENTS[i][0]]
                    for i in range(len(SAMPLE_SEGMENTS))}
        text = render_round_csv(seg_objs, nodes, readings=readings,
                                 makeup=rdef["makeup"], round_no=rdef["round_no"])
        path = SAMPLES_DIR / rdef["filename"]
        path.write_text(text, encoding="utf-8")
        print("wrote", path.relative_to(ROOT), f"({len(text)} chars)")
        return path

    for rdef in SAMPLE_ROUNDS:
        write(rdef)
    write(SAMPLE_ROUND_4_GOOD)
    write(SAMPLE_ROUND_4_BAD)


if __name__ == "__main__":
    build()
