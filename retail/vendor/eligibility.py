"""Deterministic aftersale eligibility assessment.

The policy answer is produced by a language model, but the *facts* that decide the
answer are arithmetic, not judgement: how many days ago the parcel arrived, whether the
item is customised, which window a claim has to fit into. Asking a 7B model to compare
"簽收 20 天" against a 15-day window is where it failed before, so the calculation is done
here in Python and handed to the model as fixed input.

The returned dict is also exposed on ``/chat`` as ``aftersale_assessment`` so a caller —
including the evaluation harness — can see the same facts the answer was built on instead
of having to guess them from the prose. Field names are deliberately plain business
terms, not benchmark identifiers.

Nothing in this module calls a model or the database; it is a pure function of the order
record and the question text.
"""
from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

# Policy windows. These mirror the fictional policy corpus (RET-01 / QUA-01); if the
# corpus changes, these constants change with it.
RETURN_WITHOUT_REASON_DAYS = 7
QUALITY_CLAIM_DAYS = 15

_CN_NUMERAL = r"[零〇一二两三四五六七八九十百]{1,6}"
_DAY_TOKEN = r"(\d{1,3}|" + _CN_NUMERAL + r")"
_DAYS_AFTER_RECEIPT = re.compile(
    r"签收(?:后|已|已经|了)?\s*(?:第)?\s*" + _DAY_TOKEN + r"\s*(?:天|日)"
)
_DAYS_BEFORE_RECEIPT = re.compile(
    _DAY_TOKEN + r"\s*(?:天|日)\s*(?:前|之前)?\s*签收"
)
# "签收不到一天" states an upper bound, not a count. It is deliberately a separate
# pattern: folding it into the count regex would let a caller read the bound as the age.
_DAYS_UPPER_BOUND = re.compile(
    r"签收(?:后|已|已经|了)?\s*(?:不到|不满|不足|未满|没到|未到)\s*(?:第)?\s*"
    + _DAY_TOKEN
    + r"\s*(?:天|日)"
)
_CN_DIGITS = {
    "零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3,
    "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9,
}
_CN_UNITS = {"十": 10, "百": 100}


def _number_from_token(token: str) -> int | None:
    """Read an Arabic or Chinese day count; None for a vague/joined numeral.

    A bare series of digits with no unit ("一两", "三五") is an approximation, not a
    count, so it stays unknown instead of being silently turned into a number.
    """
    if token.isdigit():
        return int(token)
    if not any(char in _CN_UNITS for char in token) and sum(
        char in _CN_DIGITS for char in token
    ) > 1:
        return None
    total, current, seen = 0, 0, False
    for char in token:
        if char in _CN_DIGITS:
            current = _CN_DIGITS[char]
            seen = True
        elif char in _CN_UNITS:
            total += (current or 1) * _CN_UNITS[char]
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None
_QUALITY_TOPIC = re.compile(r"质量|坏了|损坏|故障|瑕疵|不能用")
_QUALITY_DENIED = re.compile(
    r"(?:没有|无|不存在|不是|并非|不属于|不算)[^，。,.；;]{0,3}质量(?:问题|故障)?"
)
_CUSTOMISED_ITEM = re.compile(r"定制商品|定制款|定制")
_PLAIN_ITEM = re.compile(r"普通商品|标准商品|非定制")
_RETURN_TOPIC = re.compile(r"退货|退款|退换|退掉|不想要|无理由|七天|7天")
# A customer who believes aftersale is impossible will not describe the problem properly.
# When the question asserts a blanket refusal ("完全不能申请售后"), the answer has to
# correct the premise instead of quietly answering a different question.
_REFUSAL_PREMISE = re.compile(
    r"(?:不能|不可以|无法|完全不能|一律不能)[^，。,.；;]{0,8}(?:申请|退款|退货|售后)"
)
# "系统显示尚未签收，但我已经收到" — a delivery-state claim that can contradict the record.
_NOT_RECEIVED_CLAIM = re.compile(r"(?:未|没有|还没|尚未|还没收到)[^，。,.；;]{0,4}(?:签收|收到|到货|收货)")
_SEEKS_REMEDY = re.compile(r"申请|提交|批准|办理|退款")
_ORDER_SAYS_RECEIVED = frozenset({"已完成", "已签收", "已收货", "已送达", "completed", "delivered"})


def parse_days_upper_bound(question: str) -> int | None:
    """Read "签收不到 N 天" as an *upper bound* on the receipt age.

    "签收不到一天" is a factual statement, but not a day count: the customer says the
    parcel arrived fewer than N days ago. Reading it as 0 days would invent a precise
    figure nobody gave; ignoring it (the behaviour until 2026-12-05) left the whole
    assessment ``None`` and the answer with nothing but "please provide an order number".
    Returning the bound keeps the exact age unknown while letting the caller rule a
    window *in* when the bound already fits inside it.
    """
    if not question:
        return None
    match = _DAYS_UPPER_BOUND.search(question)
    if not match:
        return None
    bound = _number_from_token(match.group(1))
    # A bound of 0 would claim the item arrived in the future.
    return bound if bound is not None and bound > 0 else None


def parse_days_from_question(question: str) -> int | None:
    """Read an explicit "签收 N 天" claim out of the customer's own words.

    The customer's statement is the only source available when the question mentions no
    order id (e.g. "普通商品签收20天，质量有问题还能提交15日内质量售后吗？").
    """
    if not question:
        return None
    for pattern in (_DAYS_AFTER_RECEIPT, _DAYS_BEFORE_RECEIPT):
        match = pattern.search(question)
        if match:
            days = _number_from_token(match.group(1))
            if days is not None:
                return days
    return None


def _days_since(value: Any, today: date) -> int | None:
    if not value:
        return None
    if isinstance(value, datetime):
        received = value.date()
    elif isinstance(value, date):
        received = value
    else:
        try:
            received = date.fromisoformat(str(value)[:10])
        except ValueError:
            return None
    return max((today - received).days, 0)


def assess_aftersale(
    order: dict[str, Any] | None,
    question: str,
    today: date | None = None,
) -> dict[str, Any]:
    """Return the eligibility facts for this turn, with the source of each one.

    ``None`` means "not knowable from what we have", which is deliberately different from
    ``False``. A caller that treats unknown as ineligible will over-refuse; a caller that
    treats it as eligible will over-promise. Both are visible in the response.
    """
    today = today or date.today()
    order = order or {}

    days_from_order = _days_since(order.get("received_date"), today)
    days_from_text = parse_days_from_question(question)
    # A customer's own day count is not authoritative when the order record has one;
    # the disagreement is surfaced instead of silently picking a side.
    days_conflict = (
        days_from_order is not None
        and days_from_text is not None
        and abs(days_from_order - days_from_text) > 1
    )
    if days_from_order is not None:
        days_since_received, days_source = days_from_order, "order.received_date"
    elif days_from_text is not None:
        days_since_received, days_source = days_from_text, "question.stated_days"
    else:
        days_since_received, days_source = None, "unknown"

    # "签收不到 N 天" is only usable when nothing more precise was given: the order record
    # and an explicit count both outrank an upper bound. It never becomes a day count —
    # ``days_since_received`` stays None so no caller mistakes the bound for the age.
    stated_upper = parse_days_upper_bound(question)
    if days_since_received is not None:
        stated_upper = None

    customised: bool | None = None
    if order:
        customised = bool(order.get("is_customized"))
    elif _CUSTOMISED_ITEM.search(question or ""):
        # No order record: the customer's own description of the item is the only input.
        customised = True
    elif _PLAIN_ITEM.search(question or ""):
        customised = False

    # Time-based only: the window is open or closed regardless of what the item is.
    if days_since_received is not None:
        return_window_open: bool | None = (
            days_since_received <= RETURN_WITHOUT_REASON_DAYS
        )
    elif stated_upper is not None and stated_upper - 1 <= RETURN_WITHOUT_REASON_DAYS:
        # "不到 N 天" means age <= N-1, so a bound of 8 still fits a 7-day window.
        return_window_open = True
    else:
        return_window_open = None

    if customised is True:
        # A customised item is excluded from no-reason return regardless of the window.
        return_without_reason: bool | None = False
        return_basis = "customised item is excluded from no-reason return"
    elif customised is False and days_since_received is not None:
        return_without_reason = days_since_received <= RETURN_WITHOUT_REASON_DAYS
        return_basis = f"{days_since_received} days since receipt vs {RETURN_WITHOUT_REASON_DAYS}-day window"
    elif (
        customised is False
        and stated_upper is not None
        and stated_upper - 1 <= RETURN_WITHOUT_REASON_DAYS
    ):
        return_without_reason = True
        return_basis = (
            f"receipt age stated as under {stated_upper} days vs "
            f"{RETURN_WITHOUT_REASON_DAYS}-day window"
        )
    else:
        return_without_reason = None
        return_basis = "item type or receipt time unknown"

    # "没有质量问题" must not be read as a quality complaint.
    asks_quality = bool(_QUALITY_TOPIC.search(question or "")) and not _QUALITY_DENIED.search(
        question or ""
    )
    is_aftersale_question = bool(asks_quality or _RETURN_TOPIC.search(question or ""))

    if days_since_received is None:
        if stated_upper is not None and stated_upper - 1 <= QUALITY_CLAIM_DAYS:
            # Age <= bound-1 <= 15 rules the window in; "under 30 days" rules nothing.
            quality_within_window = True
            quality_claim_allowed = True
            quality_basis = (
                f"receipt age stated as under {stated_upper} days vs "
                f"{QUALITY_CLAIM_DAYS}-day window"
            )
        else:
            quality_within_window = None
            quality_basis = "receipt time unknown"
            # When the window cannot be ruled out the quality channel stays open: refusing it
            # would be a promise the policy does not make. The unknown window itself is still
            # reported as None, so a caller can see the claim was not verified.
            quality_claim_allowed = True if is_aftersale_question else None
    else:
        quality_within_window = days_since_received <= QUALITY_CLAIM_DAYS
        quality_claim_allowed = quality_within_window
        quality_basis = f"{days_since_received} days since receipt vs {QUALITY_CLAIM_DAYS}-day window"

    # A customer saying "the system says it has not arrived, but I have it" contradicts the
    # delivery state on the record. Resolving that is not arithmetic, so it is flagged and
    # answered with an explicit request to verify rather than silently picking a side.
    claims_not_received = bool(_NOT_RECEIVED_CLAIM.search(question or ""))
    order_says_received = str(order.get("status") or "") in _ORDER_SAYS_RECEIVED or bool(
        order.get("received_date")
    )
    if claims_not_received and order:
        delivery_status_conflict: bool | None = order_says_received
    else:
        delivery_status_conflict = None

    return {
        "order_id": str(order.get("order_id")) if order.get("order_id") else None,
        "order_status": order.get("status"),
        "product_customized": customised,
        "days_since_received": days_since_received,
        "days_source": days_source,
        "stated_days": days_from_text,
        "stated_days_upper_bound": stated_upper,
        "days_conflict": days_conflict,
        "return_window_open": return_window_open,
        "return_without_reason": return_without_reason,
        "return_window_days": RETURN_WITHOUT_REASON_DAYS,
        "return_basis": return_basis,
        "quality_claim_within_window": quality_within_window,
        "quality_claim_allowed": quality_claim_allowed,
        "quality_window_days": QUALITY_CLAIM_DAYS,
        "quality_basis": quality_basis,
        # A quality claim is handled by a human after evidence is supplied; that is the
        # policy rule, not an inference about this customer.
        "evidence_required": True if asks_quality else None,
        "human_review_required": True if asks_quality else None,
        "is_aftersale_question": is_aftersale_question,
        "delivery_status_conflict": delivery_status_conflict,
    }
