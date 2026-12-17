"""Split closing reports and parse each day without ledger or network access.

Keep in sync with src/closing.ts. Only commit when sale exists AND both lists
(errors and warnings) are empty. Authorization and deduplication live upstream.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date


_ALIASES = {
    "reported": ["총매출액", "총매출"],
    "card": ["카드매출", "카드"],
    "zeroPay": ["제로페이"],
    "transfer": ["계좌이체", "계좌", "이체"],
    "cash": ["현금매출", "현금"],
    "lunch": ["점심매출", "점심"],
    "dinner": ["저녁매출", "저녁"],
    "group": ["2층단체", "이층단체", "단체"],
    "extra": ["추가메뉴"],
    "liquor": ["주류"],
    "sake": ["사케매출", "사케"],
    "wine": ["룸와인", "와인매출", "와인"],
    "cumulative": ["누적매출", "누적"],
    "prepayments": ["선결제"],
}
_LABELS = {s: key for key, values in _ALIASES.items() for s in values}
_PATTERN = "|".join(" ?".join(s) for s in sorted(_LABELS, key=len, reverse=True))
_FIELD = re.compile("^(" + _PATTERN + ") *[:=]? *(.*)$")
_BOUNDARY = re.compile("(?:^| )(" + _PATTERN + ")(?=$|[ :=₩0-9+-])")
_HEADER = re.compile(
    r"^((?:20)?[0-9]{2})[./-]([0-9]{1,2})[./-]([0-9]{1,2})\.?"
    r"(?:\(([일월화수목금토])(?:요일)?\)|([일월화수목금토])(?:요일)?)?$"
)
_OUTLET = re.compile(r"^(?:연해주|\(연해주\)|\[연해주\])|(?:연해주|\(연해주\)|\[연해주\])$")
_EMPTY = ("", "-", "없음")
_TYPES = {"sake": "사케", "wine": "와인"}

# Detect the original line headings as well as headings in a paste whose
# line breaks Kakao folded into spaces. Recheck with the daily parser below.
_STORE = r"(?:연 *해 *주|\( *연 *해 *주 *\)|\[ *연 *해 *주 *\])"
_REPORT_START = re.compile(
    rf"(?<!\S)(?:{_STORE} *)?(?:20)?[0-9]{{2}} *"
    r"(?:[./-] *[0-9]{1,2} *[./-] *[0-9]{1,2}|년 *[0-9]{1,2} *월 *[0-9]{1,2} *일)\.?"
    r"(?: *(?:\( *[일월화수목금토] *(?:요일)? *\)|[일월화수목금토](?:요일)?))?"
    rf"(?: *{_STORE})?(?=$| *(?:총 *매 *출|카 *드|점 *심|저 *녁|현 *금|제 *로 *페 *이|계 *좌|매 *출 *합))",
    re.MULTILINE,
)
_INCOMPLETE_HEADING = re.compile(
    rf"^(?:{_STORE} *)?(?:[0-9]{{1,4}} *[./년-] *)?[0-9]{{1,2}} *[./월-] *[0-9]{{1,3}}[일.]?"
    rf"(?: *\(?[일월화수목금토](?:요일)?\)?)?(?: *{_STORE})?(?=$| *총 *매 *출)",
    re.MULTILINE,
)
_DIVIDER = re.compile(
    r"(?:[-─=]{3,}(?: *[0-9]{4}년 *[0-9]{1,2}월 *[0-9]{1,2}일(?: *[일월화수목금토]요일)? *[-─=]{3,})?|[•·*]{3,})"
)
_CHAT_PREFIX = re.compile(
    r"^(?:\[[^\]\n]{1,80}\] *\[(?:(?:오전|오후) *)?[0-9]{1,2}:[0-9]{2}\]|"
    r"[0-9]{4}(?:\. *[0-9]{1,2}\. *[0-9]{1,2}\.?|년 *[0-9]{1,2}월 *[0-9]{1,2}일) *"
    r"(?:오전|오후) *[0-9]{1,2}:[0-9]{2},? *[^:\n]{1,80} *:) *"
)


def _lines(text: str) -> list[str]:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub("[\u200b\ufeff]", "", text)
    text = re.sub("[−–—]", "-", text)
    return [" ".join(line.split()) for line in re.split(r"\r\n?|[\n\u2028\u2029]", text)]


def _compact_date(line: str) -> str:
    compact = _OUTLET.sub("", line.replace(" ", ""))
    return re.sub(r"^([0-9]+)년([0-9]+)월([0-9]+)일", r"\1-\2-\3", compact)


def split_closings(text: str) -> list[str]:
    """Never discard a prefix or reinterpret a date inside a note as a new day."""
    lines = [_CHAT_PREFIX.sub("", line) for line in _lines(text)]
    body = "\n".join(line for line in lines if line and not _DIVIDER.fullmatch(line))
    starts = []
    for match in _REPORT_START.finditer(body):
        offset = match.start()
        if offset and body[offset - 1] != "\n":
            # Flat pastes have an amount, quantity, or blank trailing field
            # before the next date and a financial label after it.
            if body[match.end():match.end() + 1] in ("", "\n"):
                continue
            if not re.search(r"(?:[0-9원병잔-]|없음|누적|와인|사케|추가메뉴)$", body[max(0, offset - 10):offset - 1]):
                continue
        if _HEADER.fullmatch(_compact_date(match[0])):
            starts.append(match)
    # Keep malformed dates separate so a duplicate day cannot swallow them.
    offsets = {match.start() for match in starts}
    starts.extend(match for match in _INCOMPLETE_HEADING.finditer(body) if match.start() not in offsets)
    starts.sort(key=lambda match: match.start())
    if len(starts) < 2 or starts[0].start() != 0:
        return [text]
    ends = [match.start() for match in starts[1:]] + [len(body)]
    return [match[0] + "\n" + body[match.end():end].strip() for match, end in zip(starts, ends)]


def _unfold(lines: list[str]) -> tuple[list[str], set[str]]:
    """Only restore line breaks for a dated report. Preserve all slices."""
    fields = set()
    parts = []
    dated = False
    for line in lines:
        cuts = [0]
        for match in _BOUNDARY.finditer(line):
            at = match.start()
            if at and line[at - 1] in "잔병" and (at == 1 or line[at - 2] == " "):
                continue
            fields.add(_LABELS[match[1].replace(" ", "")])
            if at:
                cuts.append(at)
        for start, end in zip(cuts, cuts[1:] + [len(line)]):
            chunk = line[start:end].strip()
            if _HEADER.match(_compact_date(chunk)):
                dated = True
            parts.append(chunk)
    if dated and {"reported", "lunch", "dinner"}.issubset(fields):
        return parts, fields
    return lines, fields


def looks_like_closing(text: str) -> bool:
    """Route even malformed reports away from the reservation date handler."""
    if not isinstance(text, str):
        return False
    lines, fields = _unfold(_lines(text[:8000]))
    for line in lines:
        match = _FIELD.match(line)
        if match:
            fields.add(_LABELS[match[1].replace(" ", "")])
    return (
        "reported" in fields and len(fields) >= 2
        or ({"lunch", "dinner"}.issubset(fields) and len(fields) >= 3
            and any(_HEADER.match(_compact_date(line)) for line in lines))
    )


def _won(text: str) -> int | None:
    match = re.fullmatch(r"₩? *([0-9]{1,12}|[0-9]{1,3}(?:,[0-9]{3}){1,3}) *원?", text)
    return int(match[1].replace(",", "")) if match else None


def _prepayments(text: str) -> list[int] | None:
    if text in _EMPTY or _won(text) == 0:
        return []
    parts = re.split(r"(?=[+-])", text)
    if parts and parts[0] == "":
        parts.pop(0)
    if len(parts) > 32:
        return None
    values = []
    for part in parts:
        n = _won(re.sub(r"^[+-]", "", part).strip())
        if not n:
            return None
        values.append(-n if part.startswith("-") else n)
    return values


def _drinks(text: str, kind: str) -> list[dict] | None:
    """Preserve grades/vintages. A multi-digit count needs an explicit 병 or 잔."""
    text = re.sub(r"^(?:판매내역|판매|내역) *[:=]? *", "", text)
    text = re.sub(r"(잔|병) +(사케|와인)", r"\1\2", text)
    text = re.sub(r"([0-9]) +([잔병])(?=$|[ ,/;·])", r"\1\2", text)
    text = re.sub(r" [xX*×] *(?=[0-9])", " ", text)
    words = re.sub(r"([,/;·])", r" \1 ", text).split()
    result = []
    name = []
    unit = None
    for i, token in enumerate(words):
        if len(token) > 90:
            return None
        if token in (",", "/", ";", "·"):
            if name or unit:
                return None
            continue
        marker = re.fullmatch(r"(잔|병)(사케|와인)?", "잔" if token == "잔술" else token)
        if marker:
            if name or unit or (marker[2] and marker[2] != kind):
                return None
            unit = marker[1]
            continue
        count = re.fullmatch(r"(.*?)([0-9]+)([병잔]?)", token)
        following = words[i + 1] if i + 1 < len(words) else ""
        if not count or (not count[3] and re.fullmatch(r"[0-9]+[병잔]?", following)):
            name.append(token)
            continue
        if count[1]:
            name.append(re.sub(r"[xX*×]$", "", count[1]))
        title = " ".join(name).strip()
        qty = int(count[2])
        explicit = count[3]
        numeric_wine = kind == "와인" and re.fullmatch(r"[0-9]{4}", title)
        if (
            not title or (not any(c.isalpha() for c in title) and not numeric_wine)
            or re.search(r"[+=<>]|[-.]$", title)
            or len(title) > 80 or len(count[2]) > 3 or not qty or (not explicit and qty > 9)
            or (explicit and unit and unit != explicit)
        ):
            return None
        result.append({"name": title, "qty": qty, "unit": explicit or unit or "병", "type": kind})
        name = []
        unit = None
    return result if result and not name and not unit else None


def _invalid(message: str) -> dict:
    return {"sale": None, "errors": [message], "warnings": []}


def parse_closing(text: str) -> dict:
    if not isinstance(text, str) or not text.strip():
        return _invalid("마감 보고를 붙여넣어 주세요.")
    if len(text) > 8000 or "\0" in text:
        return _invalid("한 번에 하루치 보고만 8,000자 이내로 입력하세요.")
    text = re.sub(r"(^|[\s,;/·])잔 *(사케|와인) *\(잔술\)", r"\1잔\2", unicodedata.normalize("NFKC", text))
    text = re.sub(r"(^|[\s,;/·])잔 +술(?=\s)", r"\1잔술", text)
    lines, _ = _unfold(_lines(text))
    if len(lines) > 160:
        return _invalid("한 번에 하루치 보고만 입력하세요.")
    errors, warnings = [], []
    closing = {
        "reported": 0, "card": 0, "zeroPay": 0, "transfer": 0, "prepayments": [],
        "cumulative": None, "drinks": [],
    }
    sale = {
        "date": "", "lunch": 0, "dinner": 0, "group": 0, "extra": 0, "liquor": 0,
        "sake": 0, "wine": 0, "cash": 0, "note": "",
        "pos": None, "offPos": None, "cardAdjustment": None, "closing": closing,
    }
    seen = set()
    section = None
    for index, line in enumerate(lines, 1):
        if not line:
            continue
        where = f"{index}번째 줄"
        compact = _compact_date(line)
        if not compact:
            continue
        stamp = _HEADER.match(compact)
        if stamp:
            section = None
            try:
                dt = date(2000 + int(stamp[1][-2:]), int(stamp[2]), int(stamp[3]))
            except ValueError:
                errors.append(where + "의 날짜가 유효하지 않습니다.")
                continue
            if sale["date"]:
                errors.append("날짜가 여러 번 나옵니다. 하루치 보고만 입력하세요.")
                continue
            sale["date"] = dt.isoformat()
            weekday = stamp[4] or stamp[5]
            if weekday and weekday != "월화수목금토일"[dt.weekday()]:
                errors.append(where + "의 날짜와 요일이 다릅니다.")
            continue

        match = _FIELD.match(line)
        key = _LABELS[match[1].replace(" ", "")] if match else None
        raw = match[2] if match else line
        marked = re.match(r"^(?:잔|병) *(사케|와인)", line)
        kind = _TYPES.get(key) if key else (marked[1] if marked else section or ("사케" if line.startswith("잔술 ") else None))
        section = None
        if kind and (raw in _EMPTY or re.fullmatch(r"(?:판매내역|판매|내역) *[:=]?", raw)):
            section = kind
            continue
        if kind and (not key or _won(raw) is None):
            items = _drinks(raw, kind)
            if not items:
                warnings.append(where + "의 " + kind + " 내역을 확인하세요. 품명 뒤에 수량과 병 또는 잔을 적어 주세요.")
            elif len(closing["drinks"]) + len(items) > 32:
                errors.append("주류 판매 내역은 32개까지 입력할 수 있습니다.")
            else:
                closing["drinks"].extend(items)
            section = kind
            continue
        if not key:
            warnings.append(where + "에서 항목을 알아보지 못했습니다.")
            continue
        if key in seen:
            errors.append(where + "에 " + _ALIASES[key][0] + " 항목이 중복됐습니다.")
            continue
        seen.add(key)
        if key == "prepayments":
            values = _prepayments(raw)
            if values is None:
                errors.append(where + "의 선결제는 금액마다 + 또는 - 기호를 붙여 주세요.")
            else:
                closing["prepayments"] = values
            continue
        if key == "cumulative" and raw in _EMPTY:
            continue
        amount = 0 if raw in _EMPTY and key != "reported" else _won(raw)
        if amount is None:
            errors.append(where + "의 금액을 원 단위 숫자로 적어 주세요.")
            continue
        if key in closing:
            closing[key] = amount
        else:
            sale[key] = amount
    if not sale["date"]:
        if not any("날짜" in m for m in errors):
            errors.insert(0, "연도와 월, 일이 있는 날짜를 적어 주세요.")
        return {"sale": None, "errors": errors, "warnings": warnings}

    for key, title in (("reported", "총매출"), ("lunch", "점심"), ("dinner", "저녁")):
        if key not in seen:
            errors.append(title + " 항목이 없습니다.")
    if "reported" in seen:
        total = closing["reported"]
        if total != sale["lunch"] + sale["dinner"] + sale["wine"]:
            errors.append("총매출과 점심·저녁·룸 와인 합계가 다릅니다.")
        if not seen.intersection({"cash", "card", "zeroPay", "transfer"}):
            warnings.append("결제 금액이 없습니다. 카드·제로페이·계좌이체·현금을 확인하세요.")
        elif total != closing["card"] + closing["zeroPay"] + closing["transfer"] + sale["cash"]:
            warnings.append("총매출과 카드·제로페이·계좌이체·현금 합계가 다릅니다.")
        if closing["cumulative"] is not None and closing["cumulative"] < total:
            warnings.append("누적 매출이 당일 총매출보다 적습니다.")
        if max(sale[k] for k in ("group", "extra", "liquor", "sake")) > total:
            warnings.append("총매출보다 큰 세부 매출이 있습니다.")
    for key, kind in _TYPES.items():
        has_items = any(d["type"] == kind for d in closing["drinks"])
        if has_items and not sale[key]:
            warnings.append(kind + " 판매 내역이 있습니다. 매출액이 0원인지 확인하세요.")
        if not has_items and sale[key]:
            warnings.append(kind + " 매출이 있습니다. 판매 품명과 수량을 확인하세요.")
    # Each sale is retained. The ledger combines quantities by product and serving unit.
    return {"sale": sale, "errors": errors, "warnings": warnings}
