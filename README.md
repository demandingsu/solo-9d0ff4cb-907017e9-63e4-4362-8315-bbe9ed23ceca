# 校刊合稿与稿酬服务（FastAPI + SQLite）

校刊编辑从几篇原稿里选段落拼成一期。本服务管理原稿与签发稿，把正文和脚注中的
引用统一换成合刊注号，并处理缺注、循环引用、排稿中补注等情况；在此基础上新增
**稿酬 API**：编辑选一批已签发刊号、填写每段整数分单价，按签发正文里的稿号/段号
生成待付单，同一段原稿跨刊登载只报支一次，出纳凭单号整批核准后才记入 SQLite 报支台账。

## 一、合稿规则（实现口径）

1. **原稿**带编号的段落（paragraphs）和脚注（footnotes），编号在稿内唯一、从 1 起。
2. **引用写法**：
   - `[#稿号-注号]`：跨稿引用，如 `[#2-3]`；
   - `[注号]`：本稿引用，如 `[4]`，等价于 `[#本稿号-4]`。
3. **统一编号**：按选段顺序读正文，新遇到的脚注从 1 起连续编号；
   **先给当前脚注编号，再顺着该脚注里的引用继续往下排（深度优先）**；
   已编号的脚注再被引用时只写回指（同一个合刊注号），不重复出现。
4. **缺注**：引用的脚注不存在时，记录从选段一路追到缺注的**引用链**
   （选段 → 中转脚注 → 缺注），本次合稿失败（不出 preview），可退回；
   已签发的稿件不受影响、照常可查。
5. **循环引用**：靠“已编号只回指”自然终止，不会死循环（见实测场景 B）。
6. **原稿照改**：原稿支持整篇更新，每次更新 `revision +1`。
7. **签发/退回前自动重排**：若选段、所引脚注有改动或缺注补齐，按最新原稿重排；
   草稿详情里的 `stale/stale_reasons` 会提示需要重排。仍有缺注时签发返回 422。
8. **签发快照**：签发时固化正文与脚注快照，分配刊号（默认 `KH-合稿单号`）；
   此后原稿再改也不影响已签发稿，凭刊号在 `GET /issued/{刊号}` 查询。

## 二、启动方式

### Docker Compose（要求）

```bash
docker compose up --build
# 打开 http://localhost:8000/docs 直接 Try it out 演示
```

SQLite 数据放在命名卷 `kanhe-data`（容器内 `/data/kanhe.db`），重启不丢。

### 本地直接运行（无需 Docker）

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
KANHE_DB_PATH=./.data/kanhe.db .venv/bin/uvicorn app.main:app --reload --port 8000
# http://127.0.0.1:8000/docs
```

### 跑测试与端到端演示

```bash
.venv/bin/python -m pytest                       # 19 个单元/API 测试（含 6 个稿酬）
bash tools/demo.sh                               # 合稿流程端到端实测（对运行中的服务）
bash tools/demo_royalty.sh                       # 稿酬端到端实测（脚本自启服务，无需先起）
```

稿酬演示脚本会在 `127.0.0.1:8011` 自启一个 uvicorn（用独立的
`.data/royalty-demo.db`，每次重跑重建），依次实测跨刊共用归属、冲突整单退回与
重开扣除、并发核准、重传原回执，完整输出留档 `tools/demo-royalty-output.log`。

## 三、接口一览（均见 /docs）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/manuscripts` | 提交原稿（不带 id 为新建） |
| PUT | `/manuscripts` | 原稿照改（带已存在 id，revision+1） |
| GET | `/manuscripts`、`/manuscripts/{id}` | 原稿查询 |
| POST | `/issues` | 建合稿单并立即排稿（缺注也建单，错误放 last_error） |
| PATCH | `/issues/{id}` | 调整选段/标题并重排 |
| POST | `/issues/{id}/recompile` | 按最新原稿手动重排（排稿中补注后用） |
| POST | `/issues/{id}/issue?issue_no=` | 签发（先重排；缺注 422；成功固化快照） |
| POST | `/issues/{id}/return` | 退回本次合稿（保留缺注链） |
| GET | `/issues`、`/issues/{id}` | 合稿单查询（含 preview、stale、快照） |
| GET | `/issued/{issue_no}` | **凭刊号查签发时的正文和脚注** |
| POST | `/royalty/preview` | 选一批刊号做稿酬核算（不开单）：去重段、最早签发归属、已报支段及原单号 |
| POST | `/royalty/orders` | **开稿酬待付单**（只核算）：`issue_nos` + 每段 `prices`（整数分），可选 `idempotency_key` |
| GET | `/royalty/orders`、`/royalty/orders/{order_no}` | 稿酬单列表 / 按单号查当时明细与回执 |
| POST | `/royalty/orders/{order_no}/approve` | **出纳凭单号整批核准**：写报支台账；冲突 409 整单退回；重复提交返回原回执 |
| GET | `/royalty/payments` | SQLite 段级报支台账（每段一条，附原单号） |

合稿单状态：`draft`（草稿，可改可排）→ `issued`（已签发，只读）/ `returned`（已退回，终态）。

稿酬单状态：`pending`（待付，只核算未记账）→ `approved`（已核准=已报支，终态）；
核准遇冲突置 `rejected`（整单退回，终态；重开新单时冲突段自动扣除）。
单号格式 `ROY-{id:06d}`（如 `ROY-000001`）。

## 四、主要数据结构

原稿：

```json
{
  "title": "甲稿",
  "paragraphs": [{"seq": 1, "text": "正文[1]，跨稿[#2-1]"}],
  "footnotes": [{"seq": 1, "text": "甲注1，另见[#1-2]"}, {"seq": 2, "text": "甲注2"}]
}
```

排稿成功后的 `preview`：

```json
{
  "body": [{"order": 1, "manuscript_id": 1, "paragraph_seq": 1, "text": "正文[1]，跨稿[2]"}],
  "footnotes": [
    {"issue_footnote_no": 1, "manuscript_id": 1, "footnote_seq": 1, "text": "甲注1，另见[3]"},
    {"issue_footnote_no": 2, "manuscript_id": 2, "footnote_seq": 1, "text": "..."},
    {"issue_footnote_no": 3, "manuscript_id": 1, "footnote_seq": 2, "text": "甲注2"}
  ],
  "footnote_mapping": [ {"issue_footnote_no": 1, "manuscript_id": 1, "footnote_seq": 1} ]
}
```

缺注时的 `last_error.missing`（引用链）：

```json
[{
  "missing_ref": {"manuscript_id": 6, "footnote_seq": 9},
  "marker": "[#6-9]",
  "chain": [
    {"type": "selection", "selection_index": 1, "manuscript_id": 5, "paragraph_seq": 1},
    {"type": "footnote", "manuscript_id": 6, "footnote_seq": 1, "issue_footnote_no": 1}
  ]
}]
```

## 五、合稿流程实测结果

测试代码：`tests/`（合稿 13 个 + 稿酬 6 个，共 **19 个全部通过**）；
合稿端到端脚本：`tools/demo.sh`（完整输出留档 `tools/demo-output.log`）；
稿酬端到端脚本：`tools/demo_royalty.sh`（输出留档 `tools/demo-royalty-output.log`）。

### 场景 A：跨稿同号 + DFS 编号
甲稿注 1 与乙稿注 1 同号，合刊中分别得到注号 1、2；正文引用统一改写，
乙稿正文里的本稿 `[1]` 回指为 `[2]`。✅

### 场景 B：循环引用
甲注 1 引乙注 1、乙注 1 回引甲注 1：甲 1→合刊 1，乙 1→合刊 2，
注文渲染为 `环甲1，另见[2]` / `环乙1，回到[1]`，无死循环。✅

### 场景 C：缺注链 + 排稿中补注
- 选段引 `[#6-1]`，中转注 1 又引不存在的 `[#6-9]`：返回两层引用链，preview 为空；
- 直接签发被 422 拒绝；退回成功且缺注链保留、可查；
- 新建一单后给原稿 6 补上 9 号注（原稿照改），`recompile` 重排成功，
  两个注连续编号 1、2，随后签发 `KH-2026-DEMO`；
- 签发后再篡改原稿 6，`GET /issued/KH-2026-DEMO` 快照文字不变。✅

### 场景 D：stale 重排提示
原稿照改后草稿 `stale=true` 并给出 `原稿 7 已修改（revision 1→2）`；
重排后 stale 清除、preview 采用最新原稿。✅

## 六、稿酬 API（同一段原稿登几期，只报支一次）

### 6.1 业务流程与实现口径

1. **选刊**：编辑提交一批已签发刊号 `issue_nos`（去重、保序）。服务端只认
   `Issue.status=issued` 且有 `issued_snapshot` 的刊号；不存在 → 404 并列缺失刊号，
   未签发 → 409。
2. **取段**：段集合严格来自各刊**签发快照正文** `issued_snapshot.body` 里的
   `(manuscript_id, paragraph_seq)`（即签发正文里的稿号和段号）。脚注在
   `footnotes` 中，不参与稿酬。
3. **去重与归属**：
   - 同一期正文里重复选同一段（body 出现多行同键）只算一次；
   - 跨刊共用的段在批内只生成一行，`contained_in` 列出所有含该段的刊号；
   - 归属刊号取本批中**最早签发**的一期：按 `issued_at`（并列按合稿单 id），
     响应字段 `attributed_issue_no`。
4. **单价与金额**：编辑对每个待付段填 `unit_price_fen`（整数分，≥0）。
   一行金额 = 单价 × 1（绝不按出现次数/刊数倍增），`total_fen` 为合计。
5. **已报支段另列**：开单时查 `royalty_payments` 台账，凡段键已被某张
   `approved` 单支付，就从 `lines` 扣除、放进 `already_paid`，并带
   `original_order_no`（原单号）。`POST /royalty/preview` 只核算不落库，
   供编辑填表；`POST /royalty/orders` 才生成 `pending` 待付单。
6. **核准记账**：出纳 `POST /royalty/orders/{order_no}/approve` 凭单号**整批**
   核准；成功后逐段写 `royalty_payments`（报支记录），单置 `approved` 并固化
   `receipt` 回执。开单阶段不写台账（测试断言开单后台账为空）。
7. **冲突整单退回**：核准临界区再查一次台账。若单内任一段已被其他单核准
   （开单后才发生的重叠、或并发核准），整单置 `rejected`，返回 **409** 且
   `detail.conflicts` 给出 `{manuscript_id, paragraph_seq, original_order_no}`；
   该单一分不记。之后重开新单时，这些段出现在 `already_paid` 被扣除，
   只为仍未报支的段开单。
8. **并发安全**：进程内 `threading.Lock` 把“查冲突 → 插台账 → 置核准”串行化；
   台账表对 `(manuscript_id, paragraph_seq)` 建 **UNIQUE 约束**作为跨进程/多
   worker 的最终防线，捕获 `IntegrityError` 后回滚并按台账把本单置退回或返回
   孪生请求的原回执；SQLite 连接设 `busy_timeout=30000` 与 WAL。
9. **重传幂等**：已核准单再次 `approve` 直接返回库内原 `receipt`（核准时间、
   明细不变，不重复记账）；开单请求可带 `idempotency_key`，同键重传返回原单
   （并发同键由唯一约束兜底）。`GET /royalty/orders/{order_no}` 返回开单时
   固化的 `lines/already_paid/conflicts` 与核准回执，即“当时的明细”。

### 6.2 数据结构（SQLite 新表，`init_db` 自动建表）

- `royalty_orders`：`order_no`（唯一，`ROY-000001`）、`idempotency_key`（唯一可空）、
  `status`（pending/approved/rejected）、`issue_nos`、`lines`（应付段快照）、
  `already_paid`、`conflicts`、`total_fen`、`receipt`（核准回执 JSON）、
  `created_at/approved_at/rejected_at`。
- `royalty_payments`：段级报支台账，`order_no`、`manuscript_id`、`paragraph_seq`、
  `attributed_issue_no`、`unit_price_fen`、`amount_fen`、`approved_at`；
  **UNIQUE(manuscript_id, paragraph_seq)** 保证同段只报支一次。

### 6.3 调用示例

```bash
# 1) 核算（返回待付段与已报支段）
curl -X POST http://localhost:8000/royalty/preview \
  -H 'Content-Type: application/json' \
  -d '{"issue_nos":["KH-2026-01","KH-2026-02"]}'

# 2) 开待付单（prices 必须恰好覆盖 preview.segments）
curl -X POST http://localhost:8000/royalty/orders -H 'Content-Type: application/json' -d '{
  "issue_nos": ["KH-2026-01", "KH-2026-02"],
  "idempotency_key": "optional-retry-key",
  "prices": [
    {"manuscript_id": 1, "paragraph_seq": 1, "unit_price_fen": 500},
    {"manuscript_id": 1, "paragraph_seq": 2, "unit_price_fen": 300},
    {"manuscript_id": 2, "paragraph_seq": 1, "unit_price_fen": 400}
  ]}'
# → {"order_no":"ROY-000001","status":"pending","total_fen":1200,
#    "lines":[{"manuscript_id":1,"paragraph_seq":1,
#              "attributed_issue_no":"KH-2026-01","amount_fen":500,
#              "contained_in":["KH-2026-01","KH-2026-02"], ...}],
#    "already_paid":[...已报支段及 original_order_no...]}

# 3) 出纳核准（重复调用返回同一 receipt）
curl -X POST http://localhost:8000/royalty/orders/ROY-000001/approve

# 4) 按单号查当时明细 / 查台账
curl http://localhost:8000/royalty/orders/ROY-000001
curl http://localhost:8000/royalty/payments
```

单价与合计全程使用**整数分**，不引入浮点金额。

### 6.4 本次实测结果（2026-12-05，真实 uvicorn + SQLite）

`bash tools/demo_royalty.sh` 全流程退出码 0，完整输出见
`tools/demo-royalty-output.log`，关键结果：

- **跨刊共用**：段 `(稿1,段1)` 同时在 `KH-ROY-2026-01`（先签发）与
  `KH-ROY-2026-02` 中，预览/单据均归入 `KH-ROY-2026-01`，`contained_in`
  含两刊，金额只计 500 分一次；`ROY-000001` 合计 1200 分（500+300+400），
  核准后台账 3 条。同批再核算，3 段全部进入 `already_paid`，原单号
  `ROY-000001`；全已报支批次再开单被 422 拒绝。脚注（稿1 注1）随快照保留
  但不产生稿酬行。✅
- **冲突退回 + 重开扣除**：`ROY-000002`（丙期 C/D）先核准；重叠的
  `ROY-000003`（丙/丁期 C/D/E）核准返回 **HTTP 409**，`conflicts` 列出
  `(3,1)→ROY-000002`、`(3,2)→ROY-000002`，单状态 `rejected` 且可按单号查；
  重开 `ROY-000004` 时 C/D 已在 `already_paid` 扣除，只为 E（900 分）开单并
  核准成功；台账最终 C/D 挂 ROY-000002、E 挂 ROY-000004，无重复。✅
- **并发核准**：`ROY-000005`（戊期 X/Y）与 `ROY-000006`（戊/己期 X/Y/Z）
  两个请求同时发出核准，实测 `ROY-000005 → 200 approved`、
  `ROY-000006 → 409 rejected`，冲突段 X/Y 的原单号均为赢家 `ROY-000005`，
  输家独有的 Z 未入账；脚本内置不变量校验通过（一成一败、台账段键唯一）。
  pytest 中另有线程池 + Barrier 的并发用例，以及**同一单两个并发核准**均
  200 且回执完全一致、台账仅一条的用例，连跑多轮无 flake。
  额外的高压实测（驱动脚本 `/tmp/roy_stress.py`，输出留档
  `tools/royalty-stress-output.log`）：**12 张含同一段的待付单同时核准**，
  状态码恰为 1×200 + 11×409，11 张败单冲突原单号全部指向唯一赢家，
  台账该段仅 1 行；**同一单 10 个并发核准**全部 200、回执一致、台账 1 行。✅
- **重传**：对已核准的 `ROY-000001` 再次核准返回 200，`receipt` 与
  `approved_at` 与首次完全一致，台账未增加；带 `idempotency_key` 的开单
  请求重传两次均返回 `ROY-000007`。✅
- **SQLite 核对**：脚本末尾直接查 `.data/royalty-demo.db`，
  `royalty_payments` 8 行 = 8 个去重段（RO1×3 + RO2×2 + RO4×1 + RO5×2），
  各单状态与合计与 API 一致。✅
- 回归：`pytest` 全量 **19 passed**；原 `tools/demo.sh` 对更新后的服务
  重跑退出码 0（缺注 422、补注签发 `KH-2026-DEMO`、stale 提示等原场景不变，
  输出留档 `/tmp/demo-baseline-rerun.log`）。

## 七、目录结构

```
app/
  main.py             FastAPI 入口（lifespan 建表，/docs 演示，挂载合稿+稿酬路由）
  database.py         SQLite 引擎/会话（busy_timeout + WAL）
  models.py           Manuscript、Issue、RoyaltyOrder、RoyaltyPayment 模型
  schemas.py          Pydantic 校验（含稿酬请求/响应模型）
  compiler.py         引用解析、DFS 统一编号、缺注链、指纹
  services.py         合稿业务编排（排稿/签发/退回/快照/stale）
  routers.py          合稿 HTTP 路由
  royalty_service.py  稿酬核算/开单/核准/冲突/并发幂等/台账
  royalty_routers.py  /royalty 与 /royalty/orders HTTP 路由
tests/                pytest（每用例独立临时库）：test_api.py、test_compiler.py、test_royalty.py
tools/demo.sh            合稿端到端实测脚本（输出 demo-output.log）
tools/demo_royalty.sh    稿酬端到端实测脚本（自启服务，输出 demo-royalty-output.log）
tools/royalty-stress-output.log  12 单争一段 + 同单 10 并发重传的压力实测留档
Dockerfile / docker-compose.yml / requirements.txt
```

## 八、余项与说明

- 当前环境**未安装 Docker/容器运行时，也无免密 sudo**（无 `/var/run/docker.sock`、
  无 `docker`/`podman` 命令），因此未能在本机实际 `docker compose up --build`；
  已用 YAML 解析校验 `docker-compose.yml`、核对 Dockerfile 的 `COPY app ./app`
  会带走新增模块，并用与容器相同的命令
  `uvicorn app.main:app --host 0.0.0.0 --port 8000` 在本地虚拟环境完成
  全量实测（19 个 pytest + 两个端到端脚本）。Docker 路径的首次构建建议在有
  Docker 的环境执行 `docker compose up --build` 后打开 `/docs` 复核。
- 本地运行测试/演示用的虚拟环境在 `.venv/`（按 `requirements.txt` 安装运行依赖，
  另装了 `pytest`、`httpx` 供 TestClient 使用；二者不进镜像 requirements）。
- 稿酬单价按“段”计价，请求中的 `prices` 必须与开单时服务端核算出的待付段
  （`POST /royalty/preview` 的 `segments`）一一对应；已报支段只需在预览/单据的
  `already_paid` 中查看，无需也不能再填价。
- 并发核准的进程内锁面向单容器单 uvicorn worker（compose 默认形态）；
  台账唯一约束是跨进程/多 worker 的最终防线，冲突时败方整单退回而非部分记账。
- 原稿更新为整篇替换（段落/脚注全量提交），不做单段局部编辑。
- 引用标记仅识别 `[n]` 与 `[#m-n]` 两种数字形式；普通方括号文字（如 `[备注]`）不会被误解析。
- 退回（returned）为终态，不再开放编辑；需要重做请新建合稿单。
- 稿酬 `rejected` 单同为终态（保留冲突留档可查）；改正后请用同一批刊号**重开
  新待付单**，已核准段会自动扣除。
- 无鉴权/多用户概念，定位为单机编辑/出纳工具；SQLite 配合短事务、WAL 与
  唯一约束串行写入。
