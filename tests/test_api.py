"""端到端测试：用 TestClient 覆盖题目要求的关键操作。

通过在导入 app 之前设置 TILE_DB_PATH 环境变量，让每个测试使用独立临时库。
"""

from __future__ import annotations

import importlib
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


def _pos(client, tile):
    r = client.get(f"/api/tiles/{tile}/position")
    assert r.status_code == 200
    return r.json()


# ---------------------------------------------------------------- 基础拼块

def test_fit_clue_builds_relative_piece(client):
    r = client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    assert r.status_code == 200 and r.json()["status"] == "accepted"

    a = _pos(client, "A")
    b = _pos(client, "B")
    # 相对定位：拼块左上角归零，根砖 A 在 (0,0)，B 在 A 右边
    assert a["kind"] == "relative" and a["row"] == 0 and a["col"] == 0 and a["up_edge"] == 1
    assert b["kind"] == "relative" and b["row"] == 0 and b["col"] == 1 and b["up_edge"] == 1
    assert a["piece_id"] == b["piece_id"] == "A"


def test_rotation_orientation_is_derived(client):
    # A 的右边(2) 贴 B 的上边(1)：B 的 1 号边必须指向左，即 1 号边转到下方，
    # 因此 B 顺时针转 270°，4 号边朝上
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 1))
    b = _pos(client, "B")
    assert b["up_edge"] == 4
    assert (b["row"], b["col"]) == (0, 1)

    # 再验一个：A 下边(3) 贴 C 上边(1)，C 的 1 号边指向上 -> 朝向不变
    client.post("/api/clues/fit", json=_fit("A", 3, "C", 1))
    c = _pos(client, "C")
    assert c["up_edge"] == 1
    assert (c["row"], c["col"]) == (1, 0)


def test_photo_anchors_whole_piece_absolute(client):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    r = client.post("/api/clues/photo", json=_photo("A", 5, 7, 1))
    assert r.json()["status"] == "accepted"

    a, b = _pos(client, "A"), _pos(client, "B")
    assert a["kind"] == "absolute" and (a["row"], a["col"]) == (5, 7)
    assert b["kind"] == "absolute" and (b["row"], b["col"]) == (5, 8)


# ---------------------------------------------------------------- 冲突

def test_conflicting_fit_clue_is_rejected_and_original_kept(client):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))   # B 在 A 右
    r = client.post("/api/clues/fit", json=_fit("A", 2, "C", 4))  # 同一条边再贴 C
    body = r.json()
    assert body["status"] == "conflict"
    assert body["conflict_tiles"] == ["A"]
    # C 已登记但没有格位矛盾，且 B 的原试拼保留
    assert _pos(client, "B")["col"] == 1
    c = _pos(client, "C")
    assert c["kind"] == "relative"  # 孤立砖，独立拼块


def test_same_cell_conflict_reports_both_tiles(client):
    # 两条独立拼块分别被照片锚到同一格
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/fit", json=_fit("X", 2, "Y", 4))
    client.post("/api/clues/photo", json=_photo("A", 1, 1, 1))
    r = client.post("/api/clues/photo", json=_photo("X", 1, 1, 1))
    body = r.json()
    assert body["status"] == "conflict"
    assert set(body["conflict_tiles"]) == {"A", "X"}
    # 被拒的照片线索没有保存
    saved = client.get("/api/clues").json()
    assert len(saved["photo_clues"]) == 1
    # X/Y 拼块仍为相对定位
    assert _pos(client, "X")["kind"] == "relative"


def test_contradictory_photos_on_same_piece(client):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 1, 1, 1))
    # B 实际在 (1,2) 且 1 号边朝上，登记成别的位置必须被拒
    r = client.post("/api/clues/photo", json=_photo("B", 3, 3, 1))
    assert r.json()["status"] == "conflict"
    assert set(r.json()["conflict_tiles"]) == {"A", "B"}


def test_two_individually_valid_but_mutually_conflicting_clues_in_one_batch(client):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/fit", json=_fit("X", 2, "Y", 4))
    r = client.post(
        "/api/clues/batch",
        json={
            "clues": [
                _photo("A", 2, 2, 1),
                _photo("X", 2, 2, 1),  # 与上一条同格，各自单独都成立
            ]
        },
    )
    body = r.json()
    assert body["accepted_count"] == 1
    assert body["rejected_count"] == 1
    statuses = [item["status"] for item in body["results"]]
    assert statuses == ["accepted", "conflict"]
    saved = client.get("/api/clues").json()
    assert len(saved["photo_clues"]) == 1


# ---------------------------------------------------------------- 幂等与校验

def test_duplicate_clue_is_idempotent(client):
    first = client.post("/api/clues/fit", json=_fit("A", 2, "B", 4)).json()
    second = client.post("/api/clues/fit", json=_fit("B", 4, "A", 2)).json()
    assert first["status"] == "accepted"
    assert second["status"] == "duplicate"
    assert second["clue_id"] == first["clue_id"]
    saved = client.get("/api/clues").json()
    assert len(saved["fit_clues"]) == 1


def test_self_fit_rejected(client):
    r = client.post("/api/clues/fit", json=_fit("A", 2, "A", 4))
    assert r.json()["status"] == "invalid"


def test_edge_range_validation(client):
    r = client.post("/api/clues/fit", json=_fit("A", 5, "B", 4))
    assert r.status_code == 422


# ---------------------------------------------------------------- 撤销

def test_revoke_photo_returns_piece_to_relative(client):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    photo = client.post("/api/clues/photo", json=_photo("A", 5, 7, 1)).json()
    assert _pos(client, "A")["kind"] == "absolute"

    r = client.post("/api/clues/revoke", json={"clue_type": "photo", "clue_id": photo["clue_id"]})
    assert r.json()["status"] == "revoked"
    a, b = _pos(client, "A"), _pos(client, "B")
    assert a["kind"] == "relative" and (a["row"], a["col"]) == (0, 0)
    assert b["kind"] == "relative" and (b["row"], b["col"]) == (0, 1)


def test_revoke_fit_clue_splits_piece(client):
    fit = client.post("/api/clues/fit", json=_fit("A", 2, "B", 4)).json()
    assert _pos(client, "A")["piece_id"] == _pos(client, "B")["piece_id"]
    client.post("/api/clues/revoke", json={"clue_type": "fit", "clue_id": fit["clue_id"]})
    assert _pos(client, "A")["piece_id"] != _pos(client, "B")["piece_id"]


def test_revoke_unknown_clue_404(client):
    r = client.post("/api/clues/revoke", json={"clue_type": "fit", "clue_id": 999})
    assert r.status_code == 404


# ---------------------------------------------------------------- 持久化

def test_data_survives_app_reload(client, tmp_path, monkeypatch):
    client.post("/api/clues/fit", json=_fit("A", 2, "B", 4))
    client.post("/api/clues/photo", json=_photo("A", 9, 9, 3))

    for name in list(sys.modules):
        if name == "app" or name.startswith("app."):
            del sys.modules[name]
    from app import database, main

    database.init_db()
    with TestClient(main.app) as client2:
        a = client2.get("/api/tiles/A/position").json()
        assert a["kind"] == "absolute" and (a["row"], a["col"]) == (9, 9)
        assert a["up_edge"] == 3
