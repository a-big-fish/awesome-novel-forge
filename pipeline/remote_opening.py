"""共享书桌开书草稿、人工改版和可独立恢复的书目录元数据。"""

import copy
import json
import os
import re
import tempfile
from pathlib import Path

from .errors import ConflictError, ValidationError
from .proposals import validate_proposal_draft
from .remote_access import checked_bytes, require
from .store import canonical_json, new_id, now, payload_digest

FORMAT = "penzhen.opening.v1"
EDITABLE = re.compile(
    r"idea_summary|protagonist|core_conflict|world_rules|opening_hook|"
    r"style\.(?:tone|pov|pacing|chapter_hooks|prose_notes)|"
    r"(?:assumptions|content_boundaries|title_candidates)\.\d{1,2}|"
    r"directions\.\d\.(?:name|genre|audience|hook|why_it_fits|risks)"
)


def edit_field(jobs, previous, field, value, key):
    """以服务端最新完整版本为底稿，只替换一个明确可编辑的字段。"""
    if not EDITABLE.fullmatch(field) or not value.strip():
        raise ValidationError("修改字段或内容无效")
    payload = copy.deepcopy(previous["payload"])
    target = payload["draft"]
    parts = field.split(".")
    try:
        for part in parts[:-1]:
            target = target[int(part) if part.isdigit() else part]
        target[int(parts[-1]) if parts[-1].isdigit() else parts[-1]] = value.strip()
    except (IndexError, KeyError) as exc:
        raise ValidationError("找不到对应的提案段落") from exc
    validate_proposal_draft(payload["draft"])
    identifier, stamp = new_id("proposal"), now()
    with jobs.store.transaction(immediate=True) as db:
        changed = db.execute(
            "UPDATE proposals SET status='superseded' WHERE id=? AND status IN ('draft','confirmed') "
            "AND id=(SELECT id FROM proposals WHERE book_id=? ORDER BY version DESC LIMIT 1)",
            (previous["id"], previous["book_id"]),
        )
        if changed.rowcount != 1:
            raise ConflictError("原提案已经变化")
        db.execute(
            "INSERT INTO proposals(id,book_id,version,status,parent_id,market_intel_ref_json,payload_json,"
            "digest,created_at,request_id,input_json) VALUES(?,?,?,'draft',?,'null',?,?,?,?,?)",
            (
                identifier,
                previous["book_id"],
                previous["version"] + 1,
                previous["id"],
                canonical_json(payload),
                payload_digest(payload),
                stamp,
                key,
                canonical_json({"edited_field": field}),
            ),
        )
        db.execute(
            "INSERT INTO events(book_id,kind,aggregate_type,aggregate_id,actor,payload_json,created_at) "
            "VALUES(?,'proposal.edited','proposal',?,'guest',?,?)",
            (previous["book_id"], identifier, canonical_json({"field": field}), stamp),
        )
    return jobs.proposals.get(identifier)


def read_opening(store, book_id, proposal):
    with store.transaction() as db:
        row = db.execute("SELECT draft,updated FROM guest_opening WHERE book_id=?", (book_id,)).fetchone()
    draft = json.loads(row[0]) if row else {}
    if draft and draft["proposal_id"] == (proposal["id"] if proposal else ""):
        return {**draft, "updated": row[1]}
    payload = proposal["payload"] if proposal else {}
    return {
        "idea": payload.get("idea", ""),
        "answers": payload.get("answers", []),
        "instruction": "",
        "proposal_id": proposal["id"] if proposal else "",
    }


def save_opening(jobs, book, proposal, data):
    if data["proposal_id"] != (proposal["id"] if proposal else ""):
        raise ConflictError("提案已更新")
    if len(data["idea"]) > 20000 or len(data["instruction"]) > 4000:
        raise ValidationError("创作想法或修改意见过长")
    if proposal and data["idea"] != proposal["payload"]["idea"]:
        raise ConflictError("原始创作想法已固定")
    questions = {q["id"] for q in proposal["payload"]["draft"]["questions"]} if proposal else set()
    for item in data["answers"]:
        if (
            not isinstance(item, dict)
            or set(item) != {"question_id", "answer"}
            or item["question_id"] not in questions
            or not isinstance(item["answer"], str)
            or len(item["answer"]) > 600
        ):
            raise ValidationError("草稿回答无效")
        questions.remove(item["question_id"])
    stamp = now()
    with jobs.store.transaction(immediate=True) as db:
        db.execute(
            "INSERT INTO guest_opening(book_id,draft,updated) VALUES(?,?,?) "
            "ON CONFLICT(book_id) DO UPDATE SET draft=excluded.draft,updated=excluded.updated",
            (book["id"], canonical_json(data), stamp),
        )
    sync_opening(jobs, book, proposal)
    return {"updated": stamp}


def sync_opening(jobs, book, proposal):
    """SQLite 为准。书目录文件不参与稿件摘要、ZIP 或用户文档接口。"""
    directory = jobs.policy.ensure_existing_book(book["directory"])
    target = directory / "开书信息.json"
    draft = read_opening(jobs.store, book["id"], proposal)
    info = {
        "format": FORMAT,
        "book_id": book["id"],
        "title": book["title"],
        "created_at": book["created_at"],
        "idea": draft["idea"],
        "editing": draft,
        "proposal": None,
    }
    if proposal:
        info["proposal"] = {
            key: proposal[key] for key in ("id", "version", "parent_id", "status", "created_at", "confirmed_at")
        }
        info["proposal"].update(
            {
                k: proposal["payload"][k]
                for k in ("draft", "answers", "revision_history")
                if k in proposal["payload"]
            }
        )
    raw = (json.dumps(info, ensure_ascii=False, indent=2) + "\n").encode()
    if os.path.lexists(target):
        current = checked_bytes(target, 32 * 1024 * 1024)
        if current == raw:
            return
        old = json.loads(current)
        require(old.get("format") == FORMAT and old.get("book_id") == book["id"])
    with tempfile.NamedTemporaryFile(dir=directory, prefix=".opening-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
