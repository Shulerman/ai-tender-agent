import argparse
from datetime import date, datetime, timezone
from pathlib import Path
import sys

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.database import SessionLocal
from app.legal_knowledge.article_parser import build_legal_provisions
from app.legal_knowledge.models import LegalAct, LegalVersion
from app.legal_knowledge.service import save_legal_document


def _parse_iso_date(value: str | None) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value.strip())


def _read_document_text(text_file: str | None) -> str:
    if text_file:
        path = Path(text_file)
        if not path.exists():
            raise FileNotFoundError(f"Файл текста акта не найден: {path}")
        return path.read_text(encoding="utf-8")

    if sys.stdin is not None and not sys.stdin.isatty():
        return sys.stdin.read()

    raise ValueError("Укажите --text-file или передайте текст акта через stdin")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Импорт нормативного правового акта, редакции и статей в базу знаний."
    )
    parser.add_argument("--act-id", required=True, help="Уникальный идентификатор акта (например, 44-fz)")
    parser.add_argument("--title", required=True, help="Наименование нормативного акта")
    parser.add_argument("--act-number", required=True, help="Номер акта (например, 44-ФЗ)")
    parser.add_argument("--official-source-url", required=True, help="Официальный URL источника")
    parser.add_argument("--version-id", required=True, help="Идентификатор редакции (например, 44-FZ-2026-10-01)")
    parser.add_argument("--source-url", required=True, help="URL источника конкретной редакции")
    parser.add_argument("--text-file", default=None, help="Путь к UTF-8 текстовому файлу с текстом акта")

    parser.add_argument("--act-date", default=None, help="Дата акта в формате YYYY-MM-DD")
    parser.add_argument("--authority", default=None, help="Орган, принявший акт")
    parser.add_argument("--publication-date", default=None, help="Дата публикации YYYY-MM-DD")
    parser.add_argument("--effective-from", default=None, help="Дата начала действия YYYY-MM-DD")
    parser.add_argument("--effective-to", default=None, help="Дата окончания действия YYYY-MM-DD")
    parser.add_argument("--status", default="Не проверен", help="Статус проверки акта")

    args = parser.parse_args()

    document_text = _read_document_text(args.text_file)
    if not document_text.strip():
        raise ValueError("Текст нормативного акта пуст")

    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)

    legal_act = LegalAct(
        act_id=args.act_id.strip(),
        title=args.title.strip(),
        act_number=args.act_number.strip(),
        act_date=_parse_iso_date(args.act_date),
        authority=args.authority.strip() if args.authority else None,
        official_source_url=args.official_source_url.strip(),
        publication_date=_parse_iso_date(args.publication_date),
        effective_from=_parse_iso_date(args.effective_from),
        effective_to=_parse_iso_date(args.effective_to),
        status=args.status.strip() or "Не проверен",
        last_checked_at=now_dt,
    )

    legal_version = LegalVersion(
        version_id=args.version_id.strip(),
        act_id=legal_act.act_id,
        effective_from=_parse_iso_date(args.effective_from),
        effective_to=_parse_iso_date(args.effective_to),
        source_url=args.source_url.strip(),
        retrieved_at=now_dt,
    )

    provisions = build_legal_provisions(
        document_text=document_text,
        act_id=legal_act.act_id,
        version_id=legal_version.version_id,
    )

    db = SessionLocal()
    try:
        summary = save_legal_document(
            db=db,
            legal_act=legal_act,
            legal_version=legal_version,
            provisions=provisions,
        )
    finally:
        db.close()

    print(
        "OK: imported legal act | "
        f"act_id={summary['act_id']} | "
        f"version_id={summary['version_id']} | "
        f"inserted={summary['inserted_articles']} | "
        f"updated={summary['updated_articles']} | "
        f"removed={summary['removed_articles']} | "
        f"total={summary['total_articles']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
