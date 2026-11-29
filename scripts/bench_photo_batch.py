"""纯照片批次试拼开销对照：无关拼块增多时，增量快路径 vs 旧逐条全量重拼。

用法（仓库根目录）：

    .venv/bin/python scripts/bench_photo_batch.py

对每一档无关拼块数量，搭建同样规模的墙（无关拼块均为已锚定的双砖拼块），
再用同一批纯照片线索分别走两条路径录入，比较耗时并校验结果一致。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import database as db, service  # noqa: E402

BATCH_SIZE = 64
WALL_SIZES = [0, 100, 400, 1600]  # 无关拼块数量


def build_wall(path: str, n_pieces: int) -> None:
    """n_pieces 个互不相关的双砖拼块，各自照片锚定；外加目标拼块 T0-T1。"""
    db.init_db(path)
    with db.connect(path) as conn:
        for i in range(n_pieces):
            a, b = f"W{i}A", f"W{i}B"
            assert service.add_fit_clue(conn, a, 2, b, 4).status == "accepted"
            assert service.add_photo_clue(conn, a, i, 0, 1).status == "accepted"
        assert service.add_fit_clue(conn, "T0", 2, "T1", 4).status == "accepted"


def photo_batch(n: int) -> list[dict]:
    """纯照片批次：落在目标拼块与若干新砖上，含接收与冲突。"""
    clues = [{"clue_type": "photo", "tile": "T0", "row": 50000, "col": 0, "up_edge": 1}]
    for k in range(1, n):
        if k % 4 == 0:
            # 与既有定位矛盾 → 冲突退回
            clues.append({"clue_type": "photo", "tile": "T0", "row": 60000 + k, "col": 0, "up_edge": 1})
        else:
            # 新砖照片，放到远处空格 → 接收
            clues.append({"clue_type": "photo", "tile": f"N{k}", "row": 100000 + k, "col": 0, "up_edge": 1})
    return clues


def run(path: str, runner, batch) -> tuple[float, list[dict]]:
    started = time.perf_counter()
    with db.connect(path) as conn:
        results = [r.as_dict() for r in runner(conn, batch)]
    return time.perf_counter() - started, results


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="tile-bench-")
    batch = photo_batch(BATCH_SIZE)
    print(f"批次大小: {BATCH_SIZE} 张纯照片（含冲突退回与重复场景）")
    print(f"{'无关拼块':>8} | {'旧逐条全量重拼':>14} | {'增量快路径':>10} | {'提速':>8}")
    print("-" * 52)
    for n_pieces in WALL_SIZES:
        base = os.path.join(tmp, f"base_{n_pieces}.db")
        build_wall(base, n_pieces)

        outcomes = {}
        for label, runner in (
            ("legacy", service._add_clues_one_by_one),
            ("fast", service.add_clues),
        ):
            path = os.path.join(tmp, f"{label}_{n_pieces}.db")
            shutil.copyfile(base, path)
            elapsed, results = run(path, runner, batch)
            outcomes[label] = (elapsed, results)

        (t_legacy, r_legacy), (t_fast, r_fast) = outcomes["legacy"], outcomes["fast"]
        assert r_legacy == r_fast, f"n_pieces={n_pieces}: 两条路径回执不一致"
        speedup = t_legacy / t_fast if t_fast > 0 else float("inf")
        print(f"{n_pieces:>8} | {t_legacy*1000:>12.1f}ms | {t_fast*1000:>8.1f}ms | {speedup:>7.1f}x")
    print("-" * 52)
    print("注：旧路径每张照片都重拼整墙，耗时随无关拼块线性增长；")
    print("    快路径只在批次开始通读一次整墙，逐张只重算所在拼块。")


if __name__ == "__main__":
    main()
