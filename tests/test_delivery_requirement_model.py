from app.ai.technical_models import DeliveryRequirement


def test_delivery_requirement_preserves_legacy_payload():
    item = DeliveryRequirement.model_validate({
        "delivery_time": "Поставка в течение 10 дней",
        "delivery_address": "Москва",
    })

    assert item.delivery_time == "Поставка в течение 10 дней"
    assert item.scope == "неизвестно"
    assert item.delivery_days is None
    assert item.day_type == "не указано"
    assert item.start_event == "Не указано"


def test_delivery_requirement_preserves_explicit_structured_fields():
    item = DeliveryRequirement.model_validate({
        "delivery_time": "В течение 10 рабочих дней после заявки",
        "scope": "товар",
        "product_name": "Насос",
        "batch": "Не указано",
        "stage": "Не указано",
        "delivery_days": 10,
        "day_type": "рабочие",
        "start_event": "после получения заявки",
    })

    assert item.scope == "товар"
    assert item.product_name == "Насос"
    assert item.delivery_days == 10
    assert item.day_type == "рабочие"
    assert item.start_event == "после получения заявки"


def test_delivery_requirement_keeps_unknown_scope_unknown():
    item = DeliveryRequirement.model_validate({
        "delivery_time": "10 дней",
        "scope": "неизвестно",
        "delivery_days": 10,
        "day_type": "не указано",
    })

    assert item.scope == "неизвестно"
    assert item.day_type == "не указано"
