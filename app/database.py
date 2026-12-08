from datetime import timezone, datetime
def utcnow_naive(): return datetime.now(timezone.utc).replace(tzinfo=None)
import os
os.environ.setdefault("DATABASE_URL", "sqlite:///./test_ai_tender.db")
os.environ.setdefault("POSTGRES_PASSWORD", "test_password")
from pydantic_settings import BaseSettings, SettingsConfigDict

from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    Boolean,
    String,
    Float,
    DateTime,
    Date,
    Text,
    ForeignKey,
    UniqueConstraint,
)

from sqlalchemy.orm import declarative_base, sessionmaker


class Settings(BaseSettings):
    DATABASE_URL: str
    POSTGRES_PASSWORD: str

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
    )


settings = Settings()

connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


class TenderDB(Base):
    __tablename__ = "tenders"

    id = Column(Integer, primary_key=True, index=True)
    tender_id = Column(String, unique=True, index=True, nullable=False)
    title = Column(String, nullable=False)
    customer = Column(String, nullable=True)
    price = Column(Float, nullable=True)
    region = Column(String, nullable=True)
    law = Column(String, nullable=True)
    status = Column(String, default="new")

    customer_phone = Column(String, nullable=True)
    customer_email = Column(String, nullable=True)
    customer_address = Column(String, nullable=True)
    delivery_address = Column(String, nullable=True)

    application_start = Column(DateTime, nullable=True)
    application_end = Column(DateTime, nullable=True)
    price_procedure_date = Column(DateTime, nullable=True)
    results_date = Column(DateTime, nullable=True)


class SearchQueryDB(Base):
    __tablename__ = "tender_search_queries"

    id = Column(Integer, primary_key=True, index=True)
    query = Column(String(500), nullable=False, unique=True)
    region = Column(String(200), nullable=True, index=True)
    enabled = Column(Boolean, nullable=False, default=True, index=True)
    created_at = Column(DateTime, nullable=False, default=utcnow_naive)
    updated_at = Column(DateTime, nullable=False, default=utcnow_naive, onupdate=utcnow_naive)


class TenderSearchRunDB(Base):
    __tablename__ = "tender_search_runs"

    id = Column(Integer, primary_key=True, index=True)
    started_at = Column(DateTime, nullable=False, default=utcnow_naive)
    finished_at = Column(DateTime, nullable=True)
    status = Column(String(20), nullable=False, default="running")
    triggered_by = Column(String(20), nullable=False, default="manual")
    queries_total = Column(Integer, nullable=False, default=0)
    queries_succeeded = Column(Integer, nullable=False, default=0)
    queries_failed = Column(Integer, nullable=False, default=0)
    found = Column(Integer, nullable=False, default=0)
    created = Column(Integer, nullable=False, default=0)
    updated = Column(Integer, nullable=False, default=0)


class TenderSearchRunQueryDB(Base):
    __tablename__ = "tender_search_run_queries"

    id = Column(Integer, primary_key=True, index=True)
    run_id = Column(
        Integer,
        ForeignKey("tender_search_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    search_query_id = Column(
        Integer,
        ForeignKey("tender_search_queries.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    query_text = Column(String(500), nullable=False)
    status = Column(String(20), nullable=False, default="running")
    started_at = Column(DateTime, nullable=False, default=utcnow_naive)
    finished_at = Column(DateTime, nullable=True)
    found = Column(Integer, nullable=False, default=0)
    created = Column(Integer, nullable=False, default=0)
    updated = Column(Integer, nullable=False, default=0)
    error_type = Column(String(100), nullable=True)
    error_message = Column(Text, nullable=True)


class LegalActDB(Base):
    __tablename__ = "legal_acts"

    act_id = Column(String, primary_key=True)
    title = Column(Text, nullable=False)
    act_number = Column(String, nullable=False)
    act_date = Column(Date, nullable=True)

    authority = Column(String, nullable=True)
    official_source_url = Column(Text, nullable=False)

    publication_date = Column(Date, nullable=True)
    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)

    status = Column(String, default="Не проверен")
    last_checked_at = Column(DateTime, nullable=True)


class LegalVersionDB(Base):
    __tablename__ = "legal_versions"

    version_id = Column(String, primary_key=True)

    act_id = Column(
        String,
        ForeignKey("legal_acts.act_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    effective_from = Column(Date, nullable=True)
    effective_to = Column(Date, nullable=True)

    source_url = Column(Text, nullable=False)
    retrieved_at = Column(DateTime, nullable=True)


class LegalProvisionDB(Base):
    __tablename__ = "legal_provisions"

    __table_args__ = (
        UniqueConstraint(
            "version_id",
            "article_number",
            name="uq_legal_provision_version_article",
        ),
    )

    provision_id = Column(String, primary_key=True)

    version_id = Column(
        String,
        ForeignKey("legal_versions.version_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    article_number = Column(String, nullable=False)
    title = Column(Text, nullable=True)
    text = Column(Text, nullable=False)


def ensure_search_query_region_column(bind_engine) -> None:
    from sqlalchemy import inspect, text

    inspector = inspect(bind_engine)
    if not inspector.has_table("tender_search_queries"):
        return
    columns = {col["name"] for col in inspector.get_columns("tender_search_queries")}
    if "region" not in columns:
        with bind_engine.begin() as conn:
            conn.execute(text("ALTER TABLE tender_search_queries ADD COLUMN region VARCHAR(200)"))
