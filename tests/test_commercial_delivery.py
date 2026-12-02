import pytest

from app.commercial.delivery import interpret_delivery_requirement


def test_explicit_general_working_days_and_start_event_are_comparable():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней после получения заявки",
        "scope": "общая",
    })

    assert result["delivery_days"] == 10
    assert result["day_type"] == "рабочие"
    assert result["start_event"] == "после получения заявки"
    assert result["interpretation_status"] == "однозначно"
    assert result["is_comparable"] is True


def test_explicit_calendar_days_are_recognized():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 30 календарных дней после заключения контракта",
        "scope": "общая",
    })

    assert result["delivery_days"] == 30
    assert result["day_type"] == "календарные"
    assert result["is_comparable"] is True


def test_unspecified_day_type_is_never_assumed_to_be_calendar():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 дней после получения заявки",
        "scope": "общая",
    })

    assert result["delivery_days"] == 10
    assert result["day_type"] == "не указано"
    assert result["is_comparable"] is False


def test_unknown_scope_is_not_assumed_to_be_general():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней после получения заявки",
    })

    assert result["scope"] == "неизвестно"
    assert result["is_comparable"] is False


@pytest.mark.parametrize("scope", ["партия", "этап"])
def test_batch_and_stage_are_not_eligible_for_general_compliance(scope):
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней после получения заявки",
        "scope": scope,
    })

    assert result["is_comparable"] is False
    assert result["scope"] == scope


def test_missing_start_event_prevents_comparison():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней",
        "scope": "общая",
    })

    assert result["start_status"] == "не определено"
    assert result["is_comparable"] is False


def test_conflicting_ai_day_type_is_rejected():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней после получения заявки",
        "scope": "общая",
        "day_type": "календарные",
    })

    assert result["duration_status"] == "неоднозначно"
    assert result["is_comparable"] is False


def test_multiple_durations_are_not_interpreted_as_single_deadline():
    result = interpret_delivery_requirement({
        "delivery_time": "Первая поставка за 5 рабочих дней, следующая за 10 рабочих дней после заявки",
        "scope": "общая",
    })

    assert result["delivery_days"] is None
    assert result["duration_status"] == "неоднозначно"
    assert result["is_comparable"] is False


def test_ai_numeric_value_must_match_source_text():
    result = interpret_delivery_requirement({
        "delivery_time": "Поставка в течение 10 рабочих дней после получения заявки",
        "scope": "общая",
        "delivery_days": 12,
    })

    assert result["duration_status"] == "неоднозначно"
    assert result["is_comparable"] is False


def test_missing_delivery_requirement_does_not_create_a_restriction():
    result = interpret_delivery_requirement({
        "delivery_time": "Не указано",
        "scope": "неизвестно",
    })

    assert result["delivery_days"] is None
    assert result["is_comparable"] is False
    assert result["interpretation_status"] == "не определено"


def test_mapping_and_model_like_input_are_supported():
    class Requirement:
        delivery_time = "10 рабочих дней после получения заявки"
        scope = "товар"
        product_name = "Насос"

    result = interpret_delivery_requirement(Requirement())

    assert result["product_name"] == "Насос"
    assert result["is_comparable"] is True



def test_supplier_delivery_terms_must_match_tender_terms():
    from types import SimpleNamespace
    from app.commercial.delivery import compare_delivery_terms

    tender = interpret_delivery_requirement({
        "delivery_time": "10 рабочих дней после заключения контракта",
        "scope": "общая",
    })
    supplier = SimpleNamespace(
        delivery_time_days=8,
        delivery_time_day_type="рабочие",
        delivery_start_event="после заключения или подписания контракта",
    )
    assert compare_delivery_terms(tender, supplier)["is_compliant"] is True


def test_supplier_delivery_time_exceeding_tender_is_rejected():
    from types import SimpleNamespace
    from app.commercial.delivery import compare_delivery_terms

    tender = interpret_delivery_requirement({
        "delivery_time": "10 рабочих дней после заключения контракта",
        "scope": "общая",
    })
    supplier = SimpleNamespace(
        delivery_time_days=11,
        delivery_time_day_type="рабочие",
        delivery_start_event="после заключения или подписания контракта",
    )
    result = compare_delivery_terms(tender, supplier)
    assert result["status"] == "Не соответствует"
    assert result["is_compliant"] is False


def test_supplier_delivery_day_type_must_match_tender():
    from types import SimpleNamespace
    from app.commercial.delivery import compare_delivery_terms

    tender = interpret_delivery_requirement({
        "delivery_time": "10 рабочих дней после заключения контракта",
        "scope": "общая",
    })
    supplier = SimpleNamespace(
        delivery_time_days=5,
        delivery_time_day_type="календарные",
        delivery_start_event="после заключения или подписания контракта",
    )
    assert compare_delivery_terms(tender, supplier)["is_compliant"] is False


def test_absent_tender_delivery_requirement_does_not_restrict_offer():
    from app.commercial.delivery import evaluate_delivery_requirements

    result = evaluate_delivery_requirements([], "Товар", None)
    assert result["status"] == "Не требуется"
    assert result["is_compliant"] is True


def test_batch_delivery_requirement_is_saved_but_not_automatically_checked():
    from app.commercial.delivery import evaluate_delivery_requirements

    result = evaluate_delivery_requirements(
        [{"delivery_time": "5 рабочих дней после получения заявки", "scope": "партия"}],
        "Товар",
        None,
    )
    assert result["status"] == "Не проверяется"
    assert result["is_compliant"] is True
