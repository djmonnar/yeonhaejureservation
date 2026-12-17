"""One short-lived, sender-bound expense preview for the paired restaurant.

The draft is private to the Admin SDK. Only the one-time button for the exact
preview may write to expenses. Never use a generic "save last draft" command.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
import re
import secrets
import unicodedata
from uuid import uuid4

if __package__:
    from .expense_text import looks_like_payroll, parse_expenses
else:
    from expense_text import looks_like_payroll, parse_expenses

_PREFIX = re.compile(r"^지출(?:등록|저장|취소)?(?=[:：\s]|$)")
_ACTION = re.compile(r"지출\s*(저장|취소)\s+([0-9a-f]{16})")
EXPIRED = "유효한 지출 확인 요청이 없어요. 내용을 다시 보내고 새 답장의 저장 버튼을 눌러 주세요."
LIMIT = timedelta(minutes=10)


def looks_like_expense(text):
    return isinstance(text, str) and (bool(_PREFIX.match(text.strip())) or looks_like_payroll(text))


def _note(text, quick=None):
    template = {"outputs": [{"simpleText": {"text": text}}]}
    if quick:
        template["quickReplies"] = quick
    return {"version": "2.0", "template": template}


def _saved(month, count=None):
    title = "이미 등록한 지출이에요." if count is None else f"지출 {count}건을 등록했어요."
    return {"version": "2.0", "template": {"outputs": [{"basicCard": {
        "title": title,
        "description": "지출 내역에서 날짜별로 확인하고 수정할 수 있어요.",
        "buttons": [{"label": "지출 내역 보기", "action": "webLink",
                     "webLinkUrl": f"https://yeonhaeju.web.app/?month={month}#expenses"}],
    }}]}}


def _preview(rows, code, payroll):
    heading = "지출"
    dates = {r["date"] for r in rows}
    if payroll:
        heading = "인건비"
        if len(dates) == 1:
            heading = rows[0]["date"] + " " + heading
    lines = [f"{heading} {len(rows)}건 확인 · 합계 {sum(row['amount'] for row in rows):,}원"]
    for index, row in enumerate(rows, 1):
        if row["category"] == "인건비":
            name = row["vendor"]
            masked = name[:1] + "*" + (name[-1:] if len(name) > 2 else "") if name else ""
            when = row["date"][2:].replace("-", "/") + " " if not payroll or len(dates) > 1 else ""
            label = row["description"] if payroll else "인건비"
            lines.append(f"{index}. {when}{masked} {label} {row['amount']:,}원")
            continue
        pieces = [row["date"][2:].replace("-", "/"), row["category"], row["kind"],
                  row["vendor"], row["description"]]
        if "quantity" in row:
            pieces.append(f"{row['quantity']}{row.get('unit', '')}")
        pieces.append(f"{row['amount']:,}원")
        lines.append(" · ".join(filter(None, pieces)))
    lines.append("\n10분 안에 저장을 누르세요. 고치려면 지출 내용을 다시 보내세요.")
    buttons = [{"label": word, "action": "message", "messageText": f"지출{word} {code}"}
               for word in ("저장", "취소")]
    return _note("\n".join(lines), buttons)


def _key(row):
    def normalize(key):
        return "".join(unicodedata.normalize("NFKC", row.get(key) or "").split()).casefold()
    if row.get("category") == "인건비" and normalize("vendor"):
        return row["date"], row["amount"], normalize("vendor"), "인건비"
    return row["date"], row["amount"], normalize("vendor"), normalize("description")


def _duplicates(rows, seen):
    result = []
    for i, row in enumerate(rows, 1):
        key = _key(row)
        if key in seen:
            result.append(str(i))
        seen.add(key)
    if result:
        criteria = "날짜·이름·금액" if all(row.get("category") == "인건비" for row in rows) else "날짜·거래처·내용·금액"
        return _note(", ".join(result) + f"번째 지출과 {criteria}이 같은 건이 있어요.\n"
                     "이번 요청은 저장하지 않았어요. 중복을 빼고 다시 보내거나 별도 거래라면 장부에서 추가하세요.")


def _bound(draft, sender, linked_at, now):
    created = draft.get("createdAt")
    return (isinstance(created, datetime) and timedelta() <= now - created < LIMIT
            and draft.get("linkedAt") == linked_at
            and hmac.compare_digest(draft.get("senderHash", ""), sender))


def capture_expenses(main, tx, text, today, sender, linked_at, now):
    """Called only after the channel, project and live link check inside tx."""
    draft_ref = main.collection("kakao").document("expenseDraft")
    text = text.strip()
    action = _ACTION.fullmatch(text)
    if not action:
        if re.match(r"지출\s*(저장|취소)(?:\s|$)", text):
            return _note("지출을 확인한 답장 아래의 저장 또는 취소 버튼을 눌러 주세요.")
        payroll = looks_like_payroll(text)
        limit, chars = (30, 4000) if payroll else (10, 1800)
        if len(text) > chars:
            return _note(f"한 번에 {limit}건, {chars:,}자 이내로 나눠 보내세요.")
        try:
            rows = parse_expenses(text, today)
        except ValueError as error:
            example = "인건비\n김가람 250만원\n이하늘 1,800,000" if payroll else "지출 직원식사 32000"
            return _note(f"저장하지 않았어요.\n{error}\n\n입력 예시\n{example}")
        if not 1 <= len(rows) <= limit:
            return _note(f"한 번에 1~{limit}건씩 보내세요.")
        payroll = payroll and all(r["category"] == "인건비" and r["vendor"] for r in rows)
        problem = _duplicates(rows, set())
        if problem:
            return problem
        # A retried preview should not invalidate the original buttons.
        old = draft_ref.get(transaction=tx).to_dict() or {}
        if old.get("rows") == rows and _bound(old, sender, linked_at, now):
            code = old["code"]
        else:
            code = secrets.token_hex(8)
        preview = _preview(rows, code, payroll)
        if len(preview["template"]["outputs"][0]["simpleText"]["text"]) > 880:
            return _note("확인할 지출이 길어요. 내용이 잘리지 않도록 나눠 보내 주세요.")
        tx.set(draft_ref, {"senderHash": sender, "linkedAt": linked_at, "code": code,
                           "createdAt": now, "rows": rows})
        return preview

    command, code = action.groups()
    draft = draft_ref.get(transaction=tx).to_dict() or {}
    if (not _bound(draft, sender, linked_at, now)
            or not hmac.compare_digest(draft.get("code", ""), code)):
        return _note(EXPIRED)
    if draft.get("savedMonth"):
        return _saved(draft["savedMonth"])
    if command == "취소":
        tx.set(draft_ref, {})
        return _note("지출 입력을 취소했어요. 장부에 저장하지 않았습니다.")
    rows = draft["rows"]
    expenses = main.collection("expenses")
    state = main.get(transaction=tx).to_dict() or {}
    revision = state.get("revision")
    if type(revision) is not int or not 0 <= revision < 2**53 - 1:
        return _note("장부 상태를 확인할 수 없어 등록하지 않았어요.")
    # The preview and ledger revision participate in the same transaction as
    # the date query. A competing dashboard write forces a fresh duplicate check.
    dates = sorted({item["date"] for item in rows})
    matches = expenses.where("date", "in", dates).stream(transaction=tx)
    problem = _duplicates(rows, {_key(doc.to_dict()) for doc in matches})
    if problem:
        tx.set(draft_ref, {})
        return problem
    for row in rows:
        key = str(uuid4())
        tx.create(expenses.document(key), {**row, "id": key})
    tx.update(main, {"revision": revision + 1})
    # Drop the content on commit. An interrupted acknowledgement can be retried.
    tx.set(draft_ref, {"senderHash": sender, "linkedAt": linked_at, "code": code,
                       "createdAt": now, "savedMonth": dates[-1][:7]})
    return _saved(dates[-1][:7], len(rows))


def purge_expense_draft(open_database):
    """Discard an abandoned preview. Never delete a concurrent replacement."""
    try:
        db = open_database()
        if db.project != "yeonhaeju":
            return
        ref = db.collection("ledgerV2").document("main").collection("kakao").document("expenseDraft")
        snap = ref.get(field_paths=["createdAt"])
        created = (snap.to_dict() or {}).get("createdAt")
        if snap.exists and (not created or created <= datetime.now(timezone.utc) - LIMIT):
            ref.delete(option=db.write_option(last_update_time=snap.update_time))
    except Exception:
        # The next run retries cleanup. Expiry is independently enforced on use.
        return
