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

增量试拼
--------
:class:`PhotoBatchSession` 面向纯照片批量录入：批次开始时一次性读入整墙并
求解，之后每张照片只重算其所在拼块的绝对定位，再对照全局占格表（含本批
刚接收照片推出的砖位）检查原墙同格冲突，不再遍历其余拼块。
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


@dataclass
class PieceLayout:
    """一个拼块（连通分量）的相对位姿布局。

    members 为 BFS 顺序（根砖即最小砖号在前）；pose[tile] = (rot, r, c)，
    rot 为相对根砖的顺时针旋转次数（0..3），根砖固定 (0, 0, 0)。
    """

    piece_id: str                          # 成员中的最小砖号
    members: list[str]
    pose: dict[str, tuple[int, int, int]]


def _rotate_cw(direction: int, times: int) -> int:
    """墙方向 direction（0..3）顺时针旋转 times 个 90°。"""
    return (direction + times) % 4


def compute_pieces(tile_ids: set[str], fit_clues: list[FitClue]) -> list[PieceLayout]:
    """由贴合线索求各拼块的相对位姿布局（按 piece_id 升序，与求解顺序一致）。

    检查同一条砖边被重复使用、以及同一拼块内两砖被推到同一格位；
    照片线索不影响连通性与相对位姿，因此纯照片批次内布局保持不变。
    """
    adj: dict[str, list[FitClue]] = {t: [] for t in tile_ids}

    # ---- 建贴合关系邻接表，并检查同一条砖边被重复使用 --------------------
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

    # ---- 每个连通分量做 BFS，求相对位姿 ----------------------------------
    # pose[tile] = (rot, r, c)：rot 为相对分量根砖的顺时针旋转次数（0..3），
    # 根砖固定 rot=0、(r,c)=(0,0)。
    pose: dict[str, tuple[int, int, int]] = {}
    pieces: list[PieceLayout] = []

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
        pieces.append(
            PieceLayout(
                piece_id=min(members),
                members=members,
                pose={t: pose[t] for t in members},
            )
        )

    # 分量内格位唯一性
    for piece in pieces:
        seen_cells: dict[tuple[int, int], str] = {}
        for tile in piece.members:
            _, r, c = piece.pose[tile]
            if (r, c) in seen_cells:
                raise ConflictError(
                    f"砖 {seen_cells[(r, c)]} 与砖 {tile} 被推到同一格位",
                    sorted({seen_cells[(r, c)], tile}),
                )
            seen_cells[(r, c)] = tile

    return pieces


def _select_anchor(
    piece: PieceLayout, photos_by_tile: dict[str, list[PhotoClue]]
) -> Optional[tuple[str, "PhotoClue"]]:
    """拼块的锚点：BFS 顺序首块有照片的砖，取它最早登记的一张照片。"""
    for tile in piece.members:
        photos = photos_by_tile.get(tile)
        if photos:
            return tile, photos[0]
    return None


def _absolute_placement(
    piece: PieceLayout, anchor_tile: str, anchor_photo: PhotoClue
) -> dict[str, tuple[int, int, int]]:
    """由锚点照片推出全拼块的原墙绝对位姿：tile -> (up_edge, row, col)。"""
    rot_anchor, pr_anchor, pc_anchor = piece.pose[anchor_tile]
    placement: dict[str, tuple[int, int, int]] = {}
    for tile in piece.members:
        rot, pr, pc = piece.pose[tile]
        row = anchor_photo.row + pr - pr_anchor
        col = anchor_photo.col + pc - pc_anchor
        up_edge = ((anchor_photo.up_edge - 1 + rot - rot_anchor) % 4) + 1
        placement[tile] = (up_edge, row, col)
    return placement


def _check_piece_photos(
    piece: PieceLayout,
    anchor_tile: str,
    placement: dict[str, tuple[int, int, int]],
    photos_by_tile: dict[str, list[PhotoClue]],
) -> None:
    """校验同一拼块内全部照片是否与锚点推出的格位/朝向一致。"""
    for tile in piece.members:
        up_edge, row, col = placement[tile]
        for photo in photos_by_tile.get(tile, []):
            if (photo.row, photo.col, photo.up_edge) != (row, col, up_edge):
                raise ConflictError(
                    f"照片线索对砖 {tile} 推出的原墙格位或朝向与砖 {anchor_tile} 的照片定位矛盾",
                    sorted({tile, anchor_tile}),
                )


def solve(
    tile_ids: set[str],
    fit_clues: list[FitClue],
    photo_clues: list[PhotoClue],
) -> Solution:
    """根据全部线索求解。无矛盾时返回 :class:`Solution`，否则抛 :class:`ConflictError`。"""
    pieces = compute_pieces(tile_ids, fit_clues)

    # ---- 照片线索：锚定分量，并互相校验 ----------------------------------
    # tile -> photo 列表（同一砖可能登记多张照片，互相也必须一致）
    photos_by_tile: dict[str, list[PhotoClue]] = {}
    for photo in photo_clues:
        photos_by_tile.setdefault(photo.tile, []).append(photo)

    # 每个含照片的拼块取 BFS 首块有照片的砖的最早一张照片作为锚点
    anchor_of: dict[str, tuple[str, PhotoClue]] = {}
    for piece in pieces:
        selected = _select_anchor(piece, photos_by_tile)
        if selected is not None:
            anchor_of[piece.piece_id] = selected

    # 计算已锚定拼块的原墙绝对格位，全局检查原墙同格冲突（含跨拼块）
    anchored: dict[str, tuple[int, int, int]] = {}
    placement_of: dict[str, dict[str, tuple[int, int, int]]] = {}
    abs_cells: dict[tuple[int, int], str] = {}
    for piece in pieces:
        selected = anchor_of.get(piece.piece_id)
        if selected is None:
            continue
        anchor_tile, anchor_photo = selected
        placement = _absolute_placement(piece, anchor_tile, anchor_photo)
        placement_of[piece.piece_id] = placement
        for tile in piece.members:
            up_edge, row, col = placement[tile]
            key = (row, col)
            if key in abs_cells:
                raise ConflictError(
                    f"砖 {abs_cells[key]} 与砖 {tile} 在原墙上被定到同一格位 {key}",
                    sorted({abs_cells[key], tile}),
                )
            abs_cells[key] = tile
            anchored[tile] = (up_edge, row, col)

    # 校验同一拼块内其余照片是否与锚点推出的格位/朝向一致
    for piece in pieces:
        selected = anchor_of.get(piece.piece_id)
        if selected is None:
            continue
        _check_piece_photos(piece, selected[0], placement_of[piece.piece_id], photos_by_tile)

    # ---- 组装输出 ---------------------------------------------------------
    solution = Solution()
    for piece in pieces:
        if piece.piece_id in anchor_of:
            kind = "absolute"
            for tile in piece.members:
                up_edge, row, col = anchored[tile]
                solution.placements[tile] = TilePlacement(
                    tile, piece.piece_id, kind, row, col, up_edge
                )
            solution.pieces[piece.piece_id] = {
                "piece_id": piece.piece_id,
                "kind": "absolute",
                "tile_count": len(piece.members),
            }
        else:
            kind = "relative"
            min_r = min(piece.pose[t][1] for t in piece.members)
            min_c = min(piece.pose[t][2] for t in piece.members)
            for tile in piece.members:
                rot, r, c = piece.pose[tile]
                solution.placements[tile] = TilePlacement(
                    tile,
                    piece.piece_id,
                    kind,
                    r - min_r,
                    c - min_c,
                    rot + 1,  # 根砖朝向固定为 1 号边朝上
                )
            solution.pieces[piece.piece_id] = {
                "piece_id": piece.piece_id,
                "kind": "relative",
                "tile_count": len(piece.members),
            }

    return solution


class PhotoBatchSession:
    """纯照片批次的增量试拼会话。

    构造时一次性读入整墙（砖号 + 全部贴合/照片线索）并完成整墙求解；
    之后每张照片只重算其所在拼块的绝对定位，对照全局占格表检查原墙
    同格冲突（含本批刚接收照片推出的砖位），不再遍历其余拼块。

    试拼冲突时抛 :class:`ConflictError`，会话状态保持不变——被退回的
    照片不占格，后续试拼仍按退回前的占格计算；新砖登记成的孤立拼块
    （relative）则照旧保留。
    """

    def __init__(
        self,
        tile_ids: set[str],
        fit_clues: list[FitClue],
        photo_clues: list[PhotoClue],
    ):
        # 批次开始的整墙通读：布局、锚定、占格一次成型（与 solve 完全同序）
        self._pieces: list[PieceLayout] = compute_pieces(tile_ids, fit_clues)
        self._piece_of_tile: dict[str, PieceLayout] = {}
        for piece in self._pieces:
            for tile in piece.members:
                self._piece_of_tile[tile] = piece

        self._photos_by_tile: dict[str, list[PhotoClue]] = {}
        for photo in photo_clues:
            self._photos_by_tile.setdefault(photo.tile, []).append(photo)

        # 已锚定拼块：piece_id -> (锚砖, 锚照片) 与 tile -> (up_edge, row, col)
        self._anchor_of: dict[str, tuple[str, PhotoClue]] = {}
        self._placement_of: dict[str, dict[str, tuple[int, int, int]]] = {}
        # 全局占格表：cell -> (砖号, piece_id, 砖在拼块内的 BFS 序号)
        self._abs_cells: dict[tuple[int, int], tuple[str, str, int]] = {}
        for piece in self._pieces:
            selected = _select_anchor(piece, self._photos_by_tile)
            if selected is None:
                continue
            anchor_tile, anchor_photo = selected
            placement = _absolute_placement(piece, anchor_tile, anchor_photo)
            self._anchor_of[piece.piece_id] = selected
            self._placement_of[piece.piece_id] = placement
            for index, tile in enumerate(piece.members):
                _, row, col = placement[tile]
                key = (row, col)
                if key in self._abs_cells:
                    # 库内线索恒自洽，此处仅是防御
                    raise ConflictError(
                        f"砖 {self._abs_cells[key][0]} 与砖 {tile} 在原墙上被定到同一格位 {key}",
                        sorted({self._abs_cells[key][0], tile}),
                    )
                self._abs_cells[key] = (tile, piece.piece_id, index)
        for piece in self._pieces:
            selected = self._anchor_of.get(piece.piece_id)
            if selected is None:
                continue
            _check_piece_photos(
                piece, selected[0], self._placement_of[piece.piece_id], self._photos_by_tile
            )

    def __contains__(self, tile: str) -> bool:
        """砖号是否已在墙上（已登记）；用于跳过重复的落库登记。"""
        return tile in self._piece_of_tile

    def try_add_photo(self, photo: PhotoClue) -> None:
        """试拼一张新照片（按已入库、id 递增处理）。

        无冲突时提交会话状态；冲突时抛 :class:`ConflictError`，
        会话保持试拼前的占格与锚定不变。
        """
        piece = self._piece_of_tile.get(photo.tile)
        if piece is None:
            # 新砖先登记成孤立拼块（relative）；照片即便退回砖号也照旧保留
            piece = PieceLayout(
                piece_id=photo.tile, members=[photo.tile], pose={photo.tile: (0, 0, 0)}
            )
            self._pieces.append(piece)
            self._piece_of_tile[photo.tile] = piece

        # 该拼块加入新照片后的照片集（新照片 id 最大，排在该砖照片末尾）
        photos_by_tile: dict[str, list[PhotoClue]] = {}
        for tile in piece.members:
            photos = list(self._photos_by_tile.get(tile, ()))
            if tile == photo.tile:
                photos.append(photo)
            photos_by_tile[tile] = photos

        # 只重算本拼块的绝对定位
        selected = _select_anchor(piece, photos_by_tile)
        assert selected is not None  # 至少有刚加入的新照片
        anchor_tile, anchor_photo = selected
        placement = _absolute_placement(piece, anchor_tile, anchor_photo)

        # 原墙同格检查：顺序与整墙求解一致——先对照 piece_id 在前的拼块
        # 占格（按本拼块成员 BFS 序），再对照 piece_id 在后的拼块（按拼块
        # 序、成员 BFS 序取最先撞上的一块）；本拼块自身的旧占格不算。
        later_hits: dict[str, tuple[int, str, str, tuple[int, int]]] = {}
        for tile in piece.members:
            _, row, col = placement[tile]
            key = (row, col)
            occupant = self._abs_cells.get(key)
            if occupant is None:
                continue
            occ_tile, occ_piece_id, occ_index = occupant
            if occ_piece_id == piece.piece_id:
                continue
            if occ_piece_id < piece.piece_id:
                raise ConflictError(
                    f"砖 {occ_tile} 与砖 {tile} 在原墙上被定到同一格位 {key}",
                    sorted({occ_tile, tile}),
                )
            prev = later_hits.get(occ_piece_id)
            if prev is None or occ_index < prev[0]:
                later_hits[occ_piece_id] = (occ_index, occ_tile, tile, key)
        if later_hits:
            _, occ_tile, tile, key = later_hits[min(later_hits)]
            raise ConflictError(
                f"砖 {tile} 与砖 {occ_tile} 在原墙上被定到同一格位 {key}",
                sorted({occ_tile, tile}),
            )

        # 同拼块内全部照片（含新照片）与锚点定位互相校验
        _check_piece_photos(piece, anchor_tile, placement, photos_by_tile)

        # 接收：登记照片并更新锚定与占格。与既有定位一致的新照片不会改变
        # 已锚定拼块的格位；若发生变化（理论上不会）则按新定位重建占格。
        self._photos_by_tile.setdefault(photo.tile, []).append(photo)
        self._anchor_of[piece.piece_id] = (anchor_tile, anchor_photo)
        old = self._placement_of.get(piece.piece_id)
        if old != placement:
            if old is not None:
                for tile in piece.members:
                    _, row, col = old[tile]
                    self._abs_cells.pop((row, col), None)
            self._placement_of[piece.piece_id] = placement
            for index, tile in enumerate(piece.members):
                _, row, col = placement[tile]
                self._abs_cells[(row, col)] = (tile, piece.piece_id, index)


def fit_endpoint_key(tile_a: str, edge_a: int, tile_b: str, edge_b: int) -> tuple:
    """贴合线索的规范化端点对，用于查重（无向）。"""
    left = (tile_a, edge_a)
    right = (tile_b, edge_b)
    return tuple(sorted((left, right)))
