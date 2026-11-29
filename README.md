# 方形花砖复原服务（FastAPI + SQLite）

修复师把拆下的同尺寸方形花砖装回原墙。本服务保存两类线索并实时推拼：

- **贴合线索 fit**：哪两块砖的哪两条边贴合在一起；
- **照片线索 photo**：旧照片登记某砖的原墙行列 `(row, col)` 以及朝上的砖边 `up_edge`。

## 几何约定

- 砖四边按砖自身正面坐标系顺时针编号：**1=上，2=右，3=下，4=左**。
- 砖只在墙平面内旋转、正面始终朝外，用 `up_edge`（1..4）表示朝向。
- 墙格 `(row, col)`：向右 `col+1`，向下 `row+1`。
- 两砖贴合时，贴合边在墙面上指向相反方向，由此推出相邻砖的相对格位与旋转量。
- 贴合关系把砖连成连通分量（拼块 piece）。拼块内只要有一张照片，整块即获得
  **absolute（原墙绝对）**定位；没有照片的拼块给 **relative（相对）**定位，
  坐标以拼块左上角归零，根砖固定 1 号边朝上。

## 冲突规则（入库前试拼，冲突即退回）

- 同一条砖边与两条不同的边贴合 → 冲突，报该砖号；
- 贴合/照片线索对同一砖推出不同格位或朝向 → 冲突，报相关砖号；
- 两砖在同一拼块内或原墙上被定到同一格 → 冲突，报两块砖号；
- 冲突的新线索不会写库，原试拼完整保留；批量提交时逐条试拼，
  两条各自成立却互相冲突的线索只收先成立的一条；
- 撤销照片线索后，失去照片锚定的拼块自动退回 relative 定位。

## 启动

### Docker Compose（推荐）

```bash
docker compose up --build
# 打开 http://localhost:8000/docs 即可在 Swagger UI 录入、撤销、查砖位
```

SQLite 数据文件位于容器内 `/data/tiles.db`，由 compose 的命名卷 `tile-data` 持久化。

### 本地直接运行

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload
```

数据库路径由环境变量 `TILE_DB_PATH` 控制，默认 `./data/tiles.db`。

## 接口一览（详见 /docs）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/tiles` | 批量登记砖号（线索里出现的砖也会自动登记） |
| GET | `/api/tile-ids` | 全部砖号 |
| POST | `/api/clues/fit` | 录入贴合线索 |
| POST | `/api/clues/photo` | 录入照片定位线索 |
| POST | `/api/clues` | 统一录入入口（按 `clue_type` 分派） |
| POST | `/api/clues/batch` | 批量录入，冲突逐条退回 |
| POST | `/api/clues/revoke` | 按类型+id 撤销线索 |
| GET | `/api/clues` | 查看全部已保存线索 |
| GET | `/api/tiles/positions` | 查全部砖位（absolute/relative + 行列 + 朝向） |
| GET | `/api/tiles/{tile_id}/position` | 查单块砖 |

录入响应状态：`accepted` / `duplicate`（幂等重复）/ `conflict`（含 `conflict_tiles` 与原因）/ `invalid`。

### 示例

```bash
# T1 右边(2) 贴 T2 左边(4)
curl -X POST localhost:8000/api/clues/fit -H 'Content-Type: application/json' \
  -d '{"tile_a":"T1","edge_a":2,"tile_b":"T2","edge_b":4}'

# 照片：T1 原墙第 3 行第 5 列，1 号边朝上
curl -X POST localhost:8000/api/clues/photo -H 'Content-Type: application/json' \
  -d '{"tile":"T1","row":3,"col":5,"up_edge":1}'

curl localhost:8000/api/tiles/positions
```

## 测试

```bash
.venv/bin/python -m pytest tests/ -v
```

## 目录结构

```
app/
  main.py       FastAPI 路由
  schemas.py    Pydantic 请求/响应模型
  service.py    试拼-冲突回滚、撤销编排
  solver.py     纯函数几何求解器（BFS 位姿传播 + 冲突检测）
  database.py   SQLite 建表与存取
tests/          端到端测试（14 个用例）
Dockerfile / docker-compose.yml
```
