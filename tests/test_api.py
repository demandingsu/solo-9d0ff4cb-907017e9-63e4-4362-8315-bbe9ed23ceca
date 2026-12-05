"""端到端 API 测试：排稿、补注重排、签发、退回、快照、stale。"""
from __future__ import annotations

from tests.conftest import make_manuscript


def test_full_flow_issue_and_snapshot(client):
    """完整流程：建稿→排稿→签发→刊号查询→改原稿不影响快照。"""
    make_manuscript(
        client, "甲稿",
        paragraphs=[{"seq": 1, "text": "甲文[1]"}, {"seq": 2, "text": "甲第二段"}],
        footnotes=[{"seq": 1, "text": "甲注1"}],
    )
    make_manuscript(
        client, "乙稿",
        paragraphs=[{"seq": 1, "text": "乙文[#2-1]"}],
        footnotes=[{"seq": 1, "text": "乙注1"}],
    )
    r = client.post(
        "/issues",
        json={
            "title": "第一期",
            "selections": [
                {"manuscript_id": 1, "paragraph_seq": 1},
                {"manuscript_id": 2, "paragraph_seq": 1},
                {"manuscript_id": 1, "paragraph_seq": 2},
            ],
        },
    )
    assert r.status_code == 201
    issue = r.json()
    assert issue["status"] == "draft"
    assert [b["text"] for b in issue["preview"]["body"]] == [
        "甲文[1]",
        "乙文[2]",
        "甲第二段",
    ]
    assert [f["text"] for f in issue["preview"]["footnotes"]] == ["甲注1", "乙注1"]
    issue_id = issue["id"]

    # 签发
    r = client.post(f"/issues/{issue_id}/issue", params={"issue_no": "KH-2026-01"})
    assert r.status_code == 200, r.text
    issued = r.json()
    assert issued["status"] == "issued"
    assert issued["issue_no"] == "KH-2026-01"

    # 凭刊号查签发时的正文和脚注
    r = client.get("/issued/KH-2026-01")
    assert r.status_code == 200
    snap = r.json()["snapshot"]
    assert [b["text"] for b in snap["body"]][:2] == ["甲文[1]", "乙文[2]"]
    assert [f["text"] for f in snap["footnotes"]] == ["甲注1", "乙注1"]

    # 已签发后原稿照改，快照不变
    client.post(
        "/manuscripts",
        json={
            "id": 1,
            "title": "甲稿",
            "paragraphs": [{"seq": 1, "text": "甲文被改[1]"}, {"seq": 2, "text": "甲第二段"}],
            "footnotes": [{"seq": 1, "text": "甲注1也改了"}],
        },
    )
    r = client.get("/issued/KH-2026-01")
    snap2 = r.json()["snapshot"]
    assert snap2 == snap

    # 已签发稿只读
    r = client.patch(f"/issues/{issue_id}", json={"title": "x"})
    assert r.status_code == 409
    r = client.post(f"/issues/{issue_id}/return")
    assert r.status_code == 409


def test_missing_then_supplement_during_compilation(client):
    """排稿中补注：先缺注退回失败，补齐后重排成功，再签发。"""
    make_manuscript(
        client, "甲稿",
        paragraphs=[{"seq": 1, "text": "正文[#2-1]"}],
        footnotes=[],
    )
    # 乙稿先只建一个不相关的注，缺 1 号
    make_manuscript(
        client, "乙稿",
        paragraphs=[],
        footnotes=[{"seq": 2, "text": "乙注2"}],
    )
    r = client.post(
        "/issues",
        json={"title": "试刊", "selections": [{"manuscript_id": 1, "paragraph_seq": 1}]},
    )
    assert r.status_code == 201
    issue = r.json()
    assert issue["preview"] is None
    assert issue["last_error"]["missing"][0]["missing_ref"] == {
        "manuscript_id": 2,
        "footnote_seq": 1,
    }
    issue_id = issue["id"]

    # 签发应被拒
    r = client.post(f"/issues/{issue_id}/issue")
    assert r.status_code == 422
    assert r.json()["detail"]["missing"][0]["missing_ref"]["footnote_seq"] == 1

    # 退回
    r = client.post(f"/issues/{issue_id}/return")
    assert r.status_code == 200
    assert r.json()["status"] == "returned"
    # 已退回不可再改
    r = client.post(f"/issues/{issue_id}/recompile")
    assert r.status_code == 409

    # 另建一单，排稿期间把缺注补上（原稿照改）
    r = client.post(
        "/issues",
        json={"title": "试刊二", "selections": [{"manuscript_id": 1, "paragraph_seq": 1}]},
    )
    issue2 = r.json()
    assert issue2["preview"] is None
    iid2 = issue2["id"]

    client.post(
        "/manuscripts",
        json={
            "id": 2,
            "title": "乙稿",
            "paragraphs": [],
            "footnotes": [
                {"seq": 2, "text": "乙注2"},
                {"seq": 1, "text": "乙注1，补齐了"},
            ],
        },
    )
    # 补注后重排
    r = client.post(f"/issues/{iid2}/recompile")
    assert r.status_code == 200
    fixed = r.json()
    assert fixed["preview"] is not None
    assert fixed["preview"]["footnotes"][0]["text"] == "乙注1，补齐了"
    assert fixed["preview"]["body"][0]["text"] == "正文[1]"
    assert fixed["last_error"] is None

    r = client.post(f"/issues/{iid2}/issue")
    assert r.status_code == 200
    assert r.json()["status"] == "issued"


def test_stale_flag_after_manuscript_edit(client):
    """原稿照改后未重排前 stale=true，重排后消失。"""
    make_manuscript(
        client, "甲稿",
        paragraphs=[{"seq": 1, "text": "原文[1]"}],
        footnotes=[{"seq": 1, "text": "原注"}],
    )
    r = client.post(
        "/issues",
        json={"selections": [{"manuscript_id": 1, "paragraph_seq": 1}]},
    )
    iid = r.json()["id"]
    assert r.json()["stale"] is False

    # 改脚注
    client.post(
        "/manuscripts",
        json={
            "id": 1,
            "title": "甲稿",
            "paragraphs": [{"seq": 1, "text": "原文[1]"}],
            "footnotes": [{"seq": 1, "text": "改过的注"}],
        },
    )
    r = client.get(f"/issues/{iid}")
    assert r.json()["stale"] is True
    assert any("原稿 1" in reason for reason in r.json()["stale_reasons"])

    # 重排后 stale 清除，且 preview 用最新内容
    r = client.post(f"/issues/{iid}/recompile")
    body = r.json()
    assert body["stale"] is False
    assert body["preview"]["footnotes"][0]["text"] == "改过的注"


def test_cross_same_number_and_cycle_via_api(client):
    """API 层面验证跨稿同号与循环引用。"""
    make_manuscript(
        client, "甲",
        paragraphs=[{"seq": 1, "text": "甲[1]"}],
        footnotes=[
            {"seq": 1, "text": "甲1 引乙[#2-1]"},
        ],
    )
    make_manuscript(
        client, "乙",
        paragraphs=[{"seq": 1, "text": "乙[1]"}],
        footnotes=[
            {"seq": 1, "text": "乙1 回引甲[#1-1]"},  # 循环：甲1↔乙1
        ],
    )
    r = client.post(
        "/issues",
        json={
            "selections": [
                {"manuscript_id": 1, "paragraph_seq": 1},
                {"manuscript_id": 2, "paragraph_seq": 1},
            ]
        },
    )
    issue = r.json()
    assert issue["preview"] is not None
    # 甲1→合刊1，其引用的乙1→合刊2；第二段的乙1已编号，回指[2]
    assert [b["text"] for b in issue["preview"]["body"]] == ["甲[1]", "乙[2]"]
    assert [f["text"] for f in issue["preview"]["footnotes"]] == [
        "甲1 引乙[2]",
        "乙1 回引甲[1]",
    ]


def test_selection_validation_errors(client):
    """选段指向不存在的原稿/段落 → 422；重复段落编号 → 422。"""
    r = client.post(
        "/issues",
        json={"selections": [{"manuscript_id": 99, "paragraph_seq": 1}]},
    )
    assert r.status_code == 422

    make_manuscript(client, "甲", paragraphs=[{"seq": 1, "text": "x"}], footnotes=[])
    r = client.post(
        "/issues",
        json={"selections": [{"manuscript_id": 1, "paragraph_seq": 7}]},
    )
    assert r.status_code == 422

    r = client.post(
        "/manuscripts",
        json={
            "paragraphs": [
                {"seq": 1, "text": "a"},
                {"seq": 1, "text": "b"},
            ],
            "footnotes": [],
        },
    )
    assert r.status_code == 422


def test_local_and_cross_ref_equivalence(client):
    """本稿 [n] 与 [#本稿号-n] 等价。"""
    make_manuscript(
        client, "甲",
        paragraphs=[
            {"seq": 1, "text": "本稿写法[1]"},
            {"seq": 2, "text": "跨稿写法[#1-1]"},
        ],
        footnotes=[{"seq": 1, "text": "同一个注"}],
    )
    r = client.post(
        "/issues",
        json={
            "selections": [
                {"manuscript_id": 1, "paragraph_seq": 1},
                {"manuscript_id": 1, "paragraph_seq": 2},
            ]
        },
    )
    issue = r.json()
    assert [b["text"] for b in issue["preview"]["body"]] == ["本稿写法[1]", "跨稿写法[1]"]
    assert len(issue["preview"]["footnotes"]) == 1
