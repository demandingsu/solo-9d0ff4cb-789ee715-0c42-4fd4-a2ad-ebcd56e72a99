"""FastAPI 应用：花砖复原录入 / 撤销 / 查询接口。"""

from __future__ import annotations

from typing import List, Union

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlite3 import Connection

from . import database as db
from . import service
from .schemas import (
    ClueBatchIn,
    FitClueIn,
    PhotoClueIn,
    RevokeIn,
    SolutionOut,
    TileRegisterIn,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="方形花砖复原接口",
    description=(
        "登记花砖编号，录入两条砖边贴合线索或旧照片定位线索，"
        "查询每块砖的原墙格位/朝向（已照片定位）或拼块内相对格位/朝向。"
        "冲突线索会被退回并返回冲突砖号，撤销线索后失去照片定位的拼块自动退回相对定位。"
    ),
    version="1.0.0",
    lifespan=lifespan,
)


def get_conn() -> Connection:
    with db.connect() as conn:
        yield conn


# ---------------------------------------------------------------- 砖号

@app.post("/api/tiles", status_code=201, summary="登记砖号（线索里出现的砖会自动登记）")
def register_tiles(payload: TileRegisterIn, conn: Connection = Depends(get_conn)):
    ids = [t.strip() for t in payload.tile_ids if t.strip()]
    if not ids:
        raise HTTPException(422, "tile_ids 不能为空")
    created = db.register_tiles(conn, ids, payload.note)
    return {
        "registered": created,
        "already_existed": sorted(set(ids) - set(created)),
        "total_tiles": len(db.all_tile_ids(conn)),
    }


@app.get("/api/tile-ids", summary="查看全部已登记砖号")
def list_tile_ids(conn: Connection = Depends(get_conn)):
    return {"tile_ids": sorted(db.all_tile_ids(conn))}


# ---------------------------------------------------------------- 线索录入

@app.post("/api/clues/fit", summary="录入一条贴合线索（两条砖边贴合）")
def add_fit(payload: FitClueIn, conn: Connection = Depends(get_conn)):
    result = service.add_fit_clue(
        conn, payload.tile_a, payload.edge_a, payload.tile_b, payload.edge_b
    )
    return result.as_dict()


@app.post("/api/clues/photo", summary="录入一条旧照片定位线索（原墙行列 + 朝上的边）")
def add_photo(payload: PhotoClueIn, conn: Connection = Depends(get_conn)):
    result = service.add_photo_clue(
        conn, payload.tile, payload.row, payload.col, payload.up_edge
    )
    return result.as_dict()


class AnyClueIn(BaseModel):
    clue: Union[FitClueIn, PhotoClueIn] = Field(description="单条 fit 或 photo 线索")


@app.post("/api/clues", summary="统一录入入口（按 clue_type 自动分派）")
def add_clue(payload: AnyClueIn, conn: Connection = Depends(get_conn)):
    result = service.add_clue(conn, payload.clue.model_dump())
    return result.as_dict()


@app.post("/api/clues/batch", summary="批量录入：各自成立却互相冲突时只收一条")
def add_batch(payload: ClueBatchIn, conn: Connection = Depends(get_conn)):
    raw_clues = [item.model_dump() for item in payload.clues]
    results = service.add_clues(conn, raw_clues)
    accepted = [r.as_dict() for r in results if r.status in ("accepted", "duplicate")]
    rejected = [r.as_dict() for r in results if r.status in ("conflict", "invalid")]
    return {
        "results": [r.as_dict() for r in results],
        "accepted_count": len(accepted),
        "rejected_count": len(rejected),
        "rejected": rejected,
    }


# ---------------------------------------------------------------- 撤销

@app.post("/api/clues/revoke", summary="撤销一条线索（按线索类型与 id）")
def revoke_clue(payload: RevokeIn, conn: Connection = Depends(get_conn)):
    result = service.revoke_clue(conn, payload.clue_type, payload.clue_id)
    if result.status == "not_found":
        raise HTTPException(404, result.reason)
    return result.as_dict()


@app.get("/api/clues", summary="查看全部已保存的线索")
def list_clues(conn: Connection = Depends(get_conn)):
    return db.list_clues(conn)


# ---------------------------------------------------------------- 查询

@app.get("/api/tiles/positions", response_model=SolutionOut, summary="查全部砖位")
def get_positions(conn: Connection = Depends(get_conn)):
    return service.current_solution(conn)


@app.get("/api/tiles/{tile_id}/position", summary="查单块砖的格位与朝向")
def get_tile_position(tile_id: str, conn: Connection = Depends(get_conn)):
    solution = service.current_solution(conn)
    for placement in solution["tiles"]:
        if placement["tile_id"] == tile_id:
            return placement
    raise HTTPException(404, f"未登记的砖号：{tile_id}")


@app.get("/", include_in_schema=False)
def root():
    return {"service": "tile-restoration", "docs": "/docs"}
