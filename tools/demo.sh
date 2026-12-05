#!/usr/bin/env bash
# 端到端实测：跨稿同号、循环引用、排稿中补注；外加缺注链、重排、签发快照。
set -euo pipefail
BASE=${BASE:-http://127.0.0.1:8000}
pp() { python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin), ensure_ascii=False, indent=2))"; }

echo "================ 场景 A：跨稿同号 + 正常 DFS 编号 ================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"甲稿","paragraphs":[{"seq":1,"text":"甲稿正文，本稿注[1]，跨稿引乙稿[#2-1]"}],
  "footnotes":[{"seq":1,"text":"甲注1"},{"seq":2,"text":"甲注2（正文未直接引，由注1引出）"}]}' | pp
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"乙稿","paragraphs":[{"seq":1,"text":"乙稿正文[1]"}],
  "footnotes":[{"seq":1,"text":"乙注1，和甲稿注1同号但必须分得开"}]}' | pp
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d '{
  "title":"第一期","selections":[
    {"manuscript_id":1,"paragraph_seq":1},
    {"manuscript_id":2,"paragraph_seq":1}]}' | pp

echo "================ 场景 B：循环引用（甲1↔乙1），不得死循环 ================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"循环稿甲","paragraphs":[{"seq":1,"text":"循环正文[1]"}],
  "footnotes":[{"seq":1,"text":"环甲1，另见[#4-1]"}]}' | pp
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"循环稿乙","paragraphs":[{"seq":1,"text":"乙段[1]"}],
  "footnotes":[{"seq":1,"text":"环乙1，回到[#3-1]"}]}' | pp
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d '{
  "title":"循环试刊","selections":[
    {"manuscript_id":3,"paragraph_seq":1},
    {"manuscript_id":4,"paragraph_seq":1}]}' | pp

echo "================ 场景 C：缺注 → 引用链 → 排稿中补注 → 重排 → 签发 ================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"缺注链-起","paragraphs":[{"seq":1,"text":"起头[#6-1]"}],"footnotes":[]}' | pp
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"缺注链-中转","paragraphs":[],
  "footnotes":[{"seq":1,"text":"中转注1，再引一个不存在的[#6-9]"}]}' | pp
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d '{
  "title":"待补注刊","selections":[{"manuscript_id":5,"paragraph_seq":1}]}' | pp

echo "--- 尝试签发（应 422 被拒）---"
curl -s -o /tmp/issue_resp.json -w "HTTP %{http_code}\n" -X POST "$BASE/issues/3/issue"
cat /tmp/issue_resp.json | pp

echo "--- 退回本单（应成功，已签发稿不受影响）---"
curl -s -X POST "$BASE/issues/3/return" | pp

echo "--- 新建一单，排稿期间补齐缺注，再 recompile ---"
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d '{
  "title":"补注后重排刊","selections":[{"manuscript_id":5,"paragraph_seq":1}]}' | pp
curl -s -X PUT "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "id":6,"title":"缺注链-中转（已补齐）","paragraphs":[],
  "footnotes":[
    {"seq":1,"text":"中转注1，再引[#6-9]"},
    {"seq":9,"text":"后补的9号注"}]}' | pp
curl -s -X POST "$BASE/issues/4/recompile" | pp

echo "--- 签发并凭刊号查询固化快照 ---"
curl -s -X POST "$BASE/issues/4/issue?issue_no=KH-2026-DEMO" | pp
curl -s "$BASE/issued/KH-2026-DEMO" | pp

echo "--- 签发后再改原稿，快照不变 ---"
curl -s -X PUT "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "id":6,"title":"缺注链-中转（签发后又改）","paragraphs":[],
  "footnotes":[
    {"seq":1,"text":"中转注1，文字已被篡改"},
    {"seq":9,"text":"后补的9号注，也被改了"}]}' > /dev/null
curl -s "$BASE/issued/KH-2026-DEMO" | pp

echo "================ 场景 D：stale 标记（原稿照改后提示重排）================"
curl -s -X POST "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "title":"stale稿","paragraphs":[{"seq":1,"text":"原文[1]"}],
  "footnotes":[{"seq":1,"text":"原注"}]}' | pp
curl -s -X POST "$BASE/issues" -H 'Content-Type: application/json' -d '{
  "title":"stale刊","selections":[{"manuscript_id":7,"paragraph_seq":1}]}' > /dev/null
curl -s -X PUT "$BASE/manuscripts" -H 'Content-Type: application/json' -d '{
  "id":7,"title":"stale稿（改）","paragraphs":[{"seq":1,"text":"原文[1]"}],
  "footnotes":[{"seq":1,"text":"原注被改"}]}' > /dev/null
curl -s "$BASE/issues/5" | pp
