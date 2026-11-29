"""纯照片批次增量试拼的端到端测试与新旧路径对照。

- 同批占格冲突：本批刚接收照片推出的砖位也参与占格；
- 照片退回后不占格，自动登记的砖号照旧保留；
- 混合批次照常受理；
- 随机墙 + 随机纯照片批次：增量快路径与旧逐条全量重拼的回执、
  落库数据、最终砖位逐一相同。
"""

from __future__ import annotations

import random
import shutil
import sys

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("TILE_DB_PATH", str(tmp_path / "test.db"))
    # 清除可能已导入的 app 模块，使其用新的环境变量重新初始化
    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    from app import database, main

    database.init_db()
    with TestClient(main.app) as c:
        yield c


def _fit(tile_a, edge_a, tile_b, edge_b):
    return {
        "clue_type": "fit",
        "tile_a": tile_a,
        "edge_a": edge_a,
        "tile_b": tile_b,
        "edge_b": edge_b,
    }


def _photo(tile, row, col, up_edge):
    return {
        "clue_type": "photo",
        "tile": tile,
        "row": row,
        "col": col,
        "up_edge": up_edge,
    }


def _batch(client, clues):
    r = client.post("/api/clues/batch", json={"clues": clues})
    assert r.status_code == 200
    return r.json()


def _pos(client, tile):
    r = client.get(f"/api/tiles/{tile}/position")
    assert r.status_code == 200
    return r.json()


# ---------------------------------------------------------------- 同批占格冲突

def test_same_batch_occupancy_conflict_reports_tiles(client):
    # 两条独立拼块，同批两张照片把它们锚到原墙同一格
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/fit", json=_fit("X", 2, "Y", 4))
    body = _batch(client, [_photo("A", 1, 1, 1), _photo("X", 1, 1, 1)])

    assert [r["status"] for r in body["results"]] == ["accepted", "conflict"]
    conflict = body["results"][1]
    assert conflict["clue_type"] == "photo"
    assert set(conflict["conflict_tiles"]) == {"A", "X"}
    assert "同一格位" in conflict["reason"]
    assert body["accepted_count"] == 1 and body["rejected_count"] == 1
    # 只有先成立的一张入库；X/Y 拼块保持相对定位
    saved = client.get("/api/clues").json()
    assert len(saved["photo_clues"]) == 1
    assert _pos(client, "X")["kind"] == "relative"


def test_same_batch_inferred_cells_also_block(client):
    # C-D 拼块被本批照片锚定后，D 被推到的格位同样参与占格
    client.post("/api/clues/fit", json=_fit("C", 2, "D", 4))  # D 在 C 右边一格
    body = _batch(client, [_photo("C", 0, 0, 1), _photo("Z", 0, 1, 1)])

    assert [r["status"] for r in body["results"]] == ["accepted", "conflict"]
    # Z 想占的 (0,1) 是 D 被推到的格子，报 D 与 Z
    assert set(body["results"][1]["conflict_tiles"]) == {"D", "Z"}
    assert _pos(client, "D")["kind"] == "absolute"
    assert (_pos(client, "D")["row"], _pos(client, "D")["col"]) == (0, 1)


def test_rejected_photo_leaves_no_occupancy_and_tile_stays(client):
    client.post("/api/clues/photo", json=_photo("A", 0, 0, 1))  # 既有锚点
    body = _batch(
        client,
        [
            _photo("X", 0, 0, 1),   # 与 A 同格 → 退回
            _photo("Y", 0, 0, 1),   # X 已退回不占格，仍只与 A 冲突
            _photo("Z", 5, 5, 1),   # 空位 → 接收
            _photo("W", 5, 5, 1),   # 与本批刚接收的 Z 同格 → 退回
        ],
    )

    statuses = [r["status"] for r in body["results"]]
    assert statuses == ["conflict", "conflict", "accepted", "conflict"]
    # 退回的 X 不占格：Y 的冲突砖号是 A 而不是 X
    assert set(body["results"][0]["conflict_tiles"]) == {"A", "X"}
    assert set(body["results"][1]["conflict_tiles"]) == {"A", "Y"}
    # 本批接收的 Z 参与占格
    assert set(body["results"][3]["conflict_tiles"]) == {"W", "Z"}

    saved = client.get("/api/clues").json()
    assert [(p["tile"], p["row"], p["col"]) for p in saved["photo_clues"]] == [
        ("A", 0, 0),
        ("Z", 5, 5),
    ]
    # 被退回照片的砖号照旧自动登记并保留，成为独立的 relative 拼块
    tile_ids = set(client.get("/api/tile-ids").json()["tile_ids"])
    assert {"X", "Y", "W"} <= tile_ids
    for t in ("X", "Y", "W"):
        pos = _pos(client, t)
        assert pos["kind"] == "relative" and pos["piece_id"] == t


def test_batch_photo_idempotent_duplicate_in_same_batch(client):
    body = _batch(client, [_photo("A", 2, 2, 1), _photo("A", 2, 2, 1)])
    assert [r["status"] for r in body["results"]] == ["accepted", "duplicate"]
    assert body["results"][1]["clue_id"] == body["results"][0]["clue_id"]
    assert len(client.get("/api/clues").json()["photo_clues"]) == 1


def test_pure_photo_batch_positions_match_single_entry(client):
    # 纯照片批次的最终砖位与逐条录入一致
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/fit", json=_fit("C", 3, "D", 1))
    _batch(client, [_photo("A", 4, 4, 1), _photo("B", 4, 5, 1), _photo("D", 8, 2, 3)])

    a, b, c, d = (_pos(client, t) for t in "ABCD")
    assert (a["kind"], a["row"], a["col"], a["up_edge"]) == ("absolute", 4, 4, 1)
    assert (b["kind"], b["row"], b["col"], b["up_edge"]) == ("absolute", 4, 5, 1)
    assert (d["kind"], d["row"], d["col"], d["up_edge"]) == ("absolute", 8, 2, 3)
    assert (c["kind"], c["row"], c["col"]) == ("absolute", 7, 2)


# ---------------------------------------------------------------- 混合批次

def test_mixed_batch_still_accepted_as_before(client):
    body = _batch(
        client,
        [
            _fit("A", 2, "B", 4),
            _photo("A", 3, 3, 1),
            _photo("B", 3, 4, 1),   # 与拼块定位一致 → 接收
            _photo("C", 3, 4, 1),   # 与 B 同格 → 退回
            _fit("A", 2, "C", 4),   # A 的 2 号边已贴 B → 退回
        ],
    )
    assert [r["status"] for r in body["results"]] == [
        "accepted",
        "accepted",
        "accepted",
        "conflict",
        "conflict",
    ]
    assert set(body["results"][3]["conflict_tiles"]) == {"B", "C"}
    assert body["results"][4]["conflict_tiles"] == ["A"]
    b = _pos(client, "B")
    assert (b["kind"], b["row"], b["col"]) == ("absolute", 3, 4)


# ---------------------------------------------------------------- 新旧路径对照

def _build_wall(conn, service, rng, n_pieces):
    """随机建墙：链式拼块，部分用照片锚定到稀疏格位（建墙本身不冲突）。"""
    anchored = {}
    for i in range(n_pieces):
        size = rng.randint(1, 4)
        tiles = [f"P{i}T{j}" for j in range(size)]
        for j in range(size - 1):
            res = service.add_fit_clue(conn, tiles[j], 2, tiles[j + 1], 4)
            assert res.status == "accepted"
        if rng.random() < 0.5:
            res = service.add_photo_clue(conn, tiles[0], i * 10, 0, rng.randint(1, 4))
            assert res.status == "accepted"
    return anchored


def _random_photo_batch(rng, tiles, abs_positions):
    batch = []
    for _ in range(rng.randint(1, 15)):
        roll = rng.random()
        if abs_positions and roll < 0.15:
            # 已锚定砖的一致照片（可能被判 duplicate）
            tile = rng.choice(list(abs_positions))
            row, col, up = abs_positions[tile]
        elif abs_positions and roll < 0.25:
            # 同砖同格但朝向矛盾
            tile = rng.choice(list(abs_positions))
            row, col, up = abs_positions[tile]
            up = up % 4 + 1
        else:
            tile = rng.choice(tiles) if tiles and rng.random() < 0.7 else f"NEW{rng.randint(0, 5)}"
            # 小范围格位，刻意制造同批/跨拼块同格冲突
            row, col, up = rng.randint(0, 12), rng.randint(0, 12), rng.randint(1, 4)
        photo = {"clue_type": "photo", "tile": tile, "row": row, "col": col, "up_edge": up}
        batch.append(photo)
        if rng.random() < 0.15:
            batch.append(dict(photo))  # 批内重复
    return batch


def test_fast_path_matches_legacy_on_random_batches(tmp_path):
    from app import database as db, service

    rng = random.Random(20261129)
    for scenario in range(150):
        base = tmp_path / f"base_{scenario}.db"
        db.init_db(str(base))
        with db.connect(str(base)) as conn:
            _build_wall(conn, service, rng, rng.randint(0, 6))
            tiles = sorted(db.all_tile_ids(conn))
            solution = service.current_solution(conn)
            abs_positions = {
                t["tile_id"]: (t["row"], t["col"], t["up_edge"])
                for t in solution["tiles"]
                if t["kind"] == "absolute"
            }
        batch = _random_photo_batch(rng, tiles, abs_positions)

        outcomes = {}
        for label, runner in (
            ("fast", service.add_clues),                 # 纯照片批次 → 增量快路径
            ("legacy", service._add_clues_one_by_one),   # 旧逐条全量重拼
        ):
            path = tmp_path / f"{label}_{scenario}.db"
            shutil.copyfile(base, path)
            with db.connect(str(path)) as conn:
                results = [r.as_dict() for r in runner(conn, batch)]
                clues = db.list_clues(conn)
                for rows in clues.values():  # created_at 由数据库生成，两次运行可能跨秒
                    for row in rows:
                        row.pop("created_at", None)
                outcomes[label] = (
                    results,
                    clues,
                    db.all_tile_ids(conn),
                    service.current_solution(conn),
                )
        assert outcomes["fast"] == outcomes["legacy"], f"scenario {scenario}: {batch}"
