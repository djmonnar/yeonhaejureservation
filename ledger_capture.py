"""Redeem an owner-issued challenge or atomically capture new daily sales.

The caller must verify the trusted Kakao delivery channel and supply its stable
HMAC separately. Never take the channel key or the current date from a payload.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

if __package__:
    from .closing import looks_like_closing, parse_closing, split_closings
    from .ledger_expense import capture_expenses, looks_like_expense
else:
    from closing import looks_like_closing, parse_closing, split_closings
    from ledger_expense import capture_expenses, looks_like_expense


_PAIR = re.compile(r"장부연결[ \t]+([0-9a-f]{32})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DENIED = "장부와 연결된 카카오톡에서만 등록할 수 있어요. 장부 설정에서 연결을 확인하세요."
_INVALID_CODE = "장부를 연결하지 못했어요. 장부에서 새 연결 코드를 발급받아 주세요."
_UNCERTAIN = "처리 결과를 확인할 수 없어요. 장부를 확인한 뒤 다시 시도해 주세요."


def _reply(text: str) -> dict:
    return {"version": "2.0", "template": {"outputs": [{"simpleText": {"text": text}}]}}


def _saved(month: str, title="마감 보고를 등록했어요.", description="장부에서 매출과 주류 판매 내역을 확인하세요.") -> dict:
    card = {
        "title": title,
        "description": description,
        "buttons": [{
            "label": "매출 내역 보기",
            "action": "webLink",
            "webLinkUrl": f"https://yeonhaeju.web.app/?month={month}#sales",
        }],
    }
    return {"version": "2.0", "template": {"outputs": [{"basicCard": card}]}}


def _batch_reply(saved, existing, conflicts, issues, future, invalid, repeats) -> dict:
    title = f"마감 {len(saved)}일 등록 · 기존 {len(existing)}일 건너뜀"
    if repeats:
        title += f" · 반복 {repeats}건 제외"
    all_days = [*saved, *existing, *conflicts, *issues, *future]
    same_month = len({day[:7] for day in all_days}) == 1
    lines = []
    for label, days in (("등록", saved), ("이미 등록", existing), ("같은 날짜에 다른 내용", conflicts),
                        ("보고 확인", issues), ("미래 날짜", future)):
        if days:
            dates = ", ".join(day[-2:] if same_month else day[2:].replace("-", "/") for day in sorted(days))
            if same_month:
                dates = f"{int(days[0][5:7])}월 {dates}일"
            lines.append(label + " " + dates)
    if invalid:
        lines.append("날짜 확인 " + ", ".join(map(str, invalid)) + "번째 보고")
    description = "\n".join(lines)
    if not saved and not existing:
        return _reply(title + "\n" + description)
    month = max(saved or existing)[:7]
    # The OwnerVista relay truncates card descriptions to 100 characters.
    if len(description) > 100:
        return _reply(f"{title}\n{description}\nhttps://yeonhaeju.web.app/?month={month}#sales")
    return _saved(month, title, description)


def _capture_sales(db, main, tx, text: str, today: date) -> dict:
    if len(text) > 8000 or "\0" in text:
        return _reply("저장하지 않았어요. 마감 보고를 8,000자 이내로 나눠 보내 주세요.")
    reports = split_closings(text)
    if len(reports) > 31:
        return _reply("저장하지 않았어요. 한 번에 마감 보고를 31건까지 보내 주세요.")

    grouped = {}
    invalid = []
    single = len(reports) == 1
    for index, report in enumerate(reports, 1):
        result = parse_closing(report)
        sale = result["sale"]
        issues = result["errors"] + result["warnings"]
        if single and (issues or not sale):
            hint = issues[0] if issues else "날짜와 매출 내역을 확인해 주세요."
            return _reply("마감 보고를 저장하지 않았어요.\n" + hint)
        if not sale:
            invalid.append(index)
            continue
        grouped.setdefault(sale["date"], []).append((sale, issues))

    # Read every target in this transaction before staging any creations.
    # BatchGetDocuments does not guarantee the order of the results.
    refs = {day: main.collection("sales").document(day) for day in sorted(grouped)}
    if len(refs) > 1 and hasattr(db, "get_all"):
        exists = {s.id for s in db.get_all(list(refs.values()), transaction=tx) if s.exists}
    else:
        exists = {day for day, ref in refs.items() if ref.get(transaction=tx).exists}

    ready = {}
    conflicts, review, future = [], [], []
    repeats = 0
    for day in refs:
        versions = grouped[day]
        sale = versions[0][0]
        if day in exists:
            continue
        if date.fromisoformat(day) > today:
            future.append(day)
        elif any(item != sale for item, _ in versions):
            conflicts.append(day)
        elif any(problems for _, problems in versions):
            review.append(day)
        else:
            ready[day] = sale
            repeats += len(versions) - 1

    if single and future:
        return _reply("미래 날짜라 저장하지 않았어요. 마감 날짜를 확인해 주세요.")
    if single and exists:
        return _reply("해당 날짜의 매출이 이미 있어요. 수정하려면 장부에서 확인하세요.")
    if ready:
        revision = (main.get(transaction=tx).to_dict() or {}).get("revision")
        if type(revision) is not int or not 0 <= revision < 2**53 - 1:
            return _reply(_UNCERTAIN)
        for day, sale in ready.items():
            tx.create(refs[day], {**sale, "id": str(uuid4())})
        tx.update(main, {"revision": revision + 1})
        if single:
            return _saved(next(iter(ready))[:7])
    return _batch_reply(list(ready), sorted(exists), conflicts, review, future, invalid, repeats)


def _fingerprint(body: dict, key: str) -> str | None:
    if not isinstance(key, str) or not _DIGEST.fullmatch(key):
        return None
    user = body["userRequest"].get("user")
    bot = body.get("bot")
    if not isinstance(user, dict) or not isinstance(bot, dict):
        return None
    ids = [bot.get("id"), user.get("id")]
    if not all(isinstance(v, str) and re.fullmatch(r"[!-~]{1,256}", v) for v in ids):
        return None
    # JSON framing prevents two distinct pairs of IDs from sharing a digest
    # through delimiter injection or ambiguous string concatenation.
    material = json.dumps([*ids, key], separators=(",", ":")).encode("ascii")
    return hashlib.sha256(material).hexdigest()


def _matches(stored: object, digest: str) -> bool:
    return isinstance(stored, str) and bool(_DIGEST.fullmatch(stored)) and hmac.compare_digest(stored, digest)


def _redeemable(data: dict, digest: str, now: datetime) -> bool:
    if data.keys() != {"codeHash", "issuedAt"} or not _matches(data["codeHash"], digest):
        return False
    issued = data["issuedAt"]
    return (
        isinstance(issued, datetime) and issued.tzinfo is not None
        and timedelta(0) <= now - issued < timedelta(minutes=10)
    )


def capture_reply(db, body: dict, channel_key: str, today: date) -> dict | None:
    """Return a Kakao v2 response, or None for unrelated reservation traffic."""
    request = body.get("userRequest") if isinstance(body, dict) else None
    text = request.get("utterance") if isinstance(request, dict) else None
    if not isinstance(text, str):
        return None
    pairing = text.lstrip().startswith("장부연결")
    expense = looks_like_expense(text)
    if not pairing and not expense and not looks_like_closing(text):
        return None
    challenge = None
    if pairing:
        command = _PAIR.fullmatch(text.strip()) if len(text) <= 128 else None
        if command is None:
            return _reply(_INVALID_CODE)
        challenge = hashlib.sha256(command[1].encode("ascii")).hexdigest()
    sender = _fingerprint(body, channel_key)
    if not sender:
        return _reply(_INVALID_CODE if pairing else _DENIED)

    try:
        from firebase_admin import firestore

        main = db.collection("ledgerV2").document("main")
        link = main.collection("kakao").document("link")

        @firestore.transactional
        def capture(tx):
            # Recheck the binding on *every* transaction retry, including
            # conflicts with an owner disconnect or another redemption.
            snapshot = link.get(transaction=tx)
            binding = snapshot.to_dict() or {}
            if challenge is not None:
                now = getattr(snapshot, "read_time", None) or datetime.now(timezone.utc)
                if not _redeemable(binding, challenge, now):
                    return _reply(_INVALID_CODE)
                tx.set(link, {"senderHash": sender, "linkedAt": firestore.SERVER_TIMESTAMP})
                return _reply("장부와 연결했어요. 마감 보고와 지출을 이 대화에서 등록하세요. 예시는 ‘장부 도움말’을 보내면 볼 수 있어요.")

            if (
                binding.keys() != {"senderHash", "linkedAt"}
                or not isinstance(binding["linkedAt"], datetime)
                or not _matches(binding["senderHash"], sender)
            ):
                return _reply(_DENIED)

            if expense:
                now = getattr(snapshot, "read_time", None) or datetime.now(timezone.utc)
                return capture_expenses(main, tx, text, today, sender, binding["linkedAt"], now)
            return _capture_sales(db, main, tx, text, today)

        return capture(db.transaction())
    except Exception:
        # An interrupted commit can have succeeded. Never expose raw SDK errors
        # or the report, and never report success until the commit returns.
        return _reply(_UNCERTAIN)
