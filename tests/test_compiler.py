"""合稿编号规则的单元测试：DFS 编号、回指、循环、跨稿同号。"""
from __future__ import annotations

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import compiler
from app.database import Base
from app.models import Manuscript


def _session_and_ms(specs: list[dict]):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    db = Session()
    for spec in specs:
        db.add(
            Manuscript(
                title=spec.get("title", ""),
                paragraphs=spec["paragraphs"],
                footnotes=spec["footnotes"],
            )
        )
    db.commit()
    return db


def test_dfs_numbering_order():
    """先编号再顺注内引用下排：fn1→1，其引用的 fn2→2，然后 fn3→3、fn4→4。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [{"seq": 1, "text": "正文[1][3]"}],
                "footnotes": [
                    {"seq": 1, "text": "注1，转[2]"},
                    {"seq": 2, "text": "注2"},
                    {"seq": 3, "text": "注3，转[4]"},
                    {"seq": 4, "text": "注4"},
                ],
            }
        ]
    )
    result = compiler.compile_issue(db, [{"manuscript_id": 1, "paragraph_seq": 1}])
    assert result.ok
    assert [f["footnote_seq"] for f in result.footnotes] == [1, 2, 3, 4]
    assert result.body[0]["text"] == "正文[1][3]"
    assert result.footnotes[0]["text"] == "注1，转[2]"
    assert result.footnotes[2]["text"] == "注3，转[4]"


def test_cross_manuscript_same_footnote_number():
    """跨稿同号：两稿都有 1 号注，合刊中必须得到不同的连续注号。"""
    db = _session_and_ms(
        [
            {
                "title": "甲稿",
                "paragraphs": [{"seq": 1, "text": "甲文[1]"}],
                "footnotes": [{"seq": 1, "text": "甲稿注1"}],
            },
            {
                "title": "乙稿",
                "paragraphs": [{"seq": 1, "text": "乙文[1]"}],
                "footnotes": [{"seq": 1, "text": "乙稿注1"}],
            },
        ]
    )
    result = compiler.compile_issue(
        db,
        [
            {"manuscript_id": 1, "paragraph_seq": 1},
            {"manuscript_id": 2, "paragraph_seq": 1},
        ],
    )
    assert result.ok
    assert result.footnote_mapping == [
        {"issue_footnote_no": 1, "manuscript_id": 1, "footnote_seq": 1},
        {"issue_footnote_no": 2, "manuscript_id": 2, "footnote_seq": 1},
    ]
    assert result.body[0]["text"] == "甲文[1]"
    assert result.body[1]["text"] == "乙文[2]"
    assert result.footnotes[0]["text"] == "甲稿注1"
    assert result.footnotes[1]["text"] == "乙稿注1"


def test_cyclic_reference_terminates():
    """循环引用：1 注引 2 注、2 注引 1 注，靠已编号回指终止，不死循环。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [{"seq": 1, "text": "正文[1]"}],
                "footnotes": [
                    {"seq": 1, "text": "注1，另见[#1-2]"},
                    {"seq": 2, "text": "注2，回到[#1-1]"},
                ],
            }
        ]
    )
    result = compiler.compile_issue(db, [{"manuscript_id": 1, "paragraph_seq": 1}])
    assert result.ok
    assert len(result.footnotes) == 2
    assert result.footnotes[0]["text"] == "注1，另见[2]"
    assert result.footnotes[1]["text"] == "注2，回到[1]"


def test_back_reference_no_duplicate():
    """已编号的脚注再次被引用：只回指，不重复出现在脚注表。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [
                    {"seq": 1, "text": "第一段[1]"},
                    {"seq": 2, "text": "第二段[1]"},
                ],
                "footnotes": [{"seq": 1, "text": "唯一的注"}],
            }
        ]
    )
    result = compiler.compile_issue(
        db,
        [
            {"manuscript_id": 1, "paragraph_seq": 1},
            {"manuscript_id": 1, "paragraph_seq": 2},
        ],
    )
    assert result.ok
    assert len(result.footnotes) == 1
    assert result.body[0]["text"] == "第一段[1]"
    assert result.body[1]["text"] == "第二段[1]"


def test_missing_footnote_chain():
    """缺注：返回从选段一路追到缺注的完整引用链（含中间脚注）。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [{"seq": 1, "text": "起头[#2-1]"}],
                "footnotes": [],
            },
            {
                "paragraphs": [],
                "footnotes": [{"seq": 1, "text": "乙注1，再引[#2-9]"}],
            },
        ]
    )
    result = compiler.compile_issue(db, [{"manuscript_id": 1, "paragraph_seq": 1}])
    assert not result.ok
    assert len(result.missing) == 1
    item = result.missing[0]
    assert item["missing_ref"] == {"manuscript_id": 2, "footnote_seq": 9}
    types = [(c["type"], c.get("manuscript_id"), c.get("footnote_seq")) for c in item["chain"]]
    assert types == [
        ("selection", 1, None),
        ("footnote", 2, 1),
    ]
    assert item["chain"][0]["selection_index"] == 1


def test_missing_ref_from_body_directly():
    """正文直接引用不存在的注：链只有选段一层。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [{"seq": 1, "text": "直接缺[#3-5]"}],
                "footnotes": [],
            }
        ]
    )
    result = compiler.compile_issue(db, [{"manuscript_id": 1, "paragraph_seq": 1}])
    assert not result.ok
    assert result.missing[0]["missing_ref"] == {"manuscript_id": 3, "footnote_seq": 5}
    assert len(result.missing[0]["chain"]) == 1
    assert result.missing[0]["chain"][0]["type"] == "selection"


def test_fingerprint_changes_on_edit():
    """原稿照改后指纹变化，用于 stale 判断。"""
    db = _session_and_ms(
        [
            {
                "paragraphs": [{"seq": 1, "text": "原文[1]"}],
                "footnotes": [{"seq": 1, "text": "原注"}],
            }
        ]
    )
    selections = [{"manuscript_id": 1, "paragraph_seq": 1}]
    fp1 = compiler.compile_issue(db, selections).fingerprint
    ms = db.get(Manuscript, 1)
    ms.footnotes = [{"seq": 1, "text": "改过的注"}]
    db.commit()
    fp2 = compiler.compile_issue(db, selections).fingerprint
    assert fp1 != fp2
