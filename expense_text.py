"""Parse explicit Korean expense commands for review. No I/O or ledger writes."""
from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal


_PREFIX = re.compile(r"^지출(?: *등록)?(?: *: *| +|$)")
_DATE = re.compile(
    r"^(?:(?P<relative>오늘|어제)|"
    r"(?:(?P<year>(?:20)?[0-9]{2})(?P<sep>[./-]))?(?P<month>[0-9]{1,2})"
    r"(?(sep)(?P=sep)|[./-])(?P<day>[0-9]{1,2})\.?|"
    r"(?:(?P<yy>(?:20)?[0-9]{2}) *년 *)?(?P<mm>[0-9]{1,2}) *월 *(?P<dd>[0-9]{1,2}) *일)(?: |$)"
)
_NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,3}|[0-9]{1,12})"
_TOTAL = re.compile(
    rf"(?:^| )₩? *(?P<main>{_NUMBER}(?:\.[0-9]{{1,4}})?)"
    r"(?: *(?P<scale>만|천)(?: *(?P<tail>[0-9]{1,4})(?P<thousand>천)?)?)? *원?$"
)
_QUANTITY = re.compile(
    r"(?:^| )(?P<qty>[0-9]{1,9}(?:\.[0-9]{1,4})?) *"
    r"(?P<unit>kg|g|l|ml|ea|box|키로|킬로|킬로그램|그램|리터|개|마리|팩|봉|봉지|박스|병|판|단|통|포|장|묶음|망|상자|캔)?$",
    re.IGNORECASE,
)
_UNITS = {"kg": "kg", "g": "g", "키로": "kg", "킬로": "kg", "킬로그램": "kg", "그램": "g",
          "l": "L", "리터": "L", "ml": "mL", "ea": "개", "box": "박스"}
_MIJO = {"광": "광어", "돔": "참돔", "농": "농어", "강도": "강도다리", "방": "방어"}

# Keep the canonical names in sync with src/model.ts and isValidExpense.
_RENT = "임대/공과금"
_CATEGORIES = {
    "식자재": "식재료", "인건비": "", "주류": "", _RENT: "임대공과금 임대료 공과금",
    "구독료": "구독", "통신비": "", "비품/집기": "비품집기 비품 집기 소모품",
    "복리후생": "복지", "세금/사대보험": "세금 사대보험 4대보험",
    "광고/마케팅": "광고 마케팅 광고비", "수리/유지보수": "수리 수리비 유지보수",
    "이자/상환": "이자 상환", "기타": "",
}
_LABELS = {name: key for key, aliases in _CATEGORIES.items() for name in [key, *aliases.split()]}
_KINDS = {"고정": "고정비", "변동": "변동비", "고정비": "고정비", "변동비": "변동비"}
_RENT_FIXED = {"월세", "임대료", "관리비", "임차료"}
_RENT_VARIABLE = {"공과금", "수도", "수도세", "수도료", "수도요금", "전기", "전기세", "전기료", "전기요금",
                  "도시가스", "도시가스요금", "가스", "가스비", "가스요금"}
_FOOD = {"광어", "참돔", "농어", "강도다리", "방어", "전복", "연어", "참치", "레몬", "쌀", "계란", "달걀", "채소"}
_STAFF = {"직원식사", "직원식대", "직원밥", "직원식비", "직원점심", "직원저녁", "직원간식", "직원회식",
          "사장식사", "대표식사", "회식", "식대", "식비", "간식", "간식비", "회식비", "직원회식비"}
_INVALID = re.compile(
    r"예약|매출|누적|선결제|마감보고|합계|소계|총액|반품|환불|결제취소|"
    r"(?:^| )(?:지출|등록|도움말|내역|저장|확인|취소|카드|현금|계좌이체|제로페이|오늘|어제|내일|그제|그저께|"
    r"지난달|다음달|이번달|모레|작년)(?: |$)|"
    r"[0-9]+ *[년월일시:]|[0-9][./-][0-9]|[0-9] *(?:만|천|원|명|인분)|[0-9]{4}|₩"
)
_FORMAT = "‘지출’ 뒤에 내용과 총지출액을 한 줄에 적어 주세요."
_AMOUNT_HINT = "맨 끝에 실제 지출한 총액 하나를 원 단위로 적어 주세요."

# Preserve tabs in payroll tables until the labeled columns have been selected.
_PAYROLL = re.compile(r"^(?:지출(?:[ \t]*등록)?[ \t:]+)?인건비(?:[ \t]*등록)?(?:[ \t]*:[ \t]*|[ \t]+|$)")
_PAY_TYPES = {"월급", "급여", "알바비", "일당", "일급", "주급", "상여금", "보너스", "퇴직금", "수당", "인센티브"}
_PERSON = {"이름", "성명", "직원명", "직원", "사원명"}
_NET_PAY = {"실지급액", "실수령액", "차인지급액"}
_PAY_COLUMNS = [_NET_PAY, {"지급액", "금액"}, {"급여", "월급"}]
_PAY_DATES = {"날짜", "지급일", "지급일자", "일자"}
_PAY_KINDS = {"유형", "지급유형", "구분", "항목"}
_SUM_LABELS = {"합계", "총계", "총합계"}
_PAY_HINT = "이름과 실제 지급액을 한 줄에 한 명씩 적어 주세요."
_PRIVATE_LABEL = re.compile(
    r"계좌|통장|은행|카드번호|예금주|주민|주번|등록번호|생년|전화|휴대폰|핸드폰|연락처|주소|"
    r"이메일|여권|신분증|bank|account|phone|passport|@",
    re.IGNORECASE,
)
_PRIVATE_NUMBER = re.compile(
    r"[0-9]{10,}|[0-9]{6}-[0-9]{7}|(?:[0-9]{2,6}[-.]){2,}[0-9]{3,}|0[0-9]{1,2} [0-9]{3,4} [0-9]{4}"
)


def _date_prefix(line: str, today: date) -> tuple[date | None, str]:
    match = _DATE.match(line)
    if not match:
        return None, line
    if match["relative"]:
        day = today - timedelta(days=int(match["relative"] == "어제"))
    else:
        year = match["year"] or match["yy"] or str(today.year)
        try:
            day = date(int("20" + year if len(year) == 2 else year),
                       int(match["month"] or match["mm"]), int(match["day"] or match["dd"]))
        except ValueError:
            raise ValueError("지출 날짜를 확인해 주세요. 예) 26/12/16") from None
    if day > today:
        raise ValueError("미래 날짜는 등록할 수 없어요. 작년 지출이면 연도도 적어 주세요.")
    return day, line[match.end():]


def _amount(line: str) -> tuple[int, str]:
    match = _TOTAL.search(line)
    if not match:
        raise ValueError(_AMOUNT_HINT)
    scale = {None: 1, "천": 1000, "만": 10000}[match["scale"]]
    main = Decimal(match["main"].replace(",", ""))
    tail = int(match["tail"] or 0) * (1000 if match["thousand"] else 1)
    if tail >= scale or ("." in match["main"] and (scale == 1 or match["tail"])):
        raise ValueError(_AMOUNT_HINT)
    amount = main * scale + tail
    if not 0 < amount <= 999_999_999_999 or int(amount) != amount:
        raise ValueError("지출액은 1원 이상, 999,999,999,999원 이하로 적어 주세요.")
    return int(amount), line[:match.start()].strip()


def looks_like_payroll(text: str) -> bool:
    if not isinstance(text, str):
        return False
    first = unicodedata.normalize("NFKC", text).replace("\u200b", "").replace("\ufeff", "").lstrip()
    return bool(first and _PAYROLL.match(first.splitlines()[0]))


def _pay_columns(cells: list[str]) -> dict[str, int] | None:
    labels = [cell.replace(" ", "").removesuffix("(원)") for cell in cells]
    if not _PERSON.intersection(labels):
        return None

    def locate(names):
        found = [i for i, label in enumerate(labels) if label in names]
        if len(found) > 1:
            raise ValueError("이름과 실제 지급액 열을 하나씩만 남겨 주세요.")
        return found[0] if found else None

    # Never fall back to gross pay when the net value is missing or malformed.
    if any("만원" in col or "천원" in col or
           (col.startswith(("실지급", "실수령", "차인지급")) and col not in _NET_PAY) for col in labels):
        raise ValueError("금액 열 제목은 ‘실지급액’으로 쓰고 실제 금액은 원으로 적어 주세요.")
    money = next((locate(names) for names in _PAY_COLUMNS if names.intersection(labels)), None)
    if money is None:
        raise ValueError("실지급액 또는 금액 열을 확인해 주세요.")
    result = {"name": locate(_PERSON), "amount": money, "date": locate(_PAY_DATES), "type": locate(_PAY_KINDS)}
    return {key: index for key, index in result.items() if index is not None}


def _pay_amount(value: str) -> int:
    amount, extra = _amount(value)
    if extra:
        raise ValueError("실제 지급액 하나만 적어 주세요.")
    return amount


def _pay_fields(value: str) -> tuple[str, str, int]:
    words = value.split()
    if not words:
        raise ValueError(_PAY_HINT)
    kind = "월급"
    if words[0] in _PAY_TYPES:
        kind = words.pop(0)
    elif len(words) > 1 and words[1] in _PAY_TYPES:
        kind = words.pop(1)
    elif words[-1] in _PAY_TYPES:
        kind = words.pop()
    if len(words) < 2:
        raise ValueError(_PAY_HINT)
    return words[0], kind, _pay_amount(" ".join(words[1:]))


def _payroll(text: str, today: date) -> list[dict]:
    if len(text) > 4000:
        raise ValueError("인건비는 4,000자 이내로 나눠 보내 주세요.")
    if _PRIVATE_LABEL.search(text.replace(" ", "")) or _PRIVATE_NUMBER.search(text.replace(",", "")):
        raise ValueError("계좌번호와 연락처 등 개인 정보는 빼고 이름과 지급액만 보내 주세요.")
    lines = [line for line in text.splitlines() if line.strip()]
    head = _PAYROLL.sub("", lines[0].lstrip(), count=1)
    first_day, item = _date_prefix(" ".join(head.split()), today)
    default_day = today
    if not item:
        default_day = first_day or today
        lines.pop(0)
    else:
        lines[0] = head
    if not lines:
        raise ValueError(_PAY_HINT)

    def split(line, tabular):
        return [part.strip() for part in line.split("\t")] if tabular else line.split()

    tabular = "\t" in lines[0]
    header = split(lines[0], tabular)
    columns = _pay_columns(header)
    if columns:
        lines.pop(0)
    rows = []
    for index, line in enumerate(lines, 1):
        try:
            cells = split(line, tabular)
            filled = [cell for cell in cells if cell]
            total = filled[0].rstrip(":").replace(" ", "") in _SUM_LABELS
            if columns and columns["name"] < len(cells):
                total |= cells[columns["name"]].replace(" ", "") in _SUM_LABELS
            if total:
                if index != len(lines) or not rows:
                    raise ValueError("합계는 맨 끝 한 줄에만 적어 주세요.")
                if columns and (len(cells) == len(header) or "\t" in line):
                    if columns["amount"] >= len(cells) or len(cells) > len(header):
                        raise ValueError("합계의 실지급액 열을 확인해 주세요.")
                    value = cells[columns["amount"]]
                else:
                    value = " ".join(line.split()[1:])
                if _pay_amount(value) != sum(row["amount"] for row in rows):
                    raise ValueError("합계와 직원별 지급액의 합이 다릅니다.")
                continue
            if columns:
                # Kakao can trim blank cells at the end of the message. Only
                # restore known optional fields, never infer a missing pay column.
                optional_tail = set(_PAY_DATES) | _PAY_KINDS | {"비고", "메모"}
                if (tabular and index == len(lines) and len(cells) < len(header)
                        and all(h.replace(" ", "") in optional_tail for h in header[len(cells):])):
                    cells.extend([""] * (len(header) - len(cells)))
                if len(cells) != len(header):
                    raise ValueError("표의 제목과 각 줄의 열 개수를 맞춰 주세요.")
                name = cells[columns["name"]]
                amount = _pay_amount(cells[columns["amount"]])
                kind = (cells[columns["type"]] if "type" in columns else "") or "월급"
                raw_day = cells[columns["date"]] if "date" in columns else ""
                day, extra = _date_prefix(" ".join(raw_day.split()), today)
                if extra:
                    raise ValueError("지급일을 확인해 주세요.")
            else:
                day, item = _date_prefix(" ".join(line.split()), today)
                # Keep the earlier single expense command for a category and type only.
                if (len(lines) == 1 and text.lstrip().startswith("지출")
                        and item.partition(" ")[0] in _PAY_TYPES and _amount(item)[1] in _PAY_TYPES):
                    return [_parse_item("인건비 " + item, day or default_day)]
                name, kind, amount = _pay_fields(item)
            if (not re.fullmatch(r"[가-힣A-Za-z][가-힣A-Za-z·.' -]{0,29}", name)
                    or name.replace(" ", "") in _PERSON | _PAY_TYPES | _SUM_LABELS | {"소계", "인건비", "계"}
                    or _INVALID.search(name.replace(" ", ""))):
                raise ValueError(_PAY_HINT)
            if kind not in _PAY_TYPES:
                raise ValueError("지급 유형은 월급, 알바비, 일당 등으로 적어 주세요.")
            rows.append({
                "date": (day or default_day).isoformat(), "category": "인건비", "kind": "",
                "subcategory": kind, "vendor": name, "description": kind, "amount": amount, "note": "카톡 지출",
            })
        except ValueError as problem:
            raise ValueError(f"인건비 {index}번째 줄을 확인하세요.\n{problem}") from None
        if len(rows) > 30:
            raise ValueError("인건비는 한 번에 30명까지 보내 주세요.")
    if not rows:
        raise ValueError(_PAY_HINT)
    return rows


def _classify(description: str, vendor: str, quantity: dict) -> tuple[str, str, str]:
    item = description.replace(" ", "").upper()
    if item in _STAFF:
        return "복리후생", "", ""
    if item in _RENT_FIXED | _RENT_VARIABLE:
        return _RENT, "고정비" if item in _RENT_FIXED else "변동비", ""
    if item in {"급여", "월급", "알바비", "일당", "상여금"}:
        return "인건비", "", ""
    if item in {"소모품", "수세미", "장갑", "고무장갑", "키친타월", "물티슈", "휴지", "세제"}:
        return "비품/집기", "", ""
    if re.fullmatch(r"(?:가게|매장)?(?:휴대폰|휴대전화|핸드폰|폰)(?:요금)?", item):
        return "통신비", "변동비", "가게폰"
    for service, names in (("정수기", "정수기"), ("CCTV", "CCTV|씨씨티비|시시티비"), ("인터넷", "인터넷")):
        if re.fullmatch(rf"(?:가게|매장)?(?:{names})(?:요금|렌탈료|렌탈|렌탈비|이용료|관리비)?", item):
            return "구독료", "고정비", service
    if item in {"사케", "와인", "소주", "맥주", "주류"}:
        return "주류", "", ""
    if vendor in {"미조수산", "대강수산"} or item in _FOOD or quantity:
        return "식자재", "", ""
    return "기타", "", ""


def _parse_item(line: str, day: date) -> dict:
    amount, text = _amount(line)
    words = text.split()
    label = words.pop(0) if words and words[0] in _LABELS else ""
    kind = _KINDS[words.pop(0)] if words and words[0] in _KINDS else ""
    text = " ".join(words) or label
    text = re.sub("^미조 수산(?= |$)", "미조수산", text)
    quantity = {}
    measured = _QUANTITY.search(text)
    if measured:
        unit = measured["unit"]
        if not unit:
            if not text.startswith("미조수산 "):
                raise ValueError("수량은 3kg, 2개처럼 단위를 붙이고 총액은 마지막에 적어 주세요.")
            unit = "kg"
        number = Decimal(measured["qty"])
        if not 0 < number <= 999_999_999:
            raise ValueError("수량은 0보다 큰 숫자로 적어 주세요.")
        quantity = {"quantity": int(number) if number == int(number) else float(number),
                    "unit": _UNITS.get(unit.lower(), unit)}
        text = text[:measured.start()].strip()
    if (not text or _INVALID.search(text) or _INVALID.search(text.replace(" ", ""))
            or text.split()[0] in {"점심", "저녁"}
            or any(not re.search("[가-힣a-zA-Z]", word) for word in text.split())
            or any(re.match(r"[+-]?[0-9]", word) and word != "4대보험" for word in text.split())):
        raise ValueError(_FORMAT)

    # A standalone compound item ("직원 식사") has no vendor.
    vendor, _, description = text.partition(" ")
    if not description or _classify(text, "", {})[0] != "기타":
        vendor, description = "", text
    if vendor == "미조수산":
        description = _MIJO.get(description, description)
    inferred, default_kind, subcategory = _classify(description, vendor, quantity)
    category = _LABELS.get(label, inferred)
    if category != inferred:
        default_kind = subcategory = ""
    kind = kind or default_kind
    if category == _RENT and not kind:
        kind = {"임대료": "고정비", "공과금": "변동비"}.get(label, "")
        if not kind:
            raise ValueError("임대/공과금 뒤에 고정비 또는 변동비를 적어 주세요.")
    if quantity and category != "식자재":
        # Non-food expenses cannot carry the dedicated purchase fields.
        description += f" {quantity['quantity']}{quantity['unit']}"
        quantity = {}
    return {
        "date": day.isoformat(), "category": category, "kind": kind,
        "subcategory": subcategory, "vendor": vendor, "description": description,
        "amount": amount, "note": "카톡 지출", **quantity,
    }


def parse_expenses(text: str, today: date) -> list[dict]:
    """Return the entire valid batch or raise ValueError with a non-sensitive hint."""
    if not isinstance(text, str) or len(text) > 8000:
        raise ValueError("메시지는 8,000자 이내로 나눠 보내 주세요.")
    text = unicodedata.normalize("NFKC", text).replace("\u200b", "").replace("\ufeff", "")
    if any(unicodedata.category(c) in {"Cc", "Cf", "Cs"} and c not in "\n\r\t" for c in text):
        raise ValueError(_FORMAT)
    if looks_like_payroll(text):
        return _payroll(text, today)
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    if not lines or not _PREFIX.match(lines[0]):
        raise ValueError(_FORMAT)
    default_day = today
    rows = []
    for index, line in enumerate(lines, 1):
        if len(line) > 250:
            raise ValueError("한 줄에 지출 한 건씩 250자 이내로 적어 주세요.")
        try:
            day, item = _date_prefix(_PREFIX.sub("", line, count=1), today)
            if index == 1 and not item:
                default_day = day or today
                continue
            rows.append(_parse_item(item, day or default_day))
        except ValueError as problem:
            prefix = f"{index}번째 줄을 확인하세요.\n" if len(lines) > 1 else ""
            raise ValueError(prefix + str(problem)) from None
        if len(rows) > 10:
            raise ValueError("지출은 한 번에 10건까지 보내 주세요.")
    if not rows:
        raise ValueError(_FORMAT)
    return rows
