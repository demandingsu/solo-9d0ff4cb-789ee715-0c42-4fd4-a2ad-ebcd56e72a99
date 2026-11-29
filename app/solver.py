"""纯函数式拼砖求解器。

几何约定
--------
* 每块方形花砖有 4 条边，按砖自身正面坐标系顺时针编号：
  1 = 上，2 = 右，3 = 下，4 = 左。
* 砖只能在墙平面内旋转（正面始终朝外），用 up_edge（朝上的砖边编号）表示朝向。
* 墙面格位用 (row, col) 表示：向右 col + 1，向下 row + 1。
* 相邻两砖贴合的边在墙面上指向相反方向。

求解器不触碰数据库：输入砖号集合 + 全部贴合线索 + 全部照片线索，
输出每块砖的格位与朝向；发现矛盾时抛出 :class:`ConflictError`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


# 墙方向向量：索引 0=上, 1=右, 2=下, 3=左（即边号 - 1）
DIR_VECTORS = {
    0: (-1, 0),
    1: (0, 1),
    2: (1, 0),
    3: (0, -1),
}
OPPOSITE_DIR = {0: 2, 1: 3, 2: 0, 3: 1}
VALID_EDGES = frozenset({1, 2, 3, 4})


class ConflictError(Exception):
    """线索集合内部存在矛盾。

    conflict_tiles 为冲突涉及的砖号（至少一块，通常两块），
    reason 供前端展示中文说明。
    """

    def __init__(self, reason: str, conflict_tiles: list[str]):
        super().__init__(reason)
        self.reason = reason
        self.conflict_tiles = conflict_tiles


@dataclass(frozen=True)
class FitClue:
    """两条砖边贴合的线索。"""

    id: int
    tile_a: str
    edge_a: int
    tile_b: str
    edge_b: int


@dataclass(frozen=True)
class PhotoClue:
    """旧照片定位线索：tile 位于墙 (row, col)，朝上的边为 up_edge。"""

    id: int
    tile: str
    row: int
    col: int
    up_edge: int


@dataclass
class TilePlacement:
    tile_id: str
    piece_id: str                 # 所属拼块（连通分量）的标识
    kind: str                     # "absolute"（有照片定位）或 "relative"
    row: int
    col: int
    up_edge: int                  # 1..4


@dataclass
class Solution:
    placements: dict[str, TilePlacement] = field(default_factory=dict)
    pieces: dict[str, dict] = field(default_factory=dict)

    def as_list(self) -> list[dict]:
        return [
            {
                "tile_id": p.tile_id,
                "piece_id": p.piece_id,
                "kind": p.kind,
                "row": p.row,
                "col": p.col,
                "up_edge": p.up_edge,
            }
            for p in sorted(self.placements.values(), key=lambda p: p.tile_id)
        ]


def _rotate_cw(direction: int, times: int) -> int:
    """墙方向 direction（0..3）顺时针旋转 times 个 90°。"""
    return (direction + times) % 4


def solve(
    tile_ids: set[str],
    fit_clues: list[FitClue],
    photo_clues: list[PhotoClue],
) -> Solution:
    """根据全部线索求解。无矛盾时返回 :class:`Solution`，否则抛 :class:`ConflictError`。"""
    adj: dict[str, list[FitClue]] = {t: [] for t in tile_ids}

    # ---- 1. 建贴合关系邻接表，并检查同一条砖边被重复使用 ----------------
    edge_owner: dict[tuple[str, int], int] = {}
    for clue in fit_clues:
        for endpoint in ((clue.tile_a, clue.edge_a), (clue.tile_b, clue.edge_b)):
            if endpoint in edge_owner and edge_owner[endpoint] != clue.id:
                raise ConflictError(
                    f"砖 {endpoint[0]} 的 {endpoint[1]} 号边同时与两条不同的边贴合，物理上不可能",
                    [endpoint[0]],
                )
            edge_owner[endpoint] = clue.id
        if clue.tile_a not in adj or clue.tile_b not in adj:
            # 理论上不会发生（服务层保证砖已登记），双保险
            raise ConflictError(
                "贴合线索引用了未登记的砖",
                [clue.tile_a, clue.tile_b],
            )
        adj[clue.tile_a].append(clue)
        adj[clue.tile_b].append(clue)

    # ---- 2. 每个连通分量做 BFS，求相对位姿 --------------------------------
    # pose[tile] = (rot, r, c)：rot 为相对分量根砖的顺时针旋转次数（0..3），
    # 根砖固定 rot=0、(r,c)=(0,0)。
    pose: dict[str, tuple[int, int, int]] = {}
    components: list[list[str]] = []

    for root in sorted(tile_ids):
        if root in pose:
            continue
        pose[root] = (0, 0, 0)
        members: list[str] = []
        queue = [root]
        while queue:
            current = queue.pop(0)
            members.append(current)
            rot_a, r_a, c_a = pose[current]
            for clue in adj[current]:
                if current == clue.tile_a:
                    other = clue.tile_b
                    edge_cur, edge_other = clue.edge_a, clue.edge_b
                else:
                    other = clue.tile_a
                    edge_cur, edge_other = clue.edge_b, clue.edge_a
                # 当前砖的 edge_cur 在墙面上指向的方向
                dir_cur = _rotate_cw(edge_cur - 1, rot_a)
                dr, dc = DIR_VECTORS[dir_cur]
                # 另一砖贴合边指向相反方向，其旋转量必须满足：
                # (edge_other - 1 + rot_b) % 4 == 对面方向
                rot_b = (OPPOSITE_DIR[dir_cur] - (edge_other - 1)) % 4
                r_b, c_b = r_a + dr, c_a + dc
                candidate = (rot_b, r_b, c_b)
                if other in pose:
                    if pose[other] != candidate:
                        raise ConflictError(
                            f"贴合线索对砖 {other} 推出了不同的格位或朝向",
                            sorted({current, other}),
                        )
                else:
                    pose[other] = candidate
                    queue.append(other)
        components.append(members)

    # 分量内格位唯一性
    for members in components:
        seen_cells: dict[tuple[int, int], str] = {}
        for tile in members:
            _, r, c = pose[tile]
            if (r, c) in seen_cells:
                raise ConflictError(
                    f"砖 {seen_cells[(r, c)]} 与砖 {tile} 被推到同一格位",
                    sorted({seen_cells[(r, c)], tile}),
                )
            seen_cells[(r, c)] = tile

    # ---- 3. 照片线索：锚定分量，并互相校验 --------------------------------
    # tile -> photo 列表（同一砖可能登记多张照片，互相也必须一致）
    photos_by_tile: dict[str, list[PhotoClue]] = {}
    for photo in photo_clues:
        photos_by_tile.setdefault(photo.tile, []).append(photo)

    # 找每个分量的成员集合
    comp_of_tile: dict[str, list[str]] = {}
    for members in components:
        for tile in members:
            comp_of_tile[tile] = members

    anchored: dict[str, tuple[int, int, int]] = {}
    # 分量 id（用最小砖号）-> 锚点信息 (anchor_tile, abs_row, abs_col, abs_up_edge)
    anchor_info: dict[str, tuple[str, int, int, int]] = {}

    # 3.1 每个含照片的分量取第一张照片作为锚点
    for members in components:
        piece_id = min(members)
        for tile in members:
            photos = photos_by_tile.get(tile)
            if photos:
                photo = photos[0]
                anchor_info[piece_id] = (tile, photo.row, photo.col, photo.up_edge)
                break

    # 3.2 计算已锚定分量的原墙绝对格位，全局检查原墙同格冲突（含跨拼块）
    abs_cells: dict[tuple[int, int], str] = {}
    for piece_id, (anchor_tile, ar, ac, aup) in anchor_info.items():
        members = comp_of_tile[anchor_tile]
        rot_anchor, pr_anchor, pc_anchor = pose[anchor_tile]
        for tile in members:
            rot, pr, pc = pose[tile]
            row = ar + pr - pr_anchor
            col = ac + pc - pc_anchor
            key = (row, col)
            if key in abs_cells:
                raise ConflictError(
                    f"砖 {abs_cells[key]} 与砖 {tile} 在原墙上被定到同一格位 {key}",
                    sorted({abs_cells[key], tile}),
                )
            abs_cells[key] = tile
            up_edge = ((aup - 1 + rot - rot_anchor) % 4) + 1
            anchored[tile] = (up_edge, row, col)

    # 3.3 校验同一拼块内其余照片是否与锚点推出的格位/朝向一致
    for piece_id, (anchor_tile, ar, ac, aup) in anchor_info.items():
        members = comp_of_tile[anchor_tile]
        for tile in members:
            for photo in photos_by_tile.get(tile, []):
                up_edge, row, col = anchored[tile]
                if (photo.row, photo.col, photo.up_edge) != (row, col, up_edge):
                    raise ConflictError(
                        f"照片线索对砖 {tile} 推出的原墙格位或朝向与砖 {anchor_tile} 的照片定位矛盾",
                        sorted({tile, anchor_tile}),
                    )

    # ---- 4. 组装输出 ------------------------------------------------------
    solution = Solution()
    for members in components:
        piece_id = min(members)
        if piece_id in anchor_info:
            kind = "absolute"
            for tile in members:
                up_edge, row, col = anchored[tile]
                solution.placements[tile] = TilePlacement(
                    tile, piece_id, kind, row, col, up_edge
                )
            solution.pieces[piece_id] = {
                "piece_id": piece_id,
                "kind": "absolute",
                "tile_count": len(members),
            }
        else:
            kind = "relative"
            min_r = min(pose[t][1] for t in members)
            min_c = min(pose[t][2] for t in members)
            for tile in members:
                rot, r, c = pose[tile]
                solution.placements[tile] = TilePlacement(
                    tile,
                    piece_id,
                    kind,
                    r - min_r,
                    c - min_c,
                    rot + 1,  # 根砖朝向固定为 1 号边朝上
                )
            solution.pieces[piece_id] = {
                "piece_id": piece_id,
                "kind": "relative",
                "tile_count": len(members),
            }

    return solution


def fit_endpoint_key(tile_a: str, edge_a: int, tile_b: str, edge_b: int) -> tuple:
    """贴合线索的规范化端点对，用于查重（无向）。"""
    left = (tile_a, edge_a)
    right = (tile_b, edge_b)
    return tuple(sorted((left, right)))
