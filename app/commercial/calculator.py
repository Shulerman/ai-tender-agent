from decimal import Decimal, ROUND_HALF_UP, InvalidOperation


def _to_decimal(value, field_name):
    """Преобразует значение в Decimal и проверяет корректность."""

    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Некорректное значение: {field_name}")

    if not number.is_finite():
        raise ValueError(f"Поле {field_name} должно быть конечным числом")

    return number


def _validate_non_negative(value, field_name):
    number = _to_decimal(value, field_name)

    if number < 0:
        raise ValueError(
            f"Поле {field_name} не может быть отрицательным"
        )

    return number


def calculate_commercial_result(
    contract_revenue,
    items,
    additional_costs=None,
):
    """
    Рассчитывает экономику тендера.

    contract_revenue:
        Подтверждённая выручка по контракту.
        None означает, что значение неизвестно.

    items:
        Список позиций. Каждая позиция содержит:
        name             — название товара;
        quantity         — количество;
        unit_price       — цена за единицу;
        price_verified   — подтверждена ли цена поставщика.

    additional_costs:
        Подтверждённые дополнительные расходы.
        None означает, что расходы ещё не определены.

    Если хотя бы один обязательный финансовый показатель
    неизвестен или цена не подтверждена, прибыль и маржа
    не рассчитываются.
    """

    if not isinstance(items, list):
        raise ValueError("Необходимо передать список товаров")

    if additional_costs is not None:
        additional_costs = _validate_non_negative(
            additional_costs,
            "additional_costs",
        )

    if contract_revenue is not None:
        contract_revenue = _validate_non_negative(
            contract_revenue,
            "contract_revenue",
        )

    known_purchase_cost = Decimal("0")
    missing_data = []
    processed_items = []

    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise ValueError(
                f"Позиция {index + 1} должна быть словарём"
            )

        allowed_fields = {
            "name",
            "quantity",
            "unit_price",
            "line_total",
            "price_verified",
        }

        unknown_fields = set(item) - allowed_fields

        if unknown_fields:
            raise ValueError(
                f"Неизвестные поля позиции {index + 1}: "
                f"{', '.join(sorted(unknown_fields))}"
            )

        name = item.get("name") or f"Позиция {index + 1}"
        quantity = item.get("quantity")
        unit_price = item.get("unit_price")
        has_line_total = "line_total" in item
        line_total = item.get("line_total")
        price_verified = item.get("price_verified")

        if quantity is None:
            missing_data.append(f"{name}: неизвестно количество")
            processed_items.append({
                "name": name,
                "status": "incomplete",
                "total": None,
            })
            continue

        quantity = _validate_non_negative(
            quantity,
            f"{name}.quantity",
        )

        if has_line_total:
            if line_total is None:
                missing_data.append(
                    f"{name}: неизвестна полная стоимость позиции"
                )
                processed_items.append({
                    "name": name,
                    "status": "incomplete",
                    "total": None,
                })
                continue

            item_total = _validate_non_negative(
                line_total,
                f"{name}.line_total",
            )
        else:
            if unit_price is None:
                missing_data.append(f"{name}: неизвестна цена")
                processed_items.append({
                    "name": name,
                    "status": "incomplete",
                    "total": None,
                })
                continue

            unit_price = _validate_non_negative(
                unit_price,
                f"{name}.unit_price",
            )
            item_total = quantity * unit_price

        if not isinstance(price_verified, bool):
            raise ValueError(
                f"{name}: price_verified должен быть True или False"
            )

        if not price_verified:
            missing_data.append(
                f"{name}: цена поставщика не подтверждена"
            )
            processed_items.append({
                "name": name,
                "status": "unverified",
                "total": None,
            })
            continue

        rounded_item_total = item_total.quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        known_purchase_cost += rounded_item_total

        processed_items.append({
            "name": name,
            "status": "confirmed",
            "total": rounded_item_total,
        })

    if contract_revenue is None:
        missing_data.append("Не определена выручка по контракту")

    if additional_costs is None:
        missing_data.append("Не определены дополнительные расходы")

    if not processed_items:
        missing_data.append("Не добавлены позиции для расчёта")

    all_items_confirmed = bool(processed_items) and all(
        item["status"] == "confirmed"
        for item in processed_items
    )

    complete = (
        all_items_confirmed
        and contract_revenue is not None
        and additional_costs is not None
    )

    known_purchase_cost = known_purchase_cost.quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    total_purchase_cost = (
        known_purchase_cost if all_items_confirmed else None
    )

    gross_profit = None
    gross_margin_percent = None

    if complete:
        gross_profit = (
            contract_revenue
            - total_purchase_cost
            - additional_costs
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        if contract_revenue > 0:
            gross_margin_percent = (
                gross_profit / contract_revenue * Decimal("100")
            ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    return {
        "calculation_status": (
            "complete" if complete else "incomplete"
        ),
        "data_completeness": (
            "Полные данные" if complete else "Неполные данные"
        ),
        "contract_revenue": contract_revenue,
        "known_purchase_cost": known_purchase_cost,
        "total_purchase_cost": total_purchase_cost,
        "additional_costs": additional_costs,
        "gross_profit": gross_profit,
        "gross_margin_percent": gross_margin_percent,
        "missing_data": missing_data,
        "items": processed_items,
    }


def calculate_lot_net_benefit(
    savings_amount: Decimal | int | float | str,
    margin_amount: Decimal | int | float | str,
) -> Decimal:
    """Возвращает суммарную чистую выгоду лота (экономия закупки + торговая маржа) с округлением до копеек."""
    savings = _to_decimal(savings_amount, "savings_amount")
    margin = _to_decimal(margin_amount, "margin_amount")
    return (savings + margin).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def check_lot_budget_limit(
    total_amount: Decimal | int | float | str,
    budget_limit: Decimal | int | float | str,
) -> dict:
    """Сравнивает итоговую сумму лота с лимитом бюджета/НМЦК и возвращает статус и разницу."""
    amount = _to_decimal(total_amount, "total_amount").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    limit = _to_decimal(budget_limit, "budget_limit").quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    delta = (limit - amount).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    within_budget = amount <= limit
    return {
        "total_amount": amount,
        "budget_limit": limit,
        "remaining_budget": delta,
        "overrun_amount": (-delta).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if not within_budget else Decimal("0.00"),
        "within_budget": within_budget,
    }
