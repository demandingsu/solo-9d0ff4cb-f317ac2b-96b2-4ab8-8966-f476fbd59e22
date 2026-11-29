# 方形花砖复原服务（FastAPI + SQLite）

修复师把拆下的同尺寸方形花砖装回原墙。本服务保存两类拼砖线索并实时推拼，
另支持**砖面裂纹的登记、跨缝接续、查询与完工报工**：

- **贴合线索 fit**：哪两块砖的哪两条边贴合在一起；
- **照片线索 photo**：旧照片登记某砖的原墙行列 `(row, col)` 以及朝上的砖边 `up_edge`；
- **裂纹段 crack**：每块砖至多记一段裂纹，可标至多两个落在砖边的端点。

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

## 裂纹接续规则

- 每块已登记砖**最多登记一段**裂纹；每段可标 0~2 个端点，端点必须落在砖边上，
  且两个端点不能落在同一条边。
- 端点填砖边号 `edge`（1..4）与沿该边**顺时针**从起点量出的百分比 `percent`
  （取 1..99 的整数）。四边起点：1 上边=左上角向右，2 右边=右上角向下，
  3 下边=右下角向左，4 左边=左下角向上。
- 只有**直接登记了照片**的砖才参与跨缝接续：服务把端点按该砖照片格位与朝向
  旋转换算成墙坐标（内部 ×100 用整数计算，避免浮点误差），两块砖的端点墙坐标
  完全相等，即“同一条缝两侧的点对齐”，两段裂纹才接通。
- 缺少直接照片定位的砖，其裂纹暂列**单段**；之后补录照片会自动合并、
  撤销照片会自动拆开。
- 接续图的每个连通分量即**一道裂纹**（`crack_id` 取组内最小段号，分组变动时随之变化），
  每次查询按当前线索实时重算。
- 已补状态挂在**裂纹段**上：补录/撤销照片使裂纹拆开或合并时，已补的段仍记为已补。
- 报完工提交整组段号：生效时这些段必须**恰好组成当前一道裂纹**（不能只报一部分，
  也不能把多道裂纹或未接通的段混报），否则整笔退回、原进度照旧；
  重复报已补裂纹幂等成功，返回 `newly_repaired` 与 `already_repaired`。
- 撤销裂纹段会连同其已补标记一起删除；段号由 AUTOINCREMENT 分配，撤销后不复用。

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
| POST | `/api/cracks/segments` | 登记一段裂纹（每砖至多一段，至多两个砖边端点） |
| POST | `/api/cracks/revoke` | 按段号撤销一段裂纹（已补标记一并清除） |
| GET | `/api/cracks` | 查每道裂纹的段号与其中已补的段 |
| POST | `/api/cracks/complete` | 整组段号报完工（须恰好组成一道裂纹，否则退回） |

裂纹撤销也可走统一入口 `POST /api/clues/revoke`，`clue_type` 填 `crack`、
`clue_id` 填裂纹段号。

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

# 登记裂纹段：T1 右边自上而下 40% 处一个端点
curl -X POST localhost:8000/api/cracks/segments -H 'Content-Type: application/json' \
  -d '{"tile":"T1","endpoint1":{"edge":2,"percent":40}}'

# T2 左边顺时针 60%（即自下而上 60%）与 T1 同点对齐，两段接通成一道裂纹
curl -X POST localhost:8000/api/cracks/segments -H 'Content-Type: application/json' \
  -d '{"tile":"T2","endpoint1":{"edge":4,"percent":60}}'

# 查裂纹（段号、已补段、是否整道补完）
curl localhost:8000/api/cracks

# 整组报完工（段号乱序亦可，服务按集合比对）
curl -X POST localhost:8000/api/cracks/complete -H 'Content-Type: application/json' \
  -d '{"segment_ids":[2,1]}'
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
  service.py    试拼-冲突回滚、撤销编排、裂纹接续与报工
  solver.py     纯函数几何求解器（BFS 位姿传播 + 冲突检测）
  cracks.py     纯函数裂纹几何（端点墙坐标换算 + 并查集分组）
  database.py   SQLite 建表与存取（砖、线索、裂纹段、已补段）
tests/          端到端测试（拼砖 14 个 + 裂纹 11 个）
Dockerfile / docker-compose.yml
```
