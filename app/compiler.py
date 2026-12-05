"""合稿核心：引用解析、脚注统一编号、缺注链、内容指纹。

编号规则（按需求）：
1. 按选段顺序读正文；
2. 新遇到的脚注从 1 起连续编号——先给当前脚注编号，再顺着该脚注里的引用
   继续往下排（深度优先）；
3. 已编号的脚注再被引用时，只写回指（同一个合刊注号），不重复编号；
4. 引用的脚注不存在即“缺注”，记录从选段一路追到缺注的引用链，本次合稿失败退回；
5. 循环引用靠“已编号只回指”自然终止，不会死循环。

引用写法：
  [#稿号-注号] 跨稿引用，如 [#2-3]
  [注号]       本稿引用，如 [4]（等价于 [#当前稿号-4]）
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Manuscript

REF_RE = re.compile(r"\[#(?P<mid>\d+)-(?P<fno>\d+)\]|\[(?P<local>\d+)\]")
MISSING_PLACEHOLDER = "[缺注{marker}]"


# ---------- 引用解析 ----------
def parse_refs(text: str, current_manuscript_id: int):
    """产出 (目标稿号, 目标注号, 原始标记) 序列。"""
    for m in REF_RE.finditer(text):
        if m.group("mid") is not None:
            yield int(m.group("mid")), int(m.group("fno")), m.group(0)
        else:
            yield current_manuscript_id, int(m.group("local")), m.group(0)


def render_text(text: str, current_manuscript_id: int, mapping: dict, missing: set):
    """把文本中的引用标记替换为合刊注号；缺注替换为占位标记。"""

    def _sub(m: re.Match) -> str:
        if m.group("mid") is not None:
            mid, fno = int(m.group("mid")), int(m.group("fno"))
        else:
            mid, fno = current_manuscript_id, int(m.group("local"))
        n = mapping.get((mid, fno))
        if n is not None:
            return f"[{n}]"
        missing.add((mid, fno))
        return MISSING_PLACEHOLDER.format(marker=m.group(0))

    return REF_RE.sub(_sub, text)


# ---------- 数据结构 ----------
@dataclass
class CompileResult:
    ok: bool
    body: list[dict] = field(default_factory=list)
    footnotes: list[dict] = field(default_factory=list)
    footnote_mapping: list[dict] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)
    fingerprint: str = ""
    sources: dict = field(default_factory=dict)


def _footnote_index(ms: Manuscript) -> dict[int, str]:
    return {int(fn["seq"]): fn["text"] for fn in (ms.footnotes or [])}


def _paragraph_index(ms: Manuscript) -> dict[int, str]:
    return {int(p["seq"]): p["text"] for p in (ms.paragraphs or [])}


def fingerprint(selections: list[dict], manuscripts: dict[int, Manuscript]) -> str:
    """选段 + 所涉原稿当前内容的指纹；任一处改动都会变化。"""
    payload = {
        "selections": [[s["manuscript_id"], s["paragraph_seq"]] for s in selections],
        "manuscripts": {
            str(ms.id): {
                "title": ms.title,
                "revision": ms.revision,
                "paragraphs": sorted(
                    ([int(p["seq"]), p["text"]] for p in (ms.paragraphs or [])),
                    key=lambda x: x[0],
                ),
                "footnotes": sorted(
                    ([int(f["seq"]), f["text"]] for f in (ms.footnotes or [])),
                    key=lambda x: x[0],
                ),
            }
            for ms in manuscripts.values()
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def compile_issue(db: Session, selections: list[dict]) -> CompileResult:
    """按选段执行一次合稿（纯计算，不落库）。"""
    # 1. 载入全部原稿：选段可能跨稿引用未直接入选的原稿（如 [#2-1]）
    manuscripts: dict[int, Manuscript] = {
        ms.id: ms for ms in db.scalars(select(Manuscript)).all()
    }
    fn_text: dict[int, dict[int, str]] = {
        mid: _footnote_index(ms) for mid, ms in manuscripts.items()
    }
    para_text: dict[int, dict[int, str]] = {
        mid: _paragraph_index(ms) for mid, ms in manuscripts.items()
    }

    mapping: dict[tuple[int, int], int] = {}
    order: list[tuple[int, int]] = []
    missing: list[dict] = []
    seen_missing: set[str] = set()
    touched_ids: set[int] = set()  # 选段 + 顺引用链实际触及的原稿

    def record_missing(mid: int, fno: int, marker: str, chain: list[dict]) -> None:
        item = {
            "missing_ref": {"manuscript_id": mid, "footnote_seq": fno},
            "marker": marker,
            "chain": chain,
        }
        dedup_key = json.dumps(item, ensure_ascii=False, sort_keys=True)
        if dedup_key not in seen_missing:
            seen_missing.add(dedup_key)
            missing.append(item)

    def register(mid: int, fno: int, marker: str, chain: list[dict]) -> int | None:
        """登记 (稿号,注号)：已编号→回指；缺注→记链；新注→先编号再顺注内引用下排。"""
        key = (mid, fno)
        if key in mapping:
            return mapping[key]  # 已编号，只回指（循环引用在此终止）
        touched_ids.add(mid)
        if mid not in fn_text or fno not in fn_text[mid]:
            record_missing(mid, fno, marker, chain)
            return None
        # 先编号
        n = len(order) + 1
        mapping[key] = n
        order.append(key)
        # 再顺着注里的引用往下排
        child_chain = chain + [
            {
                "type": "footnote",
                "manuscript_id": mid,
                "footnote_seq": fno,
                "issue_footnote_no": n,
            }
        ]
        for rmid, rfno, rmarker in parse_refs(fn_text[mid][fno], mid):
            register(rmid, rfno, rmarker, child_chain)
        return n

    # 2. 按选段顺序扫正文
    for idx, sel in enumerate(selections, start=1):
        mid, pseq = sel["manuscript_id"], sel["paragraph_seq"]
        touched_ids.add(mid)
        chain = [
            {
                "type": "selection",
                "selection_index": idx,
                "manuscript_id": mid,
                "paragraph_seq": pseq,
            }
        ]
        text = para_text.get(mid, {}).get(pseq, "")
        for rmid, rfno, marker in parse_refs(text, mid):
            register(rmid, rfno, marker, chain)

    # 指纹与来源快照覆盖所有被选段/引用链触及的原稿
    fp_manuscripts = {mid: manuscripts[mid] for mid in sorted(touched_ids) if mid in manuscripts}
    result = CompileResult(
        ok=not missing,
        missing=missing,
        fingerprint=fingerprint(selections, fp_manuscripts),
        sources={
            str(mid): {"revision": ms.revision, "title": ms.title}
            for mid, ms in fp_manuscripts.items()
        },
    )
    if missing:
        return result

    # 3. 成功：渲染正文与脚注，全部标记都能在 mapping 中找到注号
    for idx, sel in enumerate(selections, start=1):
        mid, pseq = sel["manuscript_id"], sel["paragraph_seq"]
        rendered = render_text(para_text[mid][pseq], mid, mapping, set())
        result.body.append(
            {
                "order": idx,
                "manuscript_id": mid,
                "paragraph_seq": pseq,
                "text": rendered,
            }
        )

    for n, (mid, fno) in enumerate(order, start=1):
        rendered = render_text(fn_text[mid][fno], mid, mapping, set())
        result.footnotes.append(
            {
                "issue_footnote_no": n,
                "manuscript_id": mid,
                "footnote_seq": fno,
                "text": rendered,
            }
        )
        result.footnote_mapping.append(
            {
                "issue_footnote_no": n,
                "manuscript_id": mid,
                "footnote_seq": fno,
            }
        )
    return result


def stale_reasons(
    selections: list[dict],
    sources: dict,
    manuscripts: dict[int, Manuscript],
) -> list[str]:
    """对照上次合稿时的快照，给出可读的过期原因。"""
    reasons: list[str] = []
    current_ids = {s["manuscript_id"] for s in selections}
    snapshot_ids = {int(k) for k in sources.keys()}
    if current_ids != snapshot_ids:
        reasons.append("选段涉及的原稿范围已变化")
    for mid in sorted(current_ids & snapshot_ids):
        old_rev = sources.get(str(mid), {}).get("revision")
        new_rev = manuscripts[mid].revision if mid in manuscripts else None
        if old_rev != new_rev:
            reasons.append(f"原稿 {mid} 已修改（revision {old_rev}→{new_rev}），需按最新原稿重排")
    return reasons
