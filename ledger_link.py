"""Link exact Kakao commands to the authenticated dashboard without reading the ledger."""

from __future__ import annotations

import re
from datetime import date, timedelta


_COMMAND = re.compile(
    r"(?:(?P<current>이번\s*달)|(?P<previous>지난\s*달)|"
    r"(?:(?P<year>[1-9][0-9]{3})\s*년\s*)?(?P<month>0?[1-9]|1[0-2])\s*월)?\s*"
    r"(?:(?P<income>(?:AI\s*)?매출(?:\s*분석)?)|"
    r"(?P<monthly>(?:월별\s*)?손익(?:\s*분석)?)|"
    r"(?P<costs>비용\s*분석)|(?P<expenses>지출\s*내역)|(?P<ingredients>식자재\s*분석)|"
    r"(?P<drinks>사케\s*[·ㆍ]?\s*와인(?:\s*판매)?)|(?P<overview>장부))",
    re.IGNORECASE | re.ASCII,
)
_TITLES = {
    "income": "매출 분석",
    "monthly": "월별 손익",
    "costs": "비용 분석",
    "expenses": "지출 내역",
    "ingredients": "식자재 분석",
    "drinks": "사케·와인 판매",
    "overview": "장부",
}


def ledger_reply(utterance: str, today: date) -> dict | None:
    """Pass the restaurant's local date. Return None to continue reservation handling."""
    if re.fullmatch(r"(?:지출|지출\s*등록|지출\s*도움말|인건비(?:\s*등록|\s*도움말)?|장부\s*도움말)", utterance.strip()):
        text = ("연해주 장부 사용법\n"
                "지출 직원식사 32000\n지출 미조수산 광어 3kg 102000\n"
                "날짜를 빼면 오늘로 봅니다. 금액은 맨 끝에 원으로 적고 10분 안에 저장을 눌러 주세요.\n"
                "인건비는 한 줄에 한 명씩 적고 계좌번호는 빼세요.\n인건비\n김가람 250만원\n이하늘 1,800,000\n"
                "마감은 날짜부터 누적까지 보내세요.\n"
                "지출 내역 · 매출 분석 · 식자재 분석 · 월별 손익\n"
                "https://yeonhaeju.web.app/#guide")
        return {"version": "2.0", "template": {"outputs": [{"simpleText": {"text": text}}]}}
    match = _COMMAND.fullmatch(utterance.strip())
    if not match:
        return None

    month = None
    if match["current"]:
        month = today
    elif match["previous"]:
        month = today.replace(day=1) - timedelta(days=1)
    elif match["month"]:
        number = int(match["month"])
        # A month without a year refers to its most recent occurrence.
        year = int(match["year"]) if match["year"] else today.year - (number > today.month)
        month = date(year, number, 1)

    page = match.lastgroup
    title = _TITLES[page]
    query = f"?month={month:%Y-%m}" if month else ""
    period = f"{month.year}년 {month.month}월 " if month else ""
    card = {
        "title": f"연해주 {period}{title}",
        "description": "로그인하면 확인할 수 있어요.",
        "buttons": [{
            "label": f"{title} 보기",
            "action": "webLink",
            "webLinkUrl": f"https://yeonhaeju.web.app/{query}#{page}",
        }],
    }
    return {"version": "2.0", "template": {"outputs": [{"basicCard": card}]}}
