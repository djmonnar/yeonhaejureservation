from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel
from typing import Optional
from datetime import datetime, timezone, timedelta
import asyncio, os, json

import store
from ledger_link import ledger_reply
from ledger_gateway import handle as handle_ledger
from ledger_photo import purge_photo_drafts
from ledger_expense import looks_like_expense, purge_expense_draft
from closing import looks_like_closing

app = FastAPI(title="연해주 예약 시스템")
scheduler = AsyncIOScheduler(timezone="Asia/Seoul")
APP_VERSION = "reservation-bound-20261217-batch"

# 카카오 버튼/링크에 쓰이는 이 서비스의 공개 URL (Render 배포 후 환경변수로 설정)
BASE_URL = os.environ.get("BASE_URL", "https://yeonhaeju-reservation.onrender.com")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class Reservation(BaseModel):
    id: str
    date: str
    time: str
    name: str
    adult: int = 0
    child: int = 0
    cset: int = 0
    menu: str = ""
    note: str = ""


async def keep_alive():
    try:
        import httpx
        port = int(os.environ.get("PORT", 8000))
        async with httpx.AsyncClient() as client:
            await client.get(f"http://localhost:{port}/ping", timeout=10)
        print("💓 Keep-alive ping 전송")
    except Exception as e:
        print(f"Keep-alive 실패 (무시): {e}")

@app.get("/ping")
async def ping():
    return {"status": "ok", "version": APP_VERSION}


@app.on_event("startup")
async def startup():
    # 네이버 Gmail 동기화: 10분마다
    scheduler.add_job(sync_naver_gmail, "interval", minutes=10, id="gmail_sync", replace_existing=True)
    scheduler.add_job(keep_alive, "interval", minutes=14, id="keep_alive", replace_existing=True)
    scheduler.add_job(purge_photo_drafts, "interval", hours=1, args=[store._db], id="ledger_photo_cleanup", replace_existing=True)
    scheduler.add_job(purge_expense_draft, "interval", minutes=10, args=[store._db], id="ledger_expense_cleanup", replace_existing=True)
    scheduler.start()
    print("스케줄러 시작")
    # 서버 시작 시 즉시 1회 동기화 (누락 방지)
    asyncio.create_task(sync_naver_gmail())

@app.on_event("shutdown")
async def shutdown():
    scheduler.shutdown()

# ═══════════════════════════════════════════════
#  예약 페이지
# ═══════════════════════════════════════════════
@app.get("/", response_class=HTMLResponse)
async def root_page():
    return FileResponse("reservation.html")

@app.get("/reservation", response_class=HTMLResponse)
async def reservation_page():
    return FileResponse("reservation.html")

@app.get("/manual", response_class=HTMLResponse)
async def manual_page():
    return FileResponse("manual.html")

# ═══════════════════════════════════════════════
#  예약 REST API  (저장: Firestore)
# ═══════════════════════════════════════════════
@app.get("/api/reservations")
async def get_reservations(date: Optional[str] = None):
    return await asyncio.to_thread(store.list_reservations, date)

@app.post("/api/reservations")
async def add_reservation(r: Reservation):
    created = await asyncio.to_thread(store.insert_reservation, r.model_dump())
    if not created:
        raise HTTPException(status_code=400, detail="이미 존재하는 ID")
    return {"ok": True}

@app.put("/api/reservations/{rid}")
async def update_reservation(rid: str, r: Reservation):
    fields = r.model_dump()
    fields.pop("id", None)
    await asyncio.to_thread(store.update_reservation, rid, fields)
    return {"ok": True}

@app.delete("/api/reservations/{rid}")
async def delete_reservation(rid: str):
    await asyncio.to_thread(store.delete_reservation, rid)
    return {"ok": True}

@app.post("/api/reservations/bulk")
async def bulk_add(items: list[Reservation]):
    added, updated = await asyncio.to_thread(
        store.bulk_upsert, [i.model_dump() for i in items]
    )
    return {"ok": True, "added": added, "updated": updated}

# ═══════════════════════════════════════════════
#  카카오 챗봇 스킬 API
# ═══════════════════════════════════════════════
DOW_MAP = {0:"월",1:"화",2:"수",3:"목",4:"금",5:"토",6:"일"}

def now_kst():
    """한국 시간 반환"""
    KST = timezone(timedelta(hours=9))
    return datetime.now(KST)

def fmt_time(t):
    h, m = t.split(":")
    h = int(h)
    return f"{h-12 if h>=13 else h}:{m}"

def fmt_res(r):
    child = r.get("child",0); adult = r.get("adult",0)
    pax = f"{adult}.{child}인" if child > 0 else f"{adult}인"
    return f"{fmt_time(r['time'])} {r['name']} {pax}{' '+r['menu'] if r.get('menu') else ''}{' 세트'+str(r['cset']) if r.get('cset') else ''}{' '+r['note'] if r.get('note') else ''}"

def kakao_res(text, buttons=None):
    out = {"version":"2.0","template":{"outputs":[{"simpleText":{"text":text}}]}}
    if buttons: out["template"]["quickReplies"] = buttons
    return out

def build_rsv_text(rsvs, month, day, dow):
    """예약 목록을 텍스트로 변환 (공통 함수)"""
    if not rsvs:
        return f"📭 {month}월 {day}일 ({dow}) 예약이 없습니다."
    mg = [r for r in rsvs if r["time"] < "15:00"]
    ev = [r for r in rsvs if r["time"] >= "15:00"]
    tA = sum(r.get("adult", 0) for r in rsvs)
    tC = sum(r.get("child", 0) for r in rsvs)
    lines = [f"📅 {month}월 {day}일 ({dow}) 예약현황",
             f"총 {len(rsvs)}건 · {tA+tC}석 · 음식 {tA}인분"]
    if mg: lines += ["\n🌅 점심"] + [f"  {fmt_res(r)}" for r in mg]
    if ev: lines += ["\n🌆 저녁"] + [f"  {fmt_res(r)}" for r in ev]
    return "\n".join(lines)

def build_kakao_export(rsvs, month, day, dow):
    """카톡 내보내기 형식 텍스트"""
    if not rsvs:
        return f"📭 {month}월 {day}일 ({dow}) 예약이 없습니다."
    mg = [r for r in rsvs if r["time"] < "15:00"]
    ev = [r for r in rsvs if r["time"] >= "15:00"]
    def to_line(r):
        child = r.get("child", 0); adult = r.get("adult", 0)
        pax = f"{adult}.{child}인" if child > 0 else f"{adult}인"
        h = int(r["time"].split(":")[0]); mm = r["time"].split(":")[1]
        t = f"{h-12 if h>=13 else h}:{mm}"
        return f"{month}/{day} {dow} {t} {r['name']} {pax}{' '+r['menu'] if r.get('menu') else ''}{' 세트'+str(r['cset']) if r.get('cset') else ''}{' '+r['note'] if r.get('note') else ''}".strip()
    parts = []
    if mg: parts.append("[점심]"); parts += [to_line(r) for r in mg]
    if mg and ev: parts.append("")
    if ev: parts.append("[저녁]"); parts += [to_line(r) for r in ev]
    return "\n".join(parts)

LINK_BTN = [{"label":"📋 예약 페이지","action":"webLink","webLinkUrl":f"{BASE_URL}/reservation"}]

@app.post("/api/kakao/today")
async def kakao_today(request: Request):
    d = now_kst()
    today = d.strftime("%Y-%m-%d")
    dow = DOW_MAP[d.weekday()]
    rsvs = await asyncio.to_thread(store.list_reservations, today)
    text = build_rsv_text(rsvs, d.month, d.day, dow)
    btns = [
        {"label": "💬 카톡 내보내기", "action": "block", "messageText": "오늘카톡"},
        {"label": "📋 예약 페이지", "action": "webLink", "webLinkUrl": f"{BASE_URL}/reservation"}
    ]
    return kakao_res(text, btns if rsvs else LINK_BTN)

# ── 내일 예약 확인 ──────────────────────────
@app.post("/api/kakao/tomorrow")
async def kakao_tomorrow(request: Request):
    d = now_kst() + timedelta(days=1)
    tmr = d.strftime("%Y-%m-%d")
    dow = DOW_MAP[d.weekday()]
    rsvs = await asyncio.to_thread(store.list_reservations, tmr)
    text = build_rsv_text(rsvs, d.month, d.day, dow)
    btns = [
        {"label": "📋 예약 페이지", "action": "webLink", "webLinkUrl": f"{BASE_URL}/reservation"}
    ]
    return kakao_res(text, btns)

# ── 오늘 카톡 내보내기 ───────────────────────
@app.post("/api/kakao/export")
async def kakao_export(request: Request):
    d = now_kst()
    today = d.strftime("%Y-%m-%d")
    dow = DOW_MAP[d.weekday()]
    rsvs = await asyncio.to_thread(store.list_reservations, today)
    if not rsvs:
        return kakao_res(f"📭 {d.month}월 {d.day}일 ({dow}) 예약이 없습니다.", LINK_BTN)
    text = build_kakao_export(rsvs, d.month, d.day, dow)
    # 카톡 내보내기는 텍스트만 — 그대로 복사해서 공유방에 붙여넣기
    return kakao_res(
        f"📋 {d.month}월 {d.day}일 ({dow}) 카톡 내보내기\n아래 내용을 복사해서 공유방에 붙여넣으세요:\n\n{text}",
        LINK_BTN
    )

@app.post("/api/kakao/date")
async def kakao_by_date(request: Request):
    import re
    try:
        body = await request.json()
        utterance = body["userRequest"]["utterance"]
    except:
        return kakao_res("날짜를 인식하지 못했어요.\n예) '3/28 예약'으로 입력해주세요.")
    m = re.search(r"(\d{1,2})[/월](\d{1,2})", utterance)
    if not m:
        return kakao_res("날짜 형식이 맞지 않아요.\n예) '3/28 예약'으로 입력해주세요.")
    year = now_kst().year
    month, day = int(m.group(1)), int(m.group(2))
    date_str = f"{year}-{month:02d}-{day:02d}"
    dow = DOW_MAP[datetime(year,month,day).weekday()]
    rsvs = await asyncio.to_thread(store.list_reservations, date_str)
    if not rsvs:
        return kakao_res(f"📭 {month}월 {day}일 ({dow}) 예약이 없습니다.")
    mg = [r for r in rsvs if r["time"]<"15:00"]
    ev = [r for r in rsvs if r["time"]>="15:00"]
    tA = sum(r.get("adult",0) for r in rsvs)
    tC = sum(r.get("child",0) for r in rsvs)
    lines = [f"📅 {month}월 {day}일 ({dow}) 예약현황",
             f"총 {len(rsvs)}건 · {tA+tC}석 · 음식 {tA}인분"]
    if mg: lines += ["\n🌅 점심"] + [f"  {fmt_res(r)}" for r in mg]
    if ev: lines += ["\n🌆 저녁"] + [f"  {fmt_res(r)}" for r in ev]
    return kakao_res("\n".join(lines))

@app.post("/api/kakao/link")
async def kakao_link(request: Request):
    return {"version":"2.0","template":{"outputs":[{"basicCard":{
        "title":"연해주 예약 관리",
        "description":"예약 추가·수정·확인을 페이지에서 바로 하세요.",
        "buttons":[{"action":"webLink","label":"📋 예약 페이지 열기",
                    "webLinkUrl":f"{BASE_URL}/reservation"}]
    }}]}}

# ═══════════════════════════════════════════════
#  카카오 챗봇 - 예약 자동 감지 & 등록
# ═══════════════════════════════════════════════
def parse_reservation_msg(text: str):
    """
    카톡 예약 메시지 파싱
    예) "4/4 토 12:30 박성은님 10.4인 시그 세트2 돌상탁자만 준비"
    """
    import re
    t = text.strip()

    date_m = re.search(r'(\d{1,2})[/월](\d{1,2})', t)
    time_m = re.search(r'(\d{1,2}):(\d{2})', t)
    pax_m  = re.search(r'(\d+(?:\.\d+)?)인', t)
    name_m = re.search(r'([가-힣A-Za-z0-9()（）]{2,10}님)', t)

    if not (date_m and time_m and pax_m and name_m):
        return None

    # 취소 여부
    is_cancel = t.endswith('취소') or '취소' in t.split()[-1:]

    # ── 메뉴 파싱 ──────────────────────────────
    MENU_MAP = {
        '시그니처': '시그', '시그': '시그',
        '스페셜': '스페셜', '스페샬': '스페셜', '스패셜': '스페셜',
        '수패셜': '스페셜', '사페셜': '스페셜',
        '스시': '스시', '수시': '스시',
        '민물': '민물장어', '장어': '민물장어',
        '미정': '미정',
        '의자시그': '시그',  # 의자시그 → 시그 (아기의자는 note로)
    }

    menu = ''
    menu_note = []

    # 혼합 메뉴 감지 (예: 스시2 민물2)
    mixed = re.findall(r'(시그니처|시그|스페셜|스페샬|스시|민물|장어|미정)(\d+)', t)
    if len(mixed) >= 2:
        menu = '+'.join([f"{MENU_MAP.get(m,m)}{n}" for m,n in mixed])
    else:
        for key, val in MENU_MAP.items():
            if key in t:
                menu = val
                if key == '의자시그':
                    menu_note.append('아기의자')
                break
        if not menu:
            menu = '시그'  # 기본값

    # ── 사이드 메뉴 파싱 ──────────────────────
    # 사추 (사시미추가) - 숫자 있으면 그 수, 없으면 인원수
    sa_m = re.search(r'사추(\d+)?', t)
    if sa_m:
        sa_n = sa_m.group(1) if sa_m.group(1) else ''
        menu_note.append(f"사시미추가{sa_n}" if sa_n else "사시미추가")

    # 우추 (우니추가)
    if '우추' in t:
        u_m = re.search(r'우추(\d+)?', t)
        u_n = u_m.group(1) if u_m and u_m.group(1) else ''
        menu_note.append(f"우니추가{u_n}" if u_n else "우니추가")

    # ── 세트 ────────────────────────────────────
    set_m = re.search(r'세트(\d+)', t)
    cset = int(set_m.group(1)) if set_m else 0

    # ── 비고 ────────────────────────────────────
    # 메뉴/사이드/세트/예약정보 이후 남은 텍스트
    note_text = t
    for strip_pat in [
        date_m.group(0), time_m.group(0), pax_m.group(0), name_m.group(0),
        r'[월화수목금토일]', r'시그니처|의자시그|시그|스페셜|스페샬|스시|민물|장어|미정',
        r'사추\d*', r'우추\d*', r'세트\d+', r'취소$'
    ]:
        note_text = re.sub(strip_pat, '', note_text).strip()
    note_text = re.sub(r'\s+', ' ', note_text).strip()

    # 모든 비고 합치기
    all_notes = menu_note[:]
    if note_text:
        all_notes.append(note_text)
    note = ' '.join(all_notes)

    # ── 날짜/시간 ──────────────────────────────
    now = now_kst()
    year = now.year
    month = int(date_m.group(1))
    day   = int(date_m.group(2))

    # 연도 넘김 처리
    # 예) 12월에 2월 예약 입력 → 다음 해 2월로 처리
    if now.month >= 10 and month <= 3:
        year += 1  # 연말에 내년 초 예약

    date_str = f"{year}-{month:02d}-{day:02d}"

    raw_h = int(time_m.group(1))
    hh = raw_h + 12 if 1 <= raw_h <= 9 else raw_h
    time_str = f"{hh:02d}:{time_m.group(2)}"

    pax_f = float(pax_m.group(1))
    adult = int(pax_f)
    child = round((pax_f - adult) * 10)

    return {
        'date': date_str, 'time': time_str,
        'name': name_m.group(1),
        'adult': adult, 'child': child, 'cset': cset,
        'menu': menu, 'note': note,
        'month': month, 'day': day,
        'is_cancel': is_cancel,
    }

@app.post("/api/kakao/ledger")
async def kakao_ledger(request: Request):
    return await handle_ledger(request, store._db, now_kst().date())


@app.post("/api/kakao/auto")
async def kakao_auto(request: Request):
    """
    사용자 발화에서 예약 메시지 감지 → 자동 등록
    """
    import re, time, random

    try:
        body = await request.json()
        utterance = body["userRequest"]["utterance"]
    except:
        return kakao_res("메시지를 읽을 수 없어요.")

    reply = ledger_reply(utterance, now_kst().date()) if isinstance(utterance, str) else None
    if reply is not None:
        return reply

    if isinstance(utterance, str) and (utterance.lstrip().startswith("장부연결") or looks_like_expense(utterance) or looks_like_closing(utterance)):
        return await handle_ledger(request, store._db, now_kst().date())

    parsed = parse_reservation_msg(utterance)

    # 날짜만 있는 경우 → 날짜 예약 조회
    date_only = re.search(r'(\d{1,2})[/월](\d{1,2})', utterance)
    is_date_query = date_only and ('예약' in utterance or '확인' in utterance) and not parsed

    if is_date_query:
        year = now_kst().year
        month, day = int(date_only.group(1)), int(date_only.group(2))
        date_str = f"{year}-{month:02d}-{day:02d}"
        dow = DOW_MAP[datetime(year, month, day).weekday()]
        rsvs = await asyncio.to_thread(store.list_reservations, date_str)
        text = build_rsv_text(rsvs, month, day, dow)
        return kakao_res(text, LINK_BTN)

    # 예약 형식이 아니면 즉시 안내 반환
    if not parsed:
        return kakao_res(
            "안녕하세요 연해주입니다 😊\n원하시는 항목을 선택해주세요.",
            [
                {"label": "📅 오늘 예약 확인", "action": "block", "messageText": "오늘예약확인"},
                {"label": "📋 예약 페이지", "action": "webLink", "webLinkUrl": f"{BASE_URL}/reservation"},
                {"label": "매출 분석", "action": "webLink", "webLinkUrl": "https://yeonhaeju.web.app/#income"}
            ]
        )

    year = now_kst().year
    d = datetime(year, parsed['month'], parsed['day'])
    dow = DOW_MAP[d.weekday()]

    # 파싱 성공 → 취소 처리
    if parsed.get('is_cancel'):
        existing = await asyncio.to_thread(
            store.latest_reservation_by_date_name, parsed['date'], parsed['name']
        )
        if existing:
            await asyncio.to_thread(store.delete_reservation, existing['id'])
            await asyncio.to_thread(store.add_history, store.KAKAO_HISTORY, {
                "action": "취소", "date": existing['date'], "time": existing['time'],
                "name": existing['name'], "adult": existing.get('adult', 0),
                "child": existing.get('child', 0), "menu": existing.get('menu', ''),
                "note": existing.get('note', ''),
            })
            return kakao_res(
                f"🗑️ 예약이 취소되었습니다.\n\n"
                f"📅 {parsed['month']}월 {parsed['day']}일 ({dow}) {fmt_time(existing['time'])}\n"
                f"👤 {existing['name']} {existing['adult']}인",
                LINK_BTN
            )
        return kakao_res(
            "⚠️ 취소할 예약을 찾지 못했어요.\n날짜와 이름을 확인해주세요.",
            LINK_BTN
        )

    child_str = f".{parsed['child']}" if parsed['child'] > 0 else ""
    pax_str = f"{parsed['adult']}{child_str}인"
    slot = "점심" if parsed['time'] < "15:00" else "저녁"

    # 중복/수정 확인
    existing = await asyncio.to_thread(
        store.latest_reservation_by_date_name, parsed['date'], parsed['name']
    )
    if existing:
        # 동일하면 이미 등록됨
        if (existing['time'] == parsed['time'] and existing['adult'] == parsed['adult']
                and existing.get('menu', '') == parsed['menu']):
            return kakao_res(
                f"⚠️ 이미 등록된 예약입니다!\n📅 {parsed['month']}월 {parsed['day']}일 ({dow}) {fmt_time(existing['time'])}\n👤 {existing['name']} {existing['adult']}{'.'+str(existing.get('child',0)) if existing.get('child') else ''}인",
                LINK_BTN
            )
        # 다르면 수정
        await asyncio.to_thread(store.update_reservation, existing['id'], {
            "time": parsed['time'], "adult": parsed['adult'], "child": parsed['child'],
            "cset": parsed['cset'], "menu": parsed['menu'], "note": parsed['note'],
        })
        await asyncio.to_thread(store.add_history, store.KAKAO_HISTORY, {
            "action": "수정", "date": parsed['date'], "time": parsed['time'],
            "name": parsed['name'], "adult": parsed['adult'], "child": parsed['child'],
            "menu": parsed['menu'], "note": parsed['note'],
        })
        return kakao_res(
            f"🔄 예약이 수정되었습니다!\n📅 {parsed['month']}월 {parsed['day']}일 ({dow})\n👤 {parsed['name']} {pax_str}",
            LINK_BTN
        )

    # 새 예약 등록
    new_id = hex(int(time.time()*1000))[2:] + ''.join(random.choices('abcdefghijklmnopqrstuvwxyz', k=4))
    await asyncio.to_thread(store.insert_reservation, {
        "id": new_id, "date": parsed['date'], "time": parsed['time'], "name": parsed['name'],
        "adult": parsed['adult'], "child": parsed['child'], "cset": parsed['cset'],
        "menu": parsed['menu'], "note": parsed['note'],
    })
    await asyncio.to_thread(store.add_history, store.KAKAO_HISTORY, {
        "action": "추가", "date": parsed['date'], "time": parsed['time'],
        "name": parsed['name'], "adult": parsed['adult'], "child": parsed['child'],
        "menu": parsed['menu'], "note": parsed['note'],
    })

    lines = [
        "✅ 예약이 등록되었습니다!",
        "",
        f"📅 {parsed['month']}월 {parsed['day']}일 ({dow}) {fmt_time(parsed['time'])} {slot}",
        f"👤 {parsed['name']}",
        f"👥 {pax_str}",
    ]
    if parsed['menu']: lines.append(f"🍽️ {parsed['menu']}")
    if parsed['note']: lines.append(f"📌 {parsed['note']}")

    return kakao_res("\n".join(lines), LINK_BTN)

# ═══════════════════════════════════════════════
#  네이버 예약 Gmail 자동 동기화
# ═══════════════════════════════════════════════
def get_gmail_service():
    """Gmail API 서비스 객체 생성"""
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials(
        token=None,
        refresh_token=os.environ.get("GMAIL_REFRESH_TOKEN"),
        client_id=os.environ.get("GMAIL_CLIENT_ID"),
        client_secret=os.environ.get("GMAIL_CLIENT_SECRET"),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=["https://www.googleapis.com/auth/gmail.readonly"]
    )
    return build("gmail", "v1", credentials=creds)

def parse_naver_email(subject: str, body: str):
    """네이버 예약 이메일 파싱 — 확정/취소/변경 구분 후 예약 정보 추출"""
    import re

    if "확정" in subject:
        action = "confirm"
    elif "취소" in subject:
        action = "cancel"
    elif "변경" in subject:
        action = "change"
    else:
        if "확정" in body:
            action = "confirm"
        elif "취소" in body:
            action = "cancel"
        elif "변경" in body:
            action = "change"
        else:
            return None  # 접수는 무시

    if action == "change":
        new_section = body[body.find("신규예약내역"):] if "신규예약내역" in body else body
        rsv_num_m = re.search(r'예약번호\s+(\d+)', new_section)
    else:
        rsv_num_m = re.search(r'예약번호\s+(\d+)', body)

    if not rsv_num_m:
        return None
    rsv_num = rsv_num_m.group(1)

    name_m = re.search(r'예약자명\s+([^\s\n]+님)', body)
    name = name_m.group(1) if name_m else "네이버예약"

    dt_m = re.search(
        r'이용일시\s+(\d{4})\.(\d{2})\.(\d{2})\.\([가-힣]\)\s+(오전|오후)\s+(\d{1,2}):(\d{2}),\s*(\d+)명',
        body
    )
    if not dt_m:
        return None

    year, month, day = dt_m.group(1), dt_m.group(2), dt_m.group(3)
    ampm  = dt_m.group(4)
    hour  = int(dt_m.group(5))
    minute = dt_m.group(6)
    pax   = int(dt_m.group(7))

    if ampm == "오후" and hour != 12:
        hour += 12
    elif ampm == "오전" and hour == 12:
        hour = 0

    date_str = f"{year}-{month}-{day}"
    time_str = f"{hour:02d}:{minute}"

    menu = ""
    prod_m = re.search(r'예약상품\s+(.+)', body)
    if prod_m:
        prod = prod_m.group(1)
        if "시그니처" in prod or "시그" in prod:
            menu = "시그"
        elif "스시" in prod:
            menu = "스시"
        elif "스페셜" in prod:
            menu = "스페셜"

    return {
        "action":   action,
        "rsv_num":  rsv_num,
        "date":     date_str,
        "time":     time_str,
        "name":     name,
        "adult":    pax,
        "child":    0,
        "cset":     0,
        "menu":     menu,
        "note":     "네이버예약",
    }

def _extract_email_body(payload):
    """재귀적으로 이메일 본문 추출"""
    import base64, re
    if "parts" in payload:
        for part in payload["parts"]:
            if part["mimeType"] == "text/plain":
                data = part["body"].get("data", "")
                if data:
                    return base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
        for part in payload["parts"]:
            if part["mimeType"] == "text/html":
                data = part["body"].get("data", "")
                if data:
                    html = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
                    text = re.sub(r'<[^>]+>', ' ', html)
                    text = re.sub(r'&nbsp;', ' ', text)
                    text = re.sub(r'&gt;', '>', text)
                    text = re.sub(r'\s+', ' ', text)
                    return text
        for part in payload["parts"]:
            result = _extract_email_body(part)
            if result:
                return result
    elif "body" in payload:
        data = payload["body"].get("data", "")
        if data:
            import base64 as b64
            return b64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
    return ""

def _sync_naver_gmail_sync():
    """Gmail에서 네이버 예약 이메일을 읽어 Firestore에 동기화 (블로킹)."""
    import re
    service = get_gmail_service()

    query = '네이버 예약 newer_than:3d'
    result = service.users().messages().list(userId="me", q=query, maxResults=50).execute()
    messages = result.get("messages", [])
    if not messages:
        print("📭 새 네이버 예약 이메일 없음")
        return

    added = updated = deleted = skipped = 0

    for msg in messages:
        email_id = msg["id"]
        if store.gmail_log_has(email_id):
            skipped += 1
            continue

        detail = service.users().messages().get(userId="me", id=email_id, format="full").execute()
        headers = detail["payload"].get("headers", [])
        subject = next((h["value"] for h in headers if h["name"] == "Subject"), "")
        body = _extract_email_body(detail["payload"])

        parsed = parse_naver_email(subject, body)
        if not parsed:
            store.add_gmail_log(email_id, "skip")
            skipped += 1
            continue

        rsv_id = f"naver_{parsed['rsv_num']}"

        if parsed["action"] == "confirm":
            existed = store.reservation_exists(rsv_id)
            store.upsert_reservation({
                "id": rsv_id, "date": parsed["date"], "time": parsed["time"],
                "name": parsed["name"], "adult": parsed["adult"], "child": 0,
                "cset": 0, "menu": parsed["menu"], "note": parsed["note"],
            })
            if existed:
                updated += 1
            else:
                store.add_history(store.NAVER_HISTORY, {
                    "action": "추가", "rsv_id": rsv_id, "date": parsed["date"],
                    "time": parsed["time"], "name": parsed["name"],
                    "adult": parsed["adult"], "menu": parsed["menu"],
                })
                added += 1

        elif parsed["action"] == "cancel":
            old = store.get_reservation(rsv_id)
            if old:
                store.add_history(store.NAVER_HISTORY, {
                    "action": "취소", "rsv_id": rsv_id, "date": old["date"],
                    "time": old["time"], "name": old["name"],
                    "adult": old["adult"], "menu": old.get("menu", ""),
                })
            store.delete_reservation(rsv_id)
            deleted += 1

        elif parsed["action"] == "change":
            cancel_section = body[body.find("취소내역"):] if "취소내역" in body else ""
            cancel_nums = re.findall(r'예약번호\s+(\d+)', cancel_section)
            for cnum in cancel_nums:
                old_id = f"naver_{cnum}"
                old = store.get_reservation(old_id)
                if old:
                    store.add_history(store.NAVER_HISTORY, {
                        "action": "변경", "rsv_id": rsv_id, "date": parsed["date"],
                        "time": parsed["time"], "name": parsed["name"],
                        "adult": parsed["adult"], "menu": parsed["menu"],
                        "old_date": old["date"], "old_time": old["time"],
                        "old_adult": old["adult"],
                    })
                    store.delete_reservation(old_id)
                    deleted += 1
                    print(f"🔄 변경으로 인한 취소 처리: {old_id}")

        store.add_gmail_log(email_id, parsed["action"], rsv_id)

    print(f"✅ 네이버 예약 동기화: 추가 {added} / 수정 {updated} / 삭제 {deleted} / 스킵 {skipped}")

async def sync_naver_gmail():
    """Gmail 동기화 (이벤트 루프를 막지 않도록 스레드에서 실행)."""
    try:
        await asyncio.to_thread(_sync_naver_gmail_sync)
    except Exception as e:
        print(f"❌ Gmail 동기화 오류: {e}")

# ── 확인용 API ──────────────────────────────
@app.get("/api/naver-sync")
async def manual_sync():
    """수동 동기화 (테스트용)"""
    await sync_naver_gmail()
    return {"ok": True, "message": "동기화 완료"}

@app.get("/api/naver-history")
async def get_naver_history(limit: int = 10):
    return await asyncio.to_thread(store.list_history, store.NAVER_HISTORY, limit)

@app.get("/api/kakao-history")
async def get_kakao_history(limit: int = 10):
    return await asyncio.to_thread(store.list_history, store.KAKAO_HISTORY, limit)

# ═══════════════════════════════════════════════
#  백업 — 예약 전체 JSON 다운로드
# ═══════════════════════════════════════════════
@app.get("/api/backup")
async def backup_download():
    data = await asyncio.to_thread(store.list_reservations, None)
    now = datetime.now(timezone(timedelta(hours=9))).strftime("%Y%m%d_%H%M")
    content = json.dumps(data, ensure_ascii=False, indent=2)
    return Response(
        content=content,
        media_type="application/json",
        headers={"Content-Disposition": f"attachment; filename=reservation_backup_{now}.json"}
    )

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
