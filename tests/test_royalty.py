"""稿酬 API 测试。

覆盖需求口径：
- 跨刊共用段归入本批最早签发一期、重复选段/同期重复只算一次、脚注不计；
- 开单只核算：归属刊号、单价（整数分）、金额、合计、已报支段及原单号；
- 核准后才写 SQLite 报支台账，同段全表唯一；
- 冲突整单退回（409 + conflicts + 原单号），重开新单扣除冲突段；
- 并发核准只有一单成功，另一单整单退回；同单并发重传返回同一回执；
- 已核准单再次提交返回原回执；可按单号查当时明细；开单幂等键重传。
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from app.models import RoyaltyPayment
from tests.conftest import make_manuscript


# ---------- 辅助 ----------
def add_manuscript(client, title, paragraphs, footnotes=None):
    return make_manuscript(
        client, title, paragraphs, footnotes if footnotes is not None else []
    )["id"]


def issue_from_selections(client, issue_no, title, manuscript_ids, selections):
    """先建稿（已由 add_manuscript 完成），再按 (稿下标, 段 seq) 建合稿单并签发。"""
    payload_selections = [
        {"manuscript_id": manuscript_ids[mi], "paragraph_seq": seq}
        for mi, seq in selections
    ]
    r = client.post("/issues", json={"title": title, "selections": payload_selections})
    assert r.status_code == 201, r.text
    issue_id = r.json()["id"]
    r = client.post(f"/issues/{issue_id}/issue", params={"issue_no": issue_no})
    assert r.status_code == 200, r.text
    return issue_id


def payment_keys(client):
    """直接开测试库会话读台账，断言落库结果。"""
    db = client._testing_session()
    try:
        rows = db.query(RoyaltyPayment).all()
        return {(p.manuscript_id, p.paragraph_seq): p for p in rows}
    finally:
        db.close()


# ---------- 场景 1：跨刊共用 + 最早签发归属 + 只报一次 ----------
def test_cross_issue_shared_segment_attribution_and_once_only(client):
    m1 = add_manuscript(
        client,
        "共享稿",
        [
            {"seq": 1, "text": "同一段原稿登了两期，正文不含脚注引用"},
            {"seq": 2, "text": "甲刊独有段"},
        ],
        footnotes=[{"seq": 7, "text": "脚注7不应计入稿酬"}],
    )
    m2 = add_manuscript(
        client, "乙刊稿", [{"seq": 1, "text": "乙刊独有段"}], footnotes=[]
    )

    # 甲刊先签发；m1 段1 在甲刊选段中故意重复一次（重复选段只算一次）
    issue_from_selections(
        client, "KH-ROY-A", "甲刊", [m1, m2], [(0, 1), (0, 2), (0, 1)]
    )
    # 乙刊后签发，含同一段 m1-1
    issue_from_selections(
        client, "KH-ROY-B", "乙刊", [m1, m2], [(0, 1), (1, 1)]
    )

    r = client.post(
        "/royalty/preview", json={"issue_nos": ["KH-ROY-A", "KH-ROY-B"]}
    )
    assert r.status_code == 200, r.text
    prev = r.json()
    assert prev["payable_count"] == 3 and prev["paid_count"] == 0
    seg = {(s["manuscript_id"], s["paragraph_seq"]): s for s in prev["segments"]}

    shared = seg[(m1, 1)]
    assert shared["attributed_issue_no"] == "KH-ROY-A"  # 本批最早签发
    assert shared["contained_in"] == ["KH-ROY-A", "KH-ROY-B"]
    assert shared["occurrence_count"] == 3  # 甲中 2 次 + 乙中 1 次
    assert seg[(m1, 2)]["attributed_issue_no"] == "KH-ROY-A"
    assert seg[(m2, 1)]["attributed_issue_no"] == "KH-ROY-B"
    # 脚注段（seq=7）绝不出现在稿酬段集合
    assert (m1, 7) not in seg

    # 开待付单：每段整数分单价
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-A", "KH-ROY-B"],
            "prices": [
                {"manuscript_id": m1, "paragraph_seq": 1, "unit_price_fen": 500},
                {"manuscript_id": m1, "paragraph_seq": 2, "unit_price_fen": 300},
                {"manuscript_id": m2, "paragraph_seq": 1, "unit_price_fen": 400},
            ],
        },
    )
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["order_no"] == "ROY-000001"
    assert order["status"] == "pending"
    assert order["total_fen"] == 1200
    amounts = {
        (l["manuscript_id"], l["paragraph_seq"]): l["amount_fen"]
        for l in order["lines"]
    }
    assert amounts == {(m1, 1): 500, (m1, 2): 300, (m2, 1): 400}
    shared_line = next(
        l
        for l in order["lines"]
        if (l["manuscript_id"], l["paragraph_seq"]) == (m1, 1)
    )
    assert shared_line["amount_fen"] == 500  # 只算一次单价，不乘出现次数

    # 开单阶段台账为空（只核算，未记报支）
    assert payment_keys(client) == {}

    # 出纳整批核准
    r = client.post(f"/royalty/orders/{order['order_no']}/approve")
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["status"] == "approved"
    assert approved["receipt"]["order_no"] == "ROY-000001"
    assert approved["receipt"]["total_fen"] == 1200
    assert approved["receipt"]["payment_count"] == 3

    # SQLite 台账：3 条段记录，全部挂原单号，段键唯一
    keys = payment_keys(client)
    assert set(keys) == {(m1, 1), (m1, 2), (m2, 1)}
    assert all(p.order_no == "ROY-000001" for p in keys.values())

    # 同批再核算：全部已报支，另列已报支段 + 原单号
    r = client.post(
        "/royalty/preview", json={"issue_nos": ["KH-ROY-B", "KH-ROY-A"]}
    )  # 故意换顺序，归属仍按签发时间
    prev2 = r.json()
    assert prev2["segments"] == []
    assert prev2["payable_count"] == 0
    paid_map = {
        (p["manuscript_id"], p["paragraph_seq"]): p["original_order_no"]
        for p in prev2["already_paid"]
    }
    assert paid_map[(m1, 1)] == "ROY-000001"
    assert paid_map[(m1, 2)] == "ROY-000001"
    assert paid_map[(m2, 1)] == "ROY-000001"
    # 换提交顺序不影响最早归属
    shared_paid = next(
        p for p in prev2["already_paid"] if (p["manuscript_id"], p["paragraph_seq"]) == (m1, 1)
    )
    assert shared_paid["attributed_issue_no"] == "KH-ROY-A"

    # 全部已报支的批次不能再开单
    r = client.post(
        "/royalty/orders", json={"issue_nos": ["KH-ROY-A"], "prices": []}
    )
    assert r.status_code == 422
    assert "均已核准报支" in r.json()["detail"]["message"]


# ---------- 场景 2：冲突整单退回 → 重开扣除 ----------
def test_conflict_whole_order_rejected_and_reopen_deducts(client):
    m3 = add_manuscript(
        client, "冲突稿", [{"seq": 1, "text": "C 段"}, {"seq": 2, "text": "D 段"}]
    )
    m4 = add_manuscript(client, "独有稿", [{"seq": 1, "text": "E 段"}])
    issue_from_selections(client, "KH-ROY-C", "丙刊", [m3, m4], [(0, 1), (0, 2)])
    issue_from_selections(client, "KH-ROY-D", "丁刊", [m3, m4], [(0, 1), (1, 1)])

    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-C"],
            "prices": [
                {"manuscript_id": m3, "paragraph_seq": 1, "unit_price_fen": 600},
                {"manuscript_id": m3, "paragraph_seq": 2, "unit_price_fen": 200},
            ],
        },
    )
    assert r.status_code == 201, r.text
    no1 = r.json()["order_no"]

    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-C", "KH-ROY-D"],
            "prices": [
                {"manuscript_id": m3, "paragraph_seq": 1, "unit_price_fen": 700},
                {"manuscript_id": m3, "paragraph_seq": 2, "unit_price_fen": 100},
                {"manuscript_id": m4, "paragraph_seq": 1, "unit_price_fen": 900},
            ],
        },
    )
    assert r.status_code == 201, r.text
    no2 = r.json()["order_no"]

    # 先核准 O1
    r = client.post(f"/royalty/orders/{no1}/approve")
    assert r.status_code == 200, r.text

    # O2 核准：C/D 已被 O1 核准 → 整单退回，列出冲突段和原单号
    r = client.post(f"/royalty/orders/{no2}/approve")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert detail["status"] == "rejected"
    conflicts = {
        (c["manuscript_id"], c["paragraph_seq"]): c["original_order_no"]
        for c in detail["conflicts"]
    }
    assert conflicts == {(m3, 1): no1, (m3, 2): no1}

    # 按单号可查退回状态与冲突明细；对 rejected 单再核准仍是 409
    r = client.get(f"/royalty/orders/{no2}")
    assert r.status_code == 200
    assert r.json()["status"] == "rejected"
    assert len(r.json()["conflicts"]) == 2
    r = client.post(f"/royalty/orders/{no2}/approve")
    assert r.status_code == 409

    # 台账只有 O1 的 C/D；O2 整单退回，其独有段 E 也未记账
    keys = payment_keys(client)
    assert set(keys) == {(m3, 1), (m3, 2)}
    assert keys[(m3, 1)].order_no == no1

    # 重开新单：C/D 自动扣除（already_paid 附原单号），只剩 E 待付
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-C", "KH-ROY-D"],
            "prices": [
                {"manuscript_id": m4, "paragraph_seq": 1, "unit_price_fen": 900}
            ],
        },
    )
    assert r.status_code == 201, r.text
    o3 = r.json()
    assert [(l["manuscript_id"], l["paragraph_seq"]) for l in o3["lines"]] == [
        (m4, 1)
    ]
    assert o3["total_fen"] == 900
    already = {
        (p["manuscript_id"], p["paragraph_seq"]): p["original_order_no"]
        for p in o3["already_paid"]
    }
    assert already[(m3, 1)] == no1
    assert already[(m3, 2)] == no1

    r = client.post(f"/royalty/orders/{o3['order_no']}/approve")
    assert r.status_code == 200, r.text

    keys = payment_keys(client)
    assert len(keys) == 3  # C、D 归 O1，E 归 O3
    assert len({(p.manuscript_id, p.paragraph_seq) for p in keys.values()}) == 3
    assert keys[(m4, 1)].order_no == o3["order_no"]


# ---------- 场景 3：并发核准 ----------
def test_concurrent_approval_one_wins_other_rejected(client):
    m5 = add_manuscript(
        client, "并发稿", [{"seq": 1, "text": "X 段"}, {"seq": 2, "text": "Y 段"}]
    )
    m6 = add_manuscript(client, "并发独有稿", [{"seq": 1, "text": "Z 段"}])
    issue_from_selections(client, "KH-ROY-E", "戊刊", [m5, m6], [(0, 1), (0, 2)])
    issue_from_selections(client, "KH-ROY-F", "己刊", [m5, m6], [(0, 1), (1, 1)])

    oa = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-E"],
            "prices": [
                {"manuscript_id": m5, "paragraph_seq": 1, "unit_price_fen": 100},
                {"manuscript_id": m5, "paragraph_seq": 2, "unit_price_fen": 200},
            ],
        },
    ).json()
    ob = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-E", "KH-ROY-F"],
            "prices": [
                {"manuscript_id": m5, "paragraph_seq": 1, "unit_price_fen": 110},
                {"manuscript_id": m5, "paragraph_seq": 2, "unit_price_fen": 210},
                {"manuscript_id": m6, "paragraph_seq": 1, "unit_price_fen": 300},
            ],
        },
    ).json()

    barrier = threading.Barrier(2)
    results: dict[str, tuple[int, dict]] = {}

    def approve(tag: str, no: str) -> None:
        barrier.wait(timeout=10)  # 尽量同时发出核准
        resp = client.post(f"/royalty/orders/{no}/approve")
        results[tag] = (resp.status_code, resp.json())

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_a = pool.submit(approve, "A", oa["order_no"])
        f_b = pool.submit(approve, "B", ob["order_no"])
        f_a.result(timeout=30)
        f_b.result(timeout=30)

    codes = sorted(code for code, _ in results.values())
    assert codes == [200, 409], results
    win_tag = next(tag for tag, (code, _) in results.items() if code == 200)
    lose_tag = next(tag for tag, (code, _) in results.items() if code == 409)
    win_no = oa["order_no"] if win_tag == "A" else ob["order_no"]

    lose_detail = results[lose_tag][1]["detail"]
    conflicts = {
        (c["manuscript_id"], c["paragraph_seq"]): c["original_order_no"]
        for c in lose_detail["conflicts"]
    }
    # 重叠段 X/Y 全部指向赢家单号
    assert set(conflicts) == {(m5, 1), (m5, 2)}
    assert all(orig == win_no for orig in conflicts.values())

    keys = payment_keys(client)
    assert keys[(m5, 1)].order_no == win_no
    assert keys[(m5, 2)].order_no == win_no
    # 输家整单退回：若 B 输，Z 不记账；若 A 输，Z 随赢家 B 记账
    if lose_tag == "B":
        assert (m6, 1) not in keys
    else:
        assert keys[(m6, 1)].order_no == ob["order_no"]
    # 台账段键全局唯一
    db = client._testing_session()
    try:
        total = db.query(RoyaltyPayment).count()
        distinct = db.query(RoyaltyPayment.manuscript_id, RoyaltyPayment.paragraph_seq).distinct().count()
        assert total == distinct
    finally:
        db.close()


def test_concurrent_duplicate_approve_returns_same_receipt(client):
    """同一单并发重传核准：两次都 200 且回执完全一致，台账只一条。"""
    m7 = add_manuscript(client, "重传稿", [{"seq": 1, "text": "W 段"}])
    issue_from_selections(client, "KH-ROY-G", "庚刊", [m7], [(0, 1)])
    order = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-G"],
            "prices": [{"manuscript_id": m7, "paragraph_seq": 1, "unit_price_fen": 50}],
        },
    ).json()
    no = order["order_no"]

    barrier = threading.Barrier(2)
    outcomes: list[tuple[int, dict]] = []

    def call() -> None:
        barrier.wait(timeout=10)
        resp = client.post(f"/royalty/orders/{no}/approve")
        outcomes.append((resp.status_code, resp.json()))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(call), pool.submit(call)]
        for f in futures:
            f.result(timeout=30)

    assert all(code == 200 for code, _ in outcomes), outcomes
    assert outcomes[0][1]["receipt"] == outcomes[1][1]["receipt"]
    assert outcomes[0][1]["approved_at"] == outcomes[1][1]["approved_at"]

    db = client._testing_session()
    try:
        assert db.query(RoyaltyPayment).filter_by(order_no=no).count() == 1
    finally:
        db.close()

    # 串行再次重传：仍是原回执
    r = client.post(f"/royalty/orders/{no}/approve")
    assert r.status_code == 200
    assert r.json()["receipt"] == outcomes[0][1]["receipt"]

    # 按单号查到当时明细
    r = client.get(f"/royalty/orders/{no}")
    assert r.status_code == 200
    assert r.json()["receipt"]["total_fen"] == 50
    assert r.json()["lines"][0]["unit_price_fen"] == 50


# ---------- 场景 4：开单重传幂等 + 查询 + 校验 ----------
def test_create_idempotency_key_replay_and_order_list(client):
    m = add_manuscript(client, "键稿", [{"seq": 1, "text": "K 段"}])
    issue_from_selections(client, "KH-ROY-H", "辛刊", [m], [(0, 1)])
    payload = {
        "issue_nos": ["KH-ROY-H"],
        "idempotency_key": "demo-retry-key-001",
        "prices": [{"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": 88}],
    }
    r1 = client.post("/royalty/orders", json=payload)
    assert r1.status_code == 201, r1.text
    no = r1.json()["order_no"]

    # 网络重传同一开单请求（同 key）→ 同一单号，不新建
    r2 = client.post("/royalty/orders", json=payload)
    assert r2.status_code == 201
    assert r2.json()["order_no"] == no

    r = client.get("/royalty/orders")
    assert r.status_code == 200
    brief = [o for o in r.json() if o["order_no"] == no]
    assert len(brief) == 1 and brief[0]["status"] == "pending"

    assert client.get("/royalty/orders/ROY-999999").status_code == 404
    assert client.post("/royalty/orders/ROY-999999/approve").status_code == 404


def test_royalty_input_validation(client):
    m = add_manuscript(client, "校验稿", [{"seq": 1, "text": "V 段"}])
    issue_from_selections(client, "KH-ROY-I", "壬刊", [m], [(0, 1)])

    # 未知刊号
    r = client.post("/royalty/preview", json={"issue_nos": ["KH-NOPE"]})
    assert r.status_code == 404
    assert "KH-NOPE" in r.json()["detail"]["missing_issue_nos"]

    # 批次内重复刊号去重
    r = client.post(
        "/royalty/preview", json={"issue_nos": ["KH-ROY-I", "KH-ROY-I"]}
    )
    assert r.status_code == 200
    assert r.json()["issue_nos"] == ["KH-ROY-I"]
    assert r.json()["payable_count"] == 1

    # 单价未覆盖待付段
    r = client.post("/royalty/orders", json={"issue_nos": ["KH-ROY-I"], "prices": []})
    assert r.status_code == 422
    assert r.json()["detail"]["missing_prices"] == [
        {"manuscript_id": m, "paragraph_seq": 1}
    ]

    # 单价含批次外段
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-I"],
            "prices": [
                {"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": 10},
                {"manuscript_id": 999, "paragraph_seq": 1, "unit_price_fen": 10},
            ],
        },
    )
    assert r.status_code == 422
    assert r.json()["detail"]["unknown_prices"] == [
        {"manuscript_id": 999, "paragraph_seq": 1}
    ]

    # 同一（稿,段）单价重复
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-I"],
            "prices": [
                {"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": 10},
                {"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": 20},
            ],
        },
    )
    assert r.status_code == 422

    # 负数 / 非整数分
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-I"],
            "prices": [
                {"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": -1}
            ],
        },
    )
    assert r.status_code == 422
    r = client.post(
        "/royalty/orders",
        json={
            "issue_nos": ["KH-ROY-I"],
            "prices": [
                {"manuscript_id": m, "paragraph_seq": 1, "unit_price_fen": "十元"}
            ],
        },
    )
    assert r.status_code == 422

    # 空刊号批次
    assert client.post("/royalty/preview", json={"issue_nos": []}).status_code == 422
