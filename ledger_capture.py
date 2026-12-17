"""Redeem an owner-issued challenge or atomically capture a new day's sales.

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
    from .closing import looks_like_closing, parse_closing
else:
    from closing import looks_like_closing, parse_closing


_PAIR = re.compile(r"장부연결[ \t]+([0-9a-f]{32})")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_DENIED = "장부와 연결된 카카오톡에서만 마감 보고를 등록할 수 있어요."
_INVALID_CODE = "장부를 연결하지 못했어요. 장부에서 새 연결 코드를 발급받아 주세요."
_UNCERTAIN = "처리 결과를 확인할 수 없어요. 장부를 확인한 뒤 다시 시도해 주세요."


def _reply(text: str) -> dict:
    return {"version": "2.0", "template": {"outputs": [{"simpleText": {"text": text}}]}}


def _saved(month: str) -> dict:
    card = {
        "title": "마감 보고를 등록했어요.",
        "description": "장부에서 매출과 주류 판매 내역을 확인하세요.",
        "buttons": [{
            "label": "매출 내역 보기",
            "action": "webLink",
            "webLinkUrl": f"https://yeonhaeju.web.app/?month={month}#sales",
        }],
    }
    return {"version": "2.0", "template": {"outputs": [{"basicCard": card}]}}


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
    if not pairing and not looks_like_closing(text):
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
                return _reply("장부와 연결했어요. 이제 이 카카오톡에서 마감 보고를 보내세요.")

            if (
                binding.keys() != {"senderHash", "linkedAt"}
                or not isinstance(binding["linkedAt"], datetime)
                or not _matches(binding["senderHash"], sender)
            ):
                return _reply(_DENIED)

            result = parse_closing(text)
            issues = result["errors"] + result["warnings"]
            sale = result["sale"]
            if issues or not sale:
                hint = issues[0] if issues else "날짜와 매출 내역을 확인해 주세요."
                return _reply("마감 보고를 저장하지 않았어요.\n" + hint)
            if date.fromisoformat(sale["date"]) > today:
                return _reply("미래 날짜라 저장하지 않았어요. 마감 날짜를 확인해 주세요.")

            target = main.collection("sales").document(sale["date"])
            if target.get(transaction=tx).exists:
                return _reply("해당 날짜의 매출이 이미 있어요. 수정하려면 장부에서 확인하세요.")
            revision = (main.get(transaction=tx).to_dict() or {}).get("revision")
            if type(revision) is not int or not 0 <= revision < 2**53 - 1:
                return _reply(_UNCERTAIN)
            tx.create(target, {**sale, "id": str(uuid4())})
            tx.update(main, {"revision": revision + 1})
            return _saved(sale["date"][:7])

        return capture(db.transaction())
    except Exception:
        # An interrupted commit can have succeeded. Never expose raw SDK errors
        # or the report, and never report success until the commit returns.
        return _reply(_UNCERTAIN)
