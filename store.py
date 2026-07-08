"""연해주 예약 데이터 저장 계층 — Firestore 백엔드.

Render 무료 플랜은 영구 디스크가 없어 SQLite 데이터가 재시작마다 사라지므로,
예약/로그 데이터를 Firestore에 저장한다. (트래커와 같은 Firebase 프로젝트 재사용)

필요 환경변수: FIREBASE_SERVICE_ACCOUNT_JSON (또는 FIREBASE_SERVICE_ACCOUNT_FILE),
선택: FIREBASE_PROJECT_ID
"""
import json
import os
from datetime import datetime, timezone, timedelta
from functools import lru_cache

KST = timezone(timedelta(hours=9))

RESERVATIONS = "reservations"
GMAIL_LOG = "gmail_log"
NAVER_HISTORY = "naver_history"
KAKAO_HISTORY = "kakao_history"

RESERVATION_FIELDS = ("id", "date", "time", "name", "adult", "child", "cset", "menu", "note")


def _now_text() -> str:
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")


@lru_cache(maxsize=1)
def _get_app():
    import firebase_admin
    from firebase_admin import credentials

    if firebase_admin._apps:
        return firebase_admin.get_app()

    raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    service_account_file = (
        os.environ.get("FIREBASE_SERVICE_ACCOUNT_FILE")
        or os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    )
    if raw:
        service_account = json.loads(raw)
        cred = credentials.Certificate(service_account)
        project_id = service_account.get("project_id")
    elif service_account_file:
        cred = credentials.Certificate(service_account_file)
        project_id = os.environ.get("FIREBASE_PROJECT_ID")
    else:
        cred = credentials.ApplicationDefault()
        project_id = os.environ.get("FIREBASE_PROJECT_ID")

    options = {"projectId": project_id} if project_id else {}
    try:
        return firebase_admin.initialize_app(cred, options)
    except Exception as exc:
        raise RuntimeError(
            "Firebase Admin 초기화 실패 — FIREBASE_SERVICE_ACCOUNT_JSON 환경변수를 확인하세요."
        ) from exc


def _db():
    from firebase_admin import firestore

    _get_app()
    return firestore.client()


def _clean_reservation(data: dict) -> dict:
    return {
        "id": str(data.get("id") or ""),
        "date": str(data.get("date") or ""),
        "time": str(data.get("time") or ""),
        "name": str(data.get("name") or ""),
        "adult": int(data.get("adult") or 0),
        "child": int(data.get("child") or 0),
        "cset": int(data.get("cset") or 0),
        "menu": str(data.get("menu") or ""),
        "note": str(data.get("note") or ""),
    }


# ── 예약 ────────────────────────────────────────────────
def list_reservations(date: str | None = None) -> list[dict]:
    col = _db().collection(RESERVATIONS)
    if date:
        docs = col.where("date", "==", date).stream()
        rows = [doc.to_dict() for doc in docs]
        rows.sort(key=lambda r: str(r.get("time") or ""))
    else:
        rows = [doc.to_dict() for doc in col.stream()]
        rows.sort(key=lambda r: (str(r.get("date") or ""), str(r.get("time") or "")))
    return rows


def get_reservation(rid: str) -> dict | None:
    snap = _db().collection(RESERVATIONS).document(rid).get()
    return snap.to_dict() if snap.exists else None


def reservation_exists(rid: str) -> bool:
    return _db().collection(RESERVATIONS).document(rid).get().exists


def insert_reservation(data: dict) -> bool:
    """새 예약 저장. 이미 있으면 False (중복)."""
    clean = _clean_reservation(data)
    ref = _db().collection(RESERVATIONS).document(clean["id"])
    if ref.get().exists:
        return False
    clean["created"] = _now_text()
    ref.set(clean)
    return True


def upsert_reservation(data: dict) -> None:
    clean = _clean_reservation(data)
    ref = _db().collection(RESERVATIONS).document(clean["id"])
    if not ref.get().exists:
        clean["created"] = _now_text()
    ref.set(clean, merge=True)


def update_reservation(rid: str, fields: dict) -> None:
    _db().collection(RESERVATIONS).document(rid).set(fields, merge=True)


def delete_reservation(rid: str) -> None:
    _db().collection(RESERVATIONS).document(rid).delete()


def bulk_upsert(items: list[dict]) -> tuple[int, int]:
    db = _db()
    col_ref = db.collection(RESERVATIONS)
    added = updated = 0
    batch = db.batch()
    for i, item in enumerate(items, start=1):
        clean = _clean_reservation(item)
        if not clean["id"]:
            continue
        ref = col_ref.document(clean["id"])
        if ref.get().exists:
            updated += 1
        else:
            clean["created"] = _now_text()
            added += 1
        batch.set(ref, clean, merge=True)
        if i % 400 == 0:  # Firestore 배치 상한(500) 여유
            batch.commit()
            batch = db.batch()
    batch.commit()
    return added, updated


def latest_reservation_by_date_name(date: str, name: str) -> dict | None:
    docs = _db().collection(RESERVATIONS).where("date", "==", date).stream()
    matches = [doc.to_dict() for doc in docs if str((doc.to_dict() or {}).get("name") or "") == name]
    if not matches:
        return None
    matches.sort(key=lambda r: str(r.get("created") or ""), reverse=True)
    return matches[0]


# ── Gmail 처리 로그 ──────────────────────────────────────
def gmail_log_has(email_id: str) -> bool:
    return _db().collection(GMAIL_LOG).document(email_id).get().exists


def add_gmail_log(email_id: str, action: str, rsv_id: str | None = None) -> None:
    _db().collection(GMAIL_LOG).document(email_id).set({
        "email_id": email_id,
        "action": action,
        "rsv_id": rsv_id or "",
        "created": _now_text(),
    }, merge=True)


# ── 히스토리 ────────────────────────────────────────────
def add_history(kind: str, fields: dict) -> None:
    payload = dict(fields)
    payload["created"] = _now_text()
    _db().collection(kind).add(payload)


def list_history(kind: str, limit: int = 10) -> list[dict]:
    from firebase_admin import firestore

    docs = (
        _db().collection(kind)
        .order_by("created", direction=firestore.Query.DESCENDING)
        .limit(limit)
        .stream()
    )
    return [doc.to_dict() for doc in docs]
