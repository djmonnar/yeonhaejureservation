"""Paired Kakao photo -> temporary review. Never post expenses from OCR."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from uuid import uuid4

from ledger_capture import _fingerprint, _matches, _reply

ENDPOINT = "https://yeonhaeju-ledger-ai.vercel.app/api/mijo"
HOST = r"(?:secure|talk|k|t1)\.kakaocdn\.net|dn-m\.talk\.kakao\.com"
ALIAS = re.compile(r"[가-힣ㄱ-ㅎᄀ-ᇿa-zA-Z0-9]{1,16}")
DENIED = "장부와 연결된 카카오톡에서만 장부 사진을 보낼 수 있어요."
RETRY = "사진을 읽지 못했어요. 미조수산 장부의 품명·수량·금액 칸이 보이게 한 장씩 다시 보내 주세요."


def _recognize(url, year, channel):
    import httpx
    # Never send the channel proof to the image host. Only this fixed service
    # can fetch a permitted CDN URL, after a successful binding check here.
    response = httpx.post(ENDPOINT, headers={"x-yeonhaeju-channel": channel},
                          json={"year": year, "url": url}, follow_redirects=False,
                          timeout=httpx.Timeout(38.0, connect=5.0))
    response.raise_for_status()
    data = response.json()
    report = data["report"]
    preview = data["preview"]
    if (not isinstance(preview, str) or not preview.startswith("/9j/") or len(preview) > 350000
            or not isinstance(report.get("rows"), list) or not 1 <= len(report["rows"]) <= 50):
        raise ValueError
    # Store the cropped thumbnail, never the source URL, unfiltered text or original image.
    rows = []
    for row in report["rows"]:
        item = {k: row.get(k, "") for k in ("date", "description", "qty", "rawName")}
        if not all(isinstance(v, str) and len(v) <= 160 for v in item.values()):
            raise ValueError
        if type(row.get("amount")) is not int or not 0 <= row["amount"] <= 999999999:
            raise ValueError
        rows.append({**item, "amount": row["amount"]})
    subtotal = report.get("subtotal")
    if subtotal is not None and (type(subtotal) is not int or not 0 <= subtotal <= 999999999):
        raise ValueError
    return {"report": {"rows": rows, "subtotal": subtotal, "text": ""}, "preview": preview}


def _alias(row):
    raw = "".join(unicodedata.normalize("NFC", row.get("rawName", "")).split())
    return raw if ALIAS.fullmatch(raw) and not raw.isdigit() else ""


def _card(photo_id, report=None, aliases=None, ready=False):
    desc = "장부를 열면 결과가 표시됩니다. 확인한 품목만 지출로 등록하세요."
    title = "미조수산 사진을 읽고 있어요."
    if ready:
        title = "이미 읽은 미조수산 사진입니다."
        desc = "저장한 검토 내역을 열어 품명과 금액을 확인하세요."
    if report:
        names = [r["description"] or aliases.get(_alias(r)) for r in report["rows"]]
        missing = names.count(None) + names.count("")
        title = f"미조수산 {len(names)}건 · " + (f"품명 {missing}건 확인 필요" if missing else "금액을 확인해 주세요")
        listed = ", ".join(dict.fromkeys(n for n in names if n))[:52]
        desc = (listed + "\n" if listed else "") + "장부에서 품명과 금액을 확인한 뒤 등록하세요."
    button = {"label": "인식 결과 확인", "action": "webLink",
              "webLinkUrl": f"https://yeonhaeju.web.app/?mijo={photo_id}#expenses"}
    return {"version": "2.0", "template": {"outputs": [{"basicCard": {
        "title": title, "description": desc, "buttons": [button]}}]}}


def photo_reply(db, body, channel, today):
    sender = _fingerprint(body, channel)
    photo = body["userRequest"].get("photo")
    if not sender or not isinstance(photo, dict):
        return _reply(DENIED)
    url, key = photo.get("url"), photo.get("id")
    if (not isinstance(key, str) or not re.fullmatch("[0-9a-f]{64}", key)
            or not isinstance(url, str) or len(url) > 4096
            or not re.fullmatch(r"https://(?:" + HOST + r")/[^\s\\#]+", url)):
        return _reply(RETRY)

    from firebase_admin import firestore
    main = db.collection("ledgerV2").document("main")
    link = main.collection("kakao").document("link")
    target = main.collection("mijoPhotos").document(key)
    attempt = uuid4().hex

    @firestore.transactional
    def change(tx, result=None):
        binding = link.get(transaction=tx).to_dict() or {}
        if (binding.keys() != {"senderHash", "linkedAt"} or not _matches(binding.get("senderHash"), sender)
                or not isinstance(binding.get("linkedAt"), datetime)):
            return _reply(DENIED)
        snap = target.get(transaction=tx)
        old = snap.to_dict() or {}
        now = snap.read_time or datetime.now(timezone.utc)
        if result is None:
            if (old.get("state") == "ready" and old["expiresAt"] > now) or (
                    old.get("state") == "reading" and old["createdAt"] > now - timedelta(seconds=75)):
                return _card(key, ready=old.get("state") == "ready")
            tx.set(target, {"state": "reading", "attempt": attempt, "createdAt": now,
                            "expiresAt": now + timedelta(hours=24)})
            return None
        if old.get("attempt") != attempt or old.get("state") != "reading":
            return _reply("이전 요청이 끝났어요. 최근 사진의 버튼을 이용해 주세요.")
        if result.get("state") != "ready":
            tx.update(target, {"state": "error"})
            return _reply(RETRY)
        # Resolve exactly the same keys as web. Keep the unresolved raw fields
        # in the draft, so later edits/forget actions are respected on open.
        aliases = {}
        for row in result["report"]["rows"]:
            alias = _alias(row)
            if not row["description"] and alias and alias not in aliases:
                entry = main.collection("mijoAliases").document(alias).get(transaction=tx).to_dict() or {}
                name = entry.get("name")
                aliases[alias] = name.strip() if isinstance(name, str) else None
        tx.update(target, result)
        return _card(key, result["report"], aliases)

    reply = change(db.transaction())
    if reply:
        return reply
    # No network request inside a retriable transaction.
    try:
        result = {"state": "ready", **_recognize(url, today.year, channel)}
    except Exception:
        result = {"state": "error"}
    return change(db.transaction(), result)


def purge_photo_drafts(open_database):
    """Run once an hour on the existing scheduler. Avoid changes to newer retries."""
    try:
        from google.cloud.firestore_v1.base_query import FieldFilter
        db = open_database()
        if db.project != "yeonhaeju":
            return
        photos = db.collection("ledgerV2").document("main").collection("mijoPhotos")
        expired = FieldFilter("expiresAt", "<=", datetime.now(timezone.utc))
        for snap in photos.where(filter=expired).select(["expiresAt"]).limit(100).stream():
            snap.reference.delete(option=db.write_option(last_update_time=snap.update_time))
    except Exception:
        # A concurrent retry or an unavailable store should wait for the next run.
        return
