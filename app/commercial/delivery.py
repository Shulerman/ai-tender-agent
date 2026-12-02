"""Conservative interpretation of tender delivery requirements."""

import re
from collections.abc import Mapping


UNKNOWN = "не указано"
NOT_SPECIFIED = "Не указано"

VALID_SCOPES = {"общая", "товар", "партия", "этап", "неизвестно"}
VALID_DAY_TYPES = {"рабочие", "календарные", UNKNOWN}

DAY_PATTERN = re.compile(
    r"(?<!\d)(\d{1,5})\s*"
    r"(рабоч(?:их|ий|ие)|календарн(?:ых|ый|ые))?\s*"
    r"(?:дн(?:я|ей|ём|ем)?|сут(?:ки|ок)?)\b",
    re.IGNORECASE,
)

START_EVENT_PATTERNS = (
    (re.compile(r"(?:после|с момента|со дня|с даты)\s+(?:заключения|подписания)\s+(?:государственного\s+)?контракта", re.I),
     "после заключения или подписания контракта"),
    (re.compile(r"(?:после|с момента|со дня|с даты)\s+получения\s+(?:соответствующей\s+)?заявки", re.I),
     "после получения заявки"),
    (re.compile(r"(?:после|с момента|со дня|с даты)\s+поступления\s+заявки", re.I),
     "после поступления заявки"),
    (re.compile(r"(?:после|с момента|со дня|с даты)\s+внесения\s+оплаты", re.I),
     "после внесения оплаты"),
)


def _get(requirement, key, default=None):
    if isinstance(requirement, Mapping):
        return requirement.get(key, default)
    return getattr(requirement, key, default)


def interpret_delivery_requirement(requirement):
    """Return normalized delivery data without guessing missing conditions.

    The source wording is authoritative for numeric duration, day type and
    start event. AI-provided structured values are retained as context but
    are not sufficient on their own to establish comparability.
    """
    raw_time = str(_get(requirement, "delivery_time", "") or "").strip()
    raw_scope = str(_get(requirement, "scope", "неизвестно") or "неизвестно").strip().lower()
    scope = raw_scope if raw_scope in VALID_SCOPES else "неизвестно"

    source_days = _get(requirement, "delivery_days")
    source_day_type = str(_get(requirement, "day_type", UNKNOWN) or UNKNOWN).strip().lower()
    if source_day_type not in VALID_DAY_TYPES:
        source_day_type = UNKNOWN

    matches = list(DAY_PATTERN.finditer(raw_time))
    parsed_days = None
    parsed_day_type = UNKNOWN
    duration_status = "не определено"

    if len(matches) == 1:
        match = matches[0]
        parsed_days = int(match.group(1))
        unit = (match.group(2) or "").lower()
        if unit.startswith("рабоч"):
            parsed_day_type = "рабочие"
        elif unit.startswith("календарн"):
            parsed_day_type = "календарные"

        duration_status = (
            "однозначно"
            if parsed_day_type != UNKNOWN
            else "неоднозначно"
        )
    elif len(matches) > 1:
        duration_status = "неоднозначно"

    # AI-provided numeric fields must agree with the independently parsed text.
    if source_days is not None:
        try:
            normalized_source_days = int(source_days)
        except (TypeError, ValueError):
            normalized_source_days = None
        if normalized_source_days != parsed_days:
            duration_status = "неоднозначно"

    if source_day_type != UNKNOWN:
        if source_day_type != parsed_day_type:
            duration_status = "неоднозначно"

    start_events = [
        label for pattern, label in START_EVENT_PATTERNS
        if pattern.search(raw_time)
    ]
    if len(start_events) == 1:
        start_event = start_events[0]
        start_status = "однозначно"
    elif len(start_events) > 1:
        start_event = NOT_SPECIFIED
        start_status = "неоднозначно"
    else:
        start_event = NOT_SPECIFIED
        start_status = "не определено"

    supplied_start = str(_get(requirement, "start_event", NOT_SPECIFIED) or NOT_SPECIFIED).strip()
    if supplied_start not in ("", NOT_SPECIFIED, UNKNOWN):
        if start_status != "однозначно" or supplied_start.casefold() not in start_event.casefold():
            start_status = "неоднозначно"

    if scope == "неизвестно":
        scope_status = "не определено"
    else:
        scope_status = "извлечено; требует подтверждения по исходному требованию"

    eligible_scope = scope in {"общая", "товар"}
    is_comparable = (
        eligible_scope
        and parsed_days is not None
        and parsed_day_type != UNKNOWN
        and duration_status == "однозначно"
        and start_status == "однозначно"
    )

    if not raw_time and parsed_days is None:
        interpretation_status = "не определено"
        explanation = "Срок поставки в исходной формулировке не указан."
    elif duration_status == "неоднозначно" or start_status == "неоднозначно":
        interpretation_status = "неоднозначно"
        explanation = "Параметры срока противоречат друг другу или содержат несколько вариантов."
    elif not is_comparable:
        interpretation_status = "не определено"
        reasons = []
        if scope == "неизвестно":
            reasons.append("не установлена область действия срока")
        elif scope in {"партия", "этап"}:
            reasons.append("срок относится к партии или этапу и не проверяется как общий")
        if parsed_days is None:
            reasons.append("не удалось однозначно определить число дней")
        if parsed_day_type == UNKNOWN:
            reasons.append("не установлен тип дней")
        if start_status != "однозначно":
            reasons.append("не установлено событие начала отсчёта")
        explanation = "; ".join(reasons) + "."
    else:
        interpretation_status = "однозначно"
        explanation = "Число дней, тип дней, начало отсчёта и область действия определены."

    return {
        "source_delivery_time": raw_time or NOT_SPECIFIED,
        "scope": scope,
        "scope_status": scope_status,
        "product_name": str(_get(requirement, "product_name", NOT_SPECIFIED) or NOT_SPECIFIED),
        "batch": str(_get(requirement, "batch", NOT_SPECIFIED) or NOT_SPECIFIED),
        "stage": str(_get(requirement, "stage", NOT_SPECIFIED) or NOT_SPECIFIED),
        "delivery_days": parsed_days,
        "day_type": parsed_day_type,
        "start_event": start_event,
        "duration_status": duration_status,
        "start_status": start_status,
        "interpretation_status": interpretation_status,
        "is_comparable": is_comparable,
        "explanation": explanation,
    }


def normalize_delivery_start_event(value):
    """Normalize only explicitly recognized delivery start events."""
    raw = str(value or "").strip().casefold()
    if not raw or raw in {UNKNOWN, NOT_SPECIFIED.casefold()}:
        return None

    canonical = {
        "после заключения или подписания контракта":
            "после заключения или подписания контракта",
        "после получения заявки": "после получения заявки",
        "после поступления заявки": "после поступления заявки",
        "после внесения оплаты": "после внесения оплаты",
    }
    if raw in canonical:
        return canonical[raw]

    for pattern, label in START_EVENT_PATTERNS:
        if pattern.search(raw):
            return label
    return None


def compare_delivery_terms(tender_interpretation, supplier_offer):
    """Compare supplier delivery terms without inferring missing conditions."""
    if not tender_interpretation.get("is_comparable"):
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": tender_interpretation.get(
                "explanation", "Требование тендера не удалось однозначно интерпретировать."
            ),
        }

    raw_days = _get(supplier_offer, "delivery_time_days")
    try:
        supplier_days = int(raw_days)
        if isinstance(raw_days, bool) or str(raw_days).strip() != str(supplier_days) or supplier_days <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": "Срок поставщика отсутствует или задан некорректно.",
        }

    supplier_day_type = str(
        _get(supplier_offer, "delivery_time_day_type", UNKNOWN) or UNKNOWN
    ).strip().lower()
    if supplier_day_type not in {"рабочие", "календарные"}:
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": "Не установлен тип дней срока поставщика.",
        }

    supplier_start = normalize_delivery_start_event(
        _get(supplier_offer, "delivery_start_event", UNKNOWN)
    )
    if supplier_start is None:
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": "Не установлено событие начала отсчёта срока поставщика.",
        }

    tender_days = tender_interpretation["delivery_days"]
    tender_day_type = tender_interpretation["day_type"]
    tender_start = tender_interpretation["start_event"]

    if supplier_day_type != tender_day_type:
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": "Тип дней срока поставщика не совпадает с типом дней требования тендера.",
        }
    if supplier_start != tender_start:
        return {
            "status": "Не подтверждено",
            "is_compliant": False,
            "explanation": "Событие начала отсчёта срока поставщика не совпадает с требованием тендера.",
        }
    if supplier_days > tender_days:
        return {
            "status": "Не соответствует",
            "is_compliant": False,
            "explanation": (
                f"Срок поставщика ({supplier_days} дн.) превышает "
                f"предельный срок тендера ({tender_days} дн.)."
            ),
        }

    return {
        "status": "Подтверждено",
        "is_compliant": True,
        "explanation": (
            f"Срок поставщика ({supplier_days} {supplier_day_type}) "
            f"не превышает срок тендера ({tender_days} {tender_day_type}); "
            "тип дней и начало отсчёта совпадают."
        ),
    }


def evaluate_delivery_requirements(requirements, product_name, supplier_offer):
    """Evaluate applicable general/product requirements for one proposal item."""
    requirements = requirements or []
    if not requirements:
        return {
            "status": "Не требуется",
            "is_compliant": True,
            "explanation": "Требование к сроку поставки в анализе тендера отсутствует.",
            "requirements": [],
        }

    results = []
    blocking = []

    for requirement in requirements:
        interpretation = interpret_delivery_requirement(requirement)
        scope = interpretation["scope"]
        raw_time = interpretation["source_delivery_time"]

        if raw_time == NOT_SPECIFIED:
            results.append({
                "status": "Не требуется",
                "scope": scope,
                "interpretation": interpretation,
                "explanation": "Срок в этом требовании не указан.",
            })
            continue

        if scope in {"партия", "этап"}:
            results.append({
                "status": "Не проверяется",
                "scope": scope,
                "interpretation": interpretation,
                "explanation": "Срок партии или этапа сохраняется, но автоматическое сравнение для него не выполняется.",
            })
            continue

        if scope == "товар":
            required_name = str(interpretation.get("product_name") or "").strip()
            if required_name == NOT_SPECIFIED:
                result = {
                    "status": "Не подтверждено",
                    "is_compliant": False,
                    "explanation": "Не указано наименование товара, к которому относится срок.",
                }
                blocking.append(result)
                results.append({
                    "scope": scope,
                    "interpretation": interpretation,
                    **result,
                })
                continue
            if required_name.casefold() != str(product_name or "").strip().casefold():
                results.append({
                    "status": "Не применяется",
                    "scope": scope,
                    "interpretation": interpretation,
                    "explanation": "Требование относится к другому товару.",
                })
                continue

        if scope == "неизвестно":
            result = {
                "status": "Не подтверждено",
                "is_compliant": False,
                "explanation": "Не установлена область действия требования к сроку поставки.",
            }
        else:
            result = compare_delivery_terms(interpretation, supplier_offer)

        results.append({
            "scope": scope,
            "interpretation": interpretation,
            **result,
        })
        if not result["is_compliant"]:
            blocking.append(result)

    if blocking:
        status = "Не подтверждено"
        compliant = False
        explanation = "; ".join(item["explanation"] for item in blocking)
    elif any(item["status"] == "Подтверждено" for item in results):
        status = "Подтверждено"
        compliant = True
        explanation = "Все применимые требования к сроку поставки подтверждены."
    else:
        status = "Не проверяется"
        compliant = True
        explanation = "Нет применимых требований, подлежащих автоматическому сравнению."

    return {
        "status": status,
        "is_compliant": compliant,
        "explanation": explanation,
        "requirements": results,
    }
