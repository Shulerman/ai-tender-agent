from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Cm, Pt


def _display(value):
    if value is None or value == "":
        return "—"
    return str(value)


def _money(value, currency="RUB"):
    if value is None:
        return "—"
    return f"{value:,.2f} {currency}".replace(",", " ")


def _format_offer_validity_detail(item):
    """Форматирует срок действия предложения и пометку об истечении срока для экспорта КП."""
    offer = getattr(item, "offer", None)
    valid_until = getattr(offer, "valid_until", None) if offer is not None else None
    refs = getattr(item, "source_references", None)
    if isinstance(refs, str):
        try:
            import json
            refs = json.loads(refs)
        except Exception:
            refs = {}
    if not isinstance(refs, dict):
        refs = {}
    delivery_ref = refs.get("delivery") if isinstance(refs.get("delivery"), dict) else {}
    expiring_soon = bool(delivery_ref.get("is_expiring_soon"))

    if valid_until is None and delivery_ref.get("offer_valid_until"):
        raw_dt = str(delivery_ref.get("offer_valid_until"))
        try:
            valid_until = datetime.fromisoformat(raw_dt)
        except ValueError:
            return f"{raw_dt} (истекает скоро)" if expiring_soon else raw_dt

    if valid_until is None:
        return "истекает скоро" if expiring_soon else "не указан"

    if hasattr(valid_until, "strftime"):
        formatted = valid_until.strftime("%d.%m.%Y")
    else:
        formatted = str(valid_until)
    return f"до {formatted} (истекает скоро)" if expiring_soon else f"до {formatted}"


def _format_delivery_days_detail(item):
    days = item.delivery_time_days_snapshot
    if days is None or days == "":
        return None
    offer = getattr(item, "offer", None)
    day_type = getattr(offer, "delivery_time_day_type", None) if offer is not None else None
    day_type_clean = str(day_type).strip() if day_type is not None else ""
    if day_type_clean and day_type_clean.casefold() != "не указано":
        return f"{_display(days)} ({day_type_clean})"
    return _display(days)


def _item_details(item):
    """Возвращает подтверждённые снимки характеристик и условий предложения."""

    fields = [
        ("Описание товара", item.product_description_snapshot),
        ("Технические характеристики", item.technical_characteristics_snapshot),
        ("Технические атрибуты", item.technical_attributes_snapshot),
        ("Единица товара", item.product_unit_snapshot),
        ("Цена поставщика", item.offer_price_snapshot),
        ("Валюта предложения", item.offer_currency_snapshot),
        ("Единица предложения", item.offer_unit_snapshot),
        ("Доступное количество", item.available_quantity_snapshot),
        ("Статус наличия", item.availability_status_snapshot),
        ("Срок поставки, дней", _format_delivery_days_detail(item)),
        ("Стоимость доставки", item.delivery_cost_snapshot),
        ("Условия оплаты", item.payment_terms_snapshot),
        ("Дата получения предложения", item.offer_received_at_snapshot),
        ("Предложение действительно до", item.offer_valid_until_snapshot),
        ("Статус проверки предложения", item.offer_verification_status_snapshot),
        ("Статус технического соответствия", item.match_status_snapshot),
        ("Оценка соответствия", item.match_score_snapshot),
        ("Подтверждённые характеристики", item.confirmed_characteristics_snapshot),
        ("Недостающие характеристики", item.missing_characteristics_snapshot),
        ("Расхождения", item.discrepancies_snapshot),
        ("Статус подтверждения доказательств", item.evidence_status_snapshot),
        ("Ссылки на доказательства", item.evidence_references_snapshot),
        ("Дата проверки характеристик", item.evidence_verified_at_snapshot),
        ("Проверивший характеристики", item.evidence_verified_by_snapshot),
        ("Основание проверки", item.evidence_basis_snapshot),
        ("Источник подтверждения", item.evidence_reference_snapshot),
        ("Примечания к проверке", item.evidence_notes_snapshot),
        ("Исходные ссылки", item.source_references),
        ("Примечания к позиции", item.notes),
        ("Рекомендация", item.recommendation),
    ]
    return [(label, _display(value)) for label, value in fields if value is not None and value != ""]

def create_commercial_proposal_docx(proposal, tender, items):
    """Формирует DOCX строго из сохранённых снимков версии КП."""

    document = Document()
    section = document.sections[0]
    section.top_margin = Cm(1.8)
    section.bottom_margin = Cm(1.8)
    section.left_margin = Cm(2)
    section.right_margin = Cm(2)

    styles = document.styles
    styles["Normal"].font.name = "Arial"
    styles["Normal"].font.size = Pt(9)

    title = document.add_heading("КОММЕРЧЕСКОЕ ПРЕДЛОЖЕНИЕ", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    paragraph.add_run(
        f"Версия № {proposal.version} от "
        f"{proposal.generated_at:%d.%m.%Y}"
    )

    document.add_heading("Сведения о закупке", level=1)
    info = document.add_table(rows=0, cols=2)
    info.style = "Table Grid"

    tender_fields = [
        ("Номер закупки", tender.tender_id),
        ("Наименование", tender.title),
        ("Заказчик", tender.customer),
        ("Адрес заказчика", tender.customer_address),
        ("Адрес поставки", tender.delivery_address),
        ("Контактный телефон", tender.customer_phone),
        ("Электронная почта", tender.customer_email),
    ]
    for label, value in tender_fields:
        cells = info.add_row().cells
        cells[0].text = label
        cells[1].text = _display(value)

    document.add_heading("Предлагаемые товары", level=1)
    headers = [
        "№",
        "Наименование товара",
        "Артикул",
        "Производитель",
        "Поставщик",
        "Количество",
        "Срок поставки",
        "Срок действия оферты",
        "Цена за единицу",
        "Стоимость",
    ]
    table = document.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"

    for cell, value in zip(table.rows[0].cells, headers):
        cell.text = value
        for paragraph in cell.paragraphs:
            for run in paragraph.runs:
                run.bold = True

    for item in items:
        cells = table.add_row().cells
        delivery_text = _format_delivery_days_detail(item) or "—"
        validity_text = _format_offer_validity_detail(item) or "—"
        values = [
            _display(item.position_number),
            _display(item.product_name_snapshot),
            _display(item.product_article_snapshot),
            _display(item.manufacturer_name_snapshot),
            _display(item.supplier_name_snapshot),
            f"{_display(item.quantity)} {_display(item.unit)}",
            delivery_text,
            validity_text,
            _money(item.unit_price, item.currency),
            _money(item.line_total, item.currency),
        ]
        for cell, value in zip(cells, values):
            cell.text = str(value)

    document.add_heading("Детализация и подтверждения", level=1)
    for item in items:
        document.add_heading(
            f"Позиция {_display(item.position_number)} — {_display(item.product_name_snapshot)}",
            level=2,
        )
        details_table = document.add_table(rows=0, cols=2)
        details_table.style = "Table Grid"
        for label, value in _item_details(item):
            cells = details_table.add_row().cells
            cells[0].text = label
            cells[1].text = value
    document.add_heading("Итоговая стоимость", level=1)
    total = document.add_paragraph()
    total.add_run(
        _money(proposal.total_amount, proposal.currency)
    ).bold = True

    document.add_paragraph(
        "Сроки поставки и условия оплаты согласовываются "
        "согласно условиям соответствующих предложений поставщиков."
    )

    output_dir = Path("data/commercial_proposals")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / (
        f"commercial_proposal_{proposal.id}_v{proposal.version}.docx"
    )
    document.save(output_path)
    return output_path

def create_commercial_proposal_xlsx(proposal, tender, items):
    """Формирует XLSX строго из сохранённых снимков версии КП."""

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Коммерческое предложение"

    sheet.merge_cells("A1:M1")
    sheet["A1"] = "КОММЕРЧЕСКОЕ ПРЕДЛОЖЕНИЕ"
    sheet["A1"].font = Font(name="Arial", size=16, bold=True)
    sheet["A1"].alignment = Alignment(horizontal="center")

    sheet.append([])
    sheet.append(["Версия", proposal.version, "Дата", proposal.generated_at.strftime("%d.%m.%Y")])
    sheet.append(["Номер закупки", _display(tender.tender_id)])
    sheet.append(["Наименование закупки", _display(tender.title)])
    sheet.append(["Заказчик", _display(tender.customer)])
    sheet.append(["Адрес заказчика", _display(tender.customer_address)])
    sheet.append(["Адрес поставки", _display(tender.delivery_address)])
    sheet.append([])

    headers = [
        "№", "Требование", "Товар", "Артикул", "Производитель",
        "Поставщик", "Количество", "Ед. изм.", "Срок поставки", "Срок действия оферты",
        "Цена за единицу", "Стоимость", "Статус цены",
    ]
    header_row = sheet.max_row + 1
    sheet.append(headers)

    for cell in sheet[header_row]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="244062")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    for item in items:
        sheet.append([
            item.position_number,
            _display(item.requirement_text_snapshot),
            _display(item.product_name_snapshot),
            _display(item.product_article_snapshot),
            _display(item.manufacturer_name_snapshot),
            _display(item.supplier_name_snapshot),
            float(item.quantity) if item.quantity is not None else None,
            _display(item.unit),
            _format_delivery_days_detail(item), _format_offer_validity_detail(item) or "—",
            float(item.unit_price) if item.unit_price is not None else None,
            float(item.line_total) if item.line_total is not None else None,
            _display(item.price_verification_status),
        ])

    sheet.append([])
    sheet.append([
        "ИТОГО", None, None, None, None, None, None, None, None, None, None,
        float(proposal.total_amount) if proposal.total_amount is not None else None,
        proposal.currency,
    ])
    total_row_idx = sheet.max_row
    sheet.cell(total_row_idx, 1).font = Font(bold=True)
    sheet.cell(total_row_idx, 12).font = Font(bold=True)
    sheet.cell(total_row_idx, 12).number_format = '#,##0.00'

    for row in sheet.iter_rows(min_row=1):
        for cell in row:
            cell.alignment = Alignment(
                vertical="top",
                wrap_text=True,
            )
    for row in range(header_row + 1, total_row_idx):
        sheet.cell(row, 11).number_format = '#,##0.00'
        sheet.cell(row, 12).number_format = '#,##0.00'
    sheet.freeze_panes = f"A{header_row + 1}"
    sheet.auto_filter.ref = f"A{header_row}:M{header_row + len(items)}"

    widths = [8, 38, 30, 18, 22, 24, 14, 12, 20, 22, 18, 18, 18]
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.orientation = "landscape"

    details_sheet = workbook.create_sheet("Детали и подтверждения")
    details_sheet.append(["№ позиции", "Товар", "Параметр", "Значение"])
    for cell in details_sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="244062")
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

    for item in items:
        for label, value in _item_details(item):
            details_sheet.append([
                item.position_number,
                _display(item.product_name_snapshot),
                label,
                value,
            ])

    details_sheet.freeze_panes = "A2"
    details_sheet.auto_filter.ref = details_sheet.dimensions
    for column, width in {"A": 12, "B": 32, "C": 34, "D": 70}.items():
        details_sheet.column_dimensions[column].width = width
    for row in details_sheet.iter_rows():
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    output_dir = Path("data/commercial_proposals")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / (
        f"commercial_proposal_{proposal.id}_v{proposal.version}.xlsx"
    )
    workbook.save(output_path)
    return output_path
