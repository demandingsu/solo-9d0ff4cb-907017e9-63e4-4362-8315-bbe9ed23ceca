#!/usr/bin/env bash
# 稿酬 API 端到端实测（对真实 uvicorn 服务发 HTTP）：
#   场景 1 跨刊共用：同一段登两期，归入本批最早签发刊号，只计一次；
#   场景 2 冲突退回：已被其他单核准的段 → 整单 409 退回并列原单号，重开扣除；
#   场景 3 并发核准：两单同时核准重叠段，一成一败，台账每段仅一条；
#   场景 4 重传：已核准单再次核准返回原回执；开单幂等键重传返回原单；按单号查明细。
# 用法：bash tools/demo_royalty.sh   （可用 ROYALTY_PORT / PYTHON 覆盖）
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-$PWD/.venv/bin/python}
[ -x "$PY" ] || PY=python3
PORT=${ROYALTY_PORT:-8011}
BASE=${BASE:-http://127.0.0.1:$PORT}
DB=${ROYALTY_DB:-.data/royalty-demo.db}

# 全新演示库，稿号/刊号/单号顺序可预期
rm -f "$DB" "$DB-wal" "$DB-shm"
UVLOG=/tmp/royalty-uvicorn.log
KANHE_DB_PATH="$DB" "$PY" -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT" >"$UVLOG" 2>&1 &
SERVER_PID=$!
cleanup() { kill "$SERVER_PID" 2>/dev/null || true; wait "$SERVER_PID" 2>/dev/null || true; }
trap cleanup EXIT

pp() { "$PY" -c "import json,sys; print(json.dumps(json.load(sys.stdin), ensure_ascii=False, indent=2))"; }
jget() { # $1=响应文件  $2=点路径，如 order_no / detail.conflicts
  "$PY" - "$1" "$2" <<'PY'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))
for part in sys.argv[2].split("."):
    d = d[int(part)] if part.isdigit() else d[part]
print(d)
PY
}

echo "等待服务启动 $BASE/health ..."
ok=0
for _ in $(seq 1 60); do
  if curl -s --max-time 2 "$BASE/health" 2>/dev/null | grep -q '"ok"'; then ok=1; break; fi
  sleep 0.5
done
if [ "$ok" != 1 ]; then echo "服务启动失败，见 $UVLOG"; tail -30 "$UVLOG"; exit 1; fi
curl -s "$BASE/health"; echo

echo "================ /docs 中注册的稿酬接口 ================"
curl -s "$BASE/openapi.json" | "$PY" -c "
import json,sys
spec=json.load(sys.stdin)
for p, methods in sorted(spec['paths'].items()):
    if '/royalty' in p:
        print(' ', ','.join(m.upper() for m in methods), p)
"

echo
echo "================ 场景 1：跨刊共用段 → 最早签发归属 → 只付一次 ================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"共享稿","paragraphs":[
    {"seq":1,"text":"同一段原稿登了两期，正文带脚注[1]"},
    {"seq":2,"text":"甲刊专属段"}],
  "footnotes":[{"seq":1,"text":"共享稿脚注：脚注不计稿酬"}]}' -o /tmp/roy_m1.json
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"乙刊稿","paragraphs":[{"seq":1,"text":"乙刊专属正文"}],"footnotes":[]}' -o /tmp/roy_m2.json
M1=$(jget /tmp/roy_m1.json id); M2=$(jget /tmp/roy_m2.json id)
echo "稿号 M1=$M1 M2=$M2（脚注随签发快照保留，但稿酬只取正文段）"

curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊甲期\",\"selections\":[
    {\"manuscript_id\":$M1,\"paragraph_seq\":1},
    {\"manuscript_id\":$M1,\"paragraph_seq\":2}]}" -o /tmp/roy_i1.json
I1=$(jget /tmp/roy_i1.json id)
curl -s -X POST "$BASE/issues/$I1/issue?issue_no=KH-ROY-2026-01" \
  -o /tmp/roy_i1_issue.json -w '签发 KH-ROY-2026-01（甲期，最早）HTTP %{http_code}\n'
"$PY" -c "import json; d=json.load(open('/tmp/roy_i1_issue.json')); print('  签发状态:', d['status'], '刊号:', d['issue_no'], '正文段数:', len(d['issued_snapshot']['body']))"

curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊乙期\",\"selections\":[
    {\"manuscript_id\":$M1,\"paragraph_seq\":1},
    {\"manuscript_id\":$M2,\"paragraph_seq\":1}]}" -o /tmp/roy_i2.json
I2=$(jget /tmp/roy_i2.json id)
curl -s -X POST "$BASE/issues/$I2/issue?issue_no=KH-ROY-2026-02" -o /tmp/roy_i2_issue.json -w 'issue B HTTP %{http_code}\n'

echo "--- 核算预览（批内顺序 A,B；共享段应归属 A）---"
curl -s -X POST "$BASE/royalty/preview" -H 'Content-Type: application/json' \
  -d '{"issue_nos":["KH-ROY-2026-01","KH-ROY-2026-02"]}' | pp

echo "--- 开待付单 RO1：M1-1=500 分，M1-2=300 分，M2-1=400 分 ---"
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-01\",\"KH-ROY-2026-02\"],
  \"prices\":[
    {\"manuscript_id\":$M1,\"paragraph_seq\":1,\"unit_price_fen\":500},
    {\"manuscript_id\":$M1,\"paragraph_seq\":2,\"unit_price_fen\":300},
    {\"manuscript_id\":$M2,\"paragraph_seq\":1,\"unit_price_fen\":400}]}" \
  -o /tmp/roy_ro1.json -w 'create RO1 HTTP %{http_code}\n'
pp < /tmp/roy_ro1.json
NO1=$(jget /tmp/roy_ro1.json order_no)

echo "--- 开单后台账应为空（只核算，未报支）---"
curl -s "$BASE/royalty/payments" | pp

echo "--- 出纳凭单号整批核准 $NO1 ---"
curl -s -X POST "$BASE/royalty/orders/$NO1/approve" -o /tmp/roy_ro1_approve.json -w 'approve RO1 HTTP %{http_code}\n'
pp < /tmp/roy_ro1_approve.json

echo "--- 同批再次核算：3 段全部进入 already_paid 并附原单号 $NO1 ---"
curl -s -X POST "$BASE/royalty/preview" -H 'Content-Type: application/json' \
  -d '{"issue_nos":["KH-ROY-2026-02","KH-ROY-2026-01"]}' | pp

echo
echo "================ 场景 2：冲突整单退回 + 重开扣除 ================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"冲突稿","paragraphs":[
    {"seq":1,"text":"冲突段 C"},{"seq":2,"text":"冲突段 D"}],"footnotes":[]}' -o /tmp/roy_m3.json
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"丁刊独有稿","paragraphs":[{"seq":1,"text":"丁刊独有段 E"}],"footnotes":[]}' -o /tmp/roy_m4.json
M3=$(jget /tmp/roy_m3.json id); M4=$(jget /tmp/roy_m4.json id)

curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊丙期\",\"selections\":[
    {\"manuscript_id\":$M3,\"paragraph_seq\":1},
    {\"manuscript_id\":$M3,\"paragraph_seq\":2}]}" -o /tmp/roy_i3.json
I3=$(jget /tmp/roy_i3.json id)
curl -s -X POST "$BASE/issues/$I3/issue?issue_no=KH-ROY-2026-03" -o /dev/null -w 'issue C HTTP %{http_code}\n'

curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊丁期\",\"selections\":[
    {\"manuscript_id\":$M3,\"paragraph_seq\":1},
    {\"manuscript_id\":$M4,\"paragraph_seq\":1}]}" -o /tmp/roy_i4.json
I4=$(jget /tmp/roy_i4.json id)
curl -s -X POST "$BASE/issues/$I4/issue?issue_no=KH-ROY-2026-04" -o /dev/null -w 'issue D HTTP %{http_code}\n'

echo "--- RO2：批次[丙期]，C=600 D=200 ---"
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-03\"],
  \"prices\":[
    {\"manuscript_id\":$M3,\"paragraph_seq\":1,\"unit_price_fen\":600},
    {\"manuscript_id\":$M3,\"paragraph_seq\":2,\"unit_price_fen\":200}]}" \
  -o /tmp/roy_ro2.json -w 'create RO2 HTTP %{http_code}\n'
NO2=$(jget /tmp/roy_ro2.json order_no); echo "RO2=$NO2（待付）"

echo "--- RO3：批次[丙期,丁期]，C=700 D=100 E=900（与 RO2 重叠 C/D，先都开单）---"
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-03\",\"KH-ROY-2026-04\"],
  \"prices\":[
    {\"manuscript_id\":$M3,\"paragraph_seq\":1,\"unit_price_fen\":700},
    {\"manuscript_id\":$M3,\"paragraph_seq\":2,\"unit_price_fen\":100},
    {\"manuscript_id\":$M4,\"paragraph_seq\":1,\"unit_price_fen\":900}]}" \
  -o /tmp/roy_ro3.json -w 'create RO3 HTTP %{http_code}\n'
NO3=$(jget /tmp/roy_ro3.json order_no); echo "RO3=$NO3（待付）"

echo "--- 先核准 RO2（C/D 入账，成为冲突原单）---"
curl -s -X POST "$BASE/royalty/orders/$NO2/approve" -o /tmp/roy_ro2_approve.json -w 'approve RO2 HTTP %{http_code}\n'
"$PY" -c "import json; d=json.load(open('/tmp/roy_ro2_approve.json')); print('RO2 核准:', d['status'], '合计', d['total_fen'], '分')"

echo "--- 再核准 RO3：C/D 已被 RO2 核准 → 整单 409 退回，列出冲突段和原单号 ---"
curl -s -X POST "$BASE/royalty/orders/$NO3/approve" -o /tmp/roy_ro3_approve.json -w 'approve RO3 HTTP %{http_code}（预期 409）\n'
pp < /tmp/roy_ro3_approve.json
echo "--- 按单号查 RO3：状态 rejected，冲突留档 ---"
curl -s "$BASE/royalty/orders/$NO3" | pp

echo "--- 重开 RO4：同批核算后 C/D 已报支被扣除，只需为 E=900 开单并核准 ---"
curl -s -X POST "$BASE/royalty/preview" -H 'Content-Type: application/json' \
  -d '{"issue_nos":["KH-ROY-2026-03","KH-ROY-2026-04"]}' | pp
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-03\",\"KH-ROY-2026-04\"],
  \"prices\":[{\"manuscript_id\":$M4,\"paragraph_seq\":1,\"unit_price_fen\":900}]}" \
  -o /tmp/roy_ro4.json -w 'create RO4 HTTP %{http_code}\n'
pp < /tmp/roy_ro4.json
NO4=$(jget /tmp/roy_ro4.json order_no)
curl -s -X POST "$BASE/royalty/orders/$NO4/approve" -o /tmp/roy_ro4_approve.json -w 'approve RO4 HTTP %{http_code}\n'
"$PY" -c "import json; d=json.load(open('/tmp/roy_ro4_approve.json')); print('RO4 核准:', d['status'], '合计', d['total_fen'], '分；行:', [(l['manuscript_id'],l['paragraph_seq']) for l in d['lines']])"

echo
echo "================ 场景 3：并发核准（两单重叠 X/Y，同时提交）================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"并发稿","paragraphs":[
    {"seq":1,"text":"并发段 X"},{"seq":2,"text":"并发段 Y"}],"footnotes":[]}' -o /tmp/roy_m5.json
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"并发独有稿","paragraphs":[{"seq":1,"text":"并发独有段 Z"}],"footnotes":[]}' -o /tmp/roy_m6.json
M5=$(jget /tmp/roy_m5.json id); M6=$(jget /tmp/roy_m6.json id)
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊戊期\",\"selections\":[
    {\"manuscript_id\":$M5,\"paragraph_seq\":1},
    {\"manuscript_id\":$M5,\"paragraph_seq\":2}]}" -o /tmp/roy_i5.json
I5=$(jget /tmp/roy_i5.json id)
curl -s -X POST "$BASE/issues/$I5/issue?issue_no=KH-ROY-2026-05" -o /dev/null -w 'issue E HTTP %{http_code}\n'
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊己期\",\"selections\":[
    {\"manuscript_id\":$M5,\"paragraph_seq\":1},
    {\"manuscript_id\":$M6,\"paragraph_seq\":1}]}" -o /tmp/roy_i6.json
I6=$(jget /tmp/roy_i6.json id)
curl -s -X POST "$BASE/issues/$I6/issue?issue_no=KH-ROY-2026-06" -o /dev/null -w 'issue F HTTP %{http_code}\n'

curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-05\"],
  \"prices\":[
    {\"manuscript_id\":$M5,\"paragraph_seq\":1,\"unit_price_fen\":100},
    {\"manuscript_id\":$M5,\"paragraph_seq\":2,\"unit_price_fen\":200}]}" \
  -o /tmp/roy_ro5.json -w 'create RO5 HTTP %{http_code}\n'
NO5=$(jget /tmp/roy_ro5.json order_no)
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d "{
  \"issue_nos\":[\"KH-ROY-2026-05\",\"KH-ROY-2026-06\"],
  \"prices\":[
    {\"manuscript_id\":$M5,\"paragraph_seq\":1,\"unit_price_fen\":110},
    {\"manuscript_id\":$M5,\"paragraph_seq\":2,\"unit_price_fen\":210},
    {\"manuscript_id\":$M6,\"paragraph_seq\":1,\"unit_price_fen\":300}]}" \
  -o /tmp/roy_ro6.json -w 'create RO6 HTTP %{http_code}\n'
NO6=$(jget /tmp/roy_ro6.json order_no)
echo "并发核准 $NO5 与 $NO6 ..."
curl -s -o /tmp/roy_race_a.json -w '%{http_code}' -X POST "$BASE/royalty/orders/$NO5/approve" > /tmp/roy_race_code_a &
PA=$!
curl -s -o /tmp/roy_race_b.json -w '%{http_code}' -X POST "$BASE/royalty/orders/$NO6/approve" > /tmp/roy_race_code_b &
PB=$!
wait $PA $PB
CA=$(cat /tmp/roy_race_code_a); CB=$(cat /tmp/roy_race_code_b)
echo "结果：$NO5 HTTP $CA ；$NO6 HTTP $CB （必须一个 200、一个 409）"
echo "--- $NO5 响应 ---"; pp < /tmp/roy_race_a.json
echo "--- $NO6 响应 ---"; pp < /tmp/roy_race_b.json

echo "--- 台账核对：每个段键恰好一条报支 ---"
curl -s "$BASE/royalty/payments" -o /tmp/roy_payments.json
pp < /tmp/roy_payments.json
"$PY" - /tmp/roy_race_code_a /tmp/roy_race_code_b /tmp/roy_race_a.json /tmp/roy_race_b.json /tmp/roy_payments.json "$M5" "$M6" <<'PY'
import json, sys
code_a, code_b, body_a, body_b, payments_f, m5, m6 = sys.argv[1:]
ca, cb = open(code_a).read().strip(), open(code_b).read().strip()
assert sorted([ca, cb]) == ["200", "409"], f"并发结果不符合预期: {ca},{cb}"
bodies = [(ca, json.load(open(body_a))), (cb, json.load(open(body_b)))]
win = next(b for c, b in bodies if c == "200")
lose = next(b for c, b in bodies if c == "409")
assert lose["detail"]["status"] == "rejected"
conflicts = {(c["manuscript_id"], c["paragraph_seq"]): c["original_order_no"]
             for c in lose["detail"]["conflicts"]}
assert set(conflicts) == {(int(m5), 1), (int(m5), 2)}, conflicts
assert all(no == win["order_no"] for no in conflicts.values())
payments = json.load(open(payments_f))
keys = [(p["manuscript_id"], p["paragraph_seq"]) for p in payments]
assert len(keys) == len(set(keys)), "台账出现同段重复报支"
for k in [(int(m5), 1), (int(m5), 2)]:
    owners = [p["order_no"] for p in payments if (p["manuscript_id"], p["paragraph_seq"]) == k]
    assert owners == [win["order_no"]], (k, owners, win["order_no"])
print("✅ 并发核准不变量通过：一成一败；冲突段原单号 = 赢家", win["order_no"],
      "；X/Y 各只报支一次；输家整单未入账")
PY

echo
echo "================ 场景 4：重传返回原回执 + 按单号查当时明细 ================"
echo "--- 对已核准的 $NO1 再次提交核准（模拟出纳重复点击/超时重传）---"
curl -s -X POST "$BASE/royalty/orders/$NO1/approve" -o /tmp/roy_ro1_retry.json -w 're-approve RO1 HTTP %{http_code}\n'
"$PY" - <<'PY'
import json
first = json.load(open('/tmp/roy_ro1_approve.json', encoding='utf-8'))
again = json.load(open('/tmp/roy_ro1_retry.json', encoding='utf-8'))
print('首次：status=%s order_no=%s approved_at=%s total=%s' % (
    first['status'], first['order_no'], first['approved_at'], first['total_fen']))
print('重传：status=%s order_no=%s approved_at=%s total=%s' % (
    again['status'], again['order_no'], again['approved_at'], again['total_fen']))
assert again['status'] == 'approved'
assert again['receipt'] == first['receipt'], '原回执内容发生变化'
assert again['approved_at'] == first['approved_at'], '核准时间被改写'
print('✅ 已核准单再次提交返回同一原回执（receipt 与核准时间原样），未重复记账')
PY

echo "--- 开单请求带 idempotency_key 重传两次（网络重试）→ 同一单号 ---"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"重传键稿","paragraphs":[{"seq":1,"text":"重传专用段 W"}],"footnotes":[]}' -o /tmp/roy_m7.json
M7=$(jget /tmp/roy_m7.json id)
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d "{
  \"title\":\"校刊庚期\",\"selections\":[{\"manuscript_id\":$M7,\"paragraph_seq\":1}]}" -o /tmp/roy_i7.json
I7=$(jget /tmp/roy_i7.json id)
curl -s -X POST "$BASE/issues/$I7/issue?issue_no=KH-ROY-2026-07" -o /dev/null -w 'issue G HTTP %{http_code}\n'
cat > /tmp/roy_idem_payload.json <<JSON
{"issue_nos":["KH-ROY-2026-07"],"idempotency_key":"roy-demo-retry-key-001",
 "prices":[{"manuscript_id":$M7,"paragraph_seq":1,"unit_price_fen":666}]}
JSON
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d @/tmp/roy_idem_payload.json -o /tmp/roy_idem1.json -w 'create #1 HTTP %{http_code}\n'
curl -s -X POST "$BASE/royalty/orders" -H 'Content-Type: application/json' -d @/tmp/roy_idem_payload.json -o /tmp/roy_idem2.json -w 'create #2 (重传) HTTP %{http_code}\n'
NO7=$(jget /tmp/roy_idem1.json order_no); NO7B=$(jget /tmp/roy_idem2.json order_no)
echo "两次开单单号：$NO7 / $NO7B"
[ "$NO7" = "$NO7B" ] && echo "✅ 幂等键重传返回同一待付单 $NO7" || { echo "❌ 幂等失败"; exit 1; }

echo "--- 按单号查 $NO1 当时明细（行、归属刊号、金额、回执）---"
curl -s "$BASE/royalty/orders/$NO1" | pp
echo "--- 稿酬单列表 ---"
curl -s "$BASE/royalty/orders" | "$PY" -c "
import json,sys
for o in json.load(sys.stdin):
    print(f\"  {o['order_no']}  {o['status']:<8} 合计 {o['total_fen']:>6} 分\")
"
echo "--- 最终报支台账（SQLite：.data/royalty-demo.db 的 royalty_payments 表）---"
"$PY" -c "
import sqlite3
con = sqlite3.connect('$DB')
n = con.execute('select count(*) from royalty_payments').fetchone()[0]
seg = con.execute('select count(*) from (select manuscript_id,paragraph_seq from royalty_payments group by 1,2)').fetchone()[0]
orders = con.execute('select order_no,status,total_fen from royalty_orders order by id').fetchall()
print('royalty_payments 行数 =', n, '；去重段数 =', seg)
for no, st, total in orders:
    print(f'  {no}  {st:<8} {total:>6} 分')
assert n == seg, '台账段不唯一'
print('✅ SQLite 报支记录完整且同段唯一')
"

echo
echo "================ 稿酬端到端实测全部通过 ================"
