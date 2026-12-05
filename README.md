# 校刊合稿服务（FastAPI + SQLite）

校刊编辑从几篇原稿里选段落拼成一期。本服务管理原稿与签发稿，把正文和脚注中的
引用统一换成合刊注号，并处理缺注、循环引用、排稿中补注等情况。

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
.venv/bin/python -m pytest                       # 13 个单元/API 测试
bash tools/demo.sh                               # 对运行中的服务做端到端实测
```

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

合稿单状态：`draft`（草稿，可改可排）→ `issued`（已签发，只读）/ `returned`（已退回，终态）。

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

## 五、实测结果

测试代码：`tests/`（13 个，全部通过）；端到端脚本：`tools/demo.sh`
（完整输出留档 `tools/demo-output.log`）。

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

## 六、目录结构

```
app/
  main.py        FastAPI 入口（lifespan 建表，/docs 演示）
  database.py    SQLite 引擎/会话
  models.py      Manuscript、Issue 模型
  schemas.py     Pydantic 校验
  compiler.py    引用解析、DFS 统一编号、缺注链、指纹
  services.py    业务编排（排稿/签发/退回/快照/stale）
  routers.py     HTTP 路由
tests/           pytest（每用例独立临时库）
tools/demo.sh    端到端实测脚本
Dockerfile / docker-compose.yml / requirements.txt
```

## 七、余项与说明

- 当前环境未安装 Docker，compose 文件已按常规写法编写并做 YAML/结构校验，
  但**未能在本机实际 `docker compose up` 验证**；本地 uvicorn 全流程已实测通过。
- 原稿更新为整篇替换（段落/脚注全量提交），不做单段局部编辑。
- 引用标记仅识别 `[n]` 与 `[#m-n]` 两种数字形式；普通方括号文字（如 `[备注]`）不会被误解析。
- 退回（returned）为终态，不再开放编辑；需要重做请新建合稿单。
- 无鉴权/多用户概念，定位为单机编辑工具；SQLite 配合短事务串行写入。
