"""Link exact Kakao commands to the authenticated dashboard without reading the ledger."""

from __future__ import annotations

import re
from datetime import date, timedelta


_COMMAND = re.compile(
    r"(?:(?P<current>이번\s*달)|(?P<previous>지난\s*달)|"
    r"(?:(?P<year>[1-9][0-9]{3})\s*년\s*)?(?P<month>0?[1-9]|1[0-2])\s*월)?\s*"
    r"(?:(?P<income>(?:AI\s*)?매출(?:\s*분석)?)|"
    r"(?P<monthly>(?:월별\s*)?손익(?:\s*분석)?)|"
    r"(?P<costs>비용\s*분석)|(?P<overview>장부))",
    re.IGNORECASE | re.ASCII,
)
_TITLES = {
    "income": "매출 분석",
    "monthly": "월별 손익",
    "costs": "비용 분석",
    "overview": "장부",
}


def ledger_reply(utterance: str, today: date) -> dict | None:
    """Pass the restaurant's local date. Return None to continue reservation handling."""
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

