"""Kakao closing bridge. Existing reservation traffic never enters this handler."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
from datetime import date

from closing import looks_like_closing
from ledger_capture import capture_reply
from ledger_expense import looks_like_expense
from ledger_photo import photo_reply
from ledger_link import ledger_reply

# Public channel identifier, not a credential. Binding also requires a random
# owner-issued code, user ID, and a separate per-channel secret in the header.
BOT_ID = "69be2401ae4b8e30b5f45bce"
# Non-reversible verifier for the channel-specific proof. Updating the
# OwnerVista skill URL requires refreshing this digest and pairing again.
CHANNEL_DIGEST = "a7b187ad941dba3c4eecf42cdc472decb0b242c3fa581fecd56bba621d69c4f0"


def message(text):
    return {"version": "2.0", "template": {"outputs": [{"simpleText": {"text": text}}]}}


async def handle(request, open_database, today: date):
    try:
        data = await request.body()
        if len(data) > 65536:
            return message("마감 보고를 8,000자 이내로 나눠 보내 주세요.")
        body = await request.json()
        utterance = body["userRequest"]["utterance"]
        if not isinstance(utterance, str):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        return message("마감 보고를 읽지 못했어요.")
    jump = ledger_reply(utterance, today)
    if jump:
        return jump
    photo = utterance == "미조수산사진" and "photo" in body["userRequest"]
    if not (photo or looks_like_expense(utterance) or utterance.strip().startswith("장부연결") or looks_like_closing(utterance)):
        return message("‘장부 도움말’에서 마감 보고와 지출 등록 방법을 확인하세요.")
    secret = request.headers.get("x-yeonhaeju-channel", "")
    bot = body.get("bot")
    if (not re.fullmatch("[0-9a-f]{64}", secret) or not isinstance(bot, dict)
            or bot.get("id") != BOT_ID
            or not hmac.compare_digest(hashlib.sha256(secret.encode("ascii")).hexdigest(), CHANNEL_DIGEST)):
        return message("연해주 챗봇에서 장부를 연결한 뒤 다시 보내 주세요.")

    def process():
        db = open_database()
        if db.project != "yeonhaeju":
            raise RuntimeError("Wrong ledger project")
        if photo:
            return photo_reply(db, body, secret, today)
        return capture_reply(db, body, secret, today)
    try:
        return await asyncio.to_thread(process)
    except Exception:
        if photo:
            return message("사진 처리 상태를 확인할 수 없어요. 잠시 뒤 사진을 다시 보내 주세요.")
        return message("저장 결과를 확인하지 못했습니다. 장부에서 확인해 주세요.")
