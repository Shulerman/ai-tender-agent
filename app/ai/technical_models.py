from pydantic import BaseModel, ConfigDict, Field, model_validator

NOT_SPECIFIED = "Не указано"
EVIDENCE_NOT_CHECKED = "Не проверено"


class TechnicalBaseModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class Evidence(TechnicalBaseModel):
    claim: str
    quote: str
    relevance_status: str = EVIDENCE_NOT_CHECKED
    relevance_explanation: str = ""


class ProductAttribute(TechnicalBaseModel):
    """Одна извлечённая техническая характеристика товара."""

    name: str
    value: str
    unit: str | None = None
    operator: str | None = None
    is_required: bool | None = None
    evidence: list[Evidence] = Field(default_factory=list)


class ProductAnalysis(TechnicalBaseModel):
    name: str
    quantity: str
    unit: str
    technical_characteristics: str = NOT_SPECIFIED
    packaging_requirements: str = NOT_SPECIFIED
    quality_and_standards: str = NOT_SPECIFIED
    attributes: list[ProductAttribute] = Field(default_factory=list)
    quotes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: str = EVIDENCE_NOT_CHECKED
    rejected_quotes: list[str] = Field(default_factory=list)


class TechnicalRequirement(TechnicalBaseModel):
    """Общее техническое требование, не привязанное к одной позиции товара."""

    name: str
    value: str = NOT_SPECIFIED
    unit: str | None = None
    operator: str | None = None
    is_required: bool | None = None
    description: str = ""
    quotes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: str = EVIDENCE_NOT_CHECKED
    rejected_quotes: list[str] = Field(default_factory=list)


class DeliveryRequirement(TechnicalBaseModel):
    delivery_time: str = NOT_SPECIFIED
    scope: str = "неизвестно"
    product_name: str = NOT_SPECIFIED
    batch: str = NOT_SPECIFIED
    stage: str = NOT_SPECIFIED
    delivery_days: int | None = None
    day_type: str = "не указано"
    start_event: str = NOT_SPECIFIED
    delivery_address: str = NOT_SPECIFIED
    quotes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: str = EVIDENCE_NOT_CHECKED
    rejected_quotes: list[str] = Field(default_factory=list)


class DocumentRequirement(TechnicalBaseModel):
    requirement_type: str
    quotes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: str = EVIDENCE_NOT_CHECKED
    rejected_quotes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_requirement(cls, value):
        if isinstance(value, dict):
            value = value.copy()
            if "requirement_type" not in value and "requirement" in value:
                value["requirement_type"] = value.pop("requirement")
        return value


class Risk(TechnicalBaseModel):
    description: str
    quotes: list[str] = Field(default_factory=list)
    evidence: list[Evidence] = Field(default_factory=list)
    evidence_status: str = EVIDENCE_NOT_CHECKED
    rejected_quotes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def normalize_risk(cls, value):
        if isinstance(value, str):
            return {
                "description": value,
                "quotes": [],
            }
        return value


class TechnicalAnalysis(TechnicalBaseModel):
    products: list[ProductAnalysis]
    technical_requirements: list[TechnicalRequirement] = Field(default_factory=list)
    delivery_requirements: list[DeliveryRequirement]
    document_requirements: list[DocumentRequirement]
    risks_and_uncertainties: list[Risk]
    questions_to_customer: list[str]
