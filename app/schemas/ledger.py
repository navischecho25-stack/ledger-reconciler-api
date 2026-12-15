from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from app.models.ledger import AccountType, InvoiceStatus


# --- Cuentas Contables (PUC) ---
class AccountCreate(BaseModel):
    code: str = Field(..., min_length=2, max_length=20, examples=["111005"])
    name: str = Field(..., min_length=3, max_length=120, examples=["Bancos Nacionales"])
    account_type: AccountType


class AccountOut(BaseModel):
    id: int
    code: str
    name: str
    account_type: AccountType
    balance: Decimal = Decimal("0.00")

    model_config = ConfigDict(from_attributes=True)


# --- Asientos Contables ---
class JournalLineCreate(BaseModel):
    account_code: str
    debit: Decimal = Field(default=Decimal("0.00"), ge=0, decimal_places=2)
    credit: Decimal = Field(default=Decimal("0.00"), ge=0, decimal_places=2)


class JournalLineOut(BaseModel):
    id: int
    account_id: int
    debit: Decimal
    credit: Decimal

    model_config = ConfigDict(from_attributes=True)


class JournalEntryOut(BaseModel):
    id: int
    reference: str
    description: str
    posted_at: datetime
    lines: list[JournalLineOut]

    model_config = ConfigDict(from_attributes=True)


# --- Facturas ---
class InvoiceCreate(BaseModel):
    invoice_number: str = Field(..., min_length=3, max_length=40, examples=["FE-1001"])
    customer_nit: str = Field(..., min_length=5, max_length=30, examples=["900123456-1"])
    customer_name: str = Field(..., min_length=2, max_length=150, examples=["Comercializadora Sinú SAS"])
    subtotal: Decimal = Field(..., gt=0, decimal_places=2)
    tax_rate: Decimal = Field(default=Decimal("0.19"), ge=0, le=1)

    @field_validator("subtotal")
    @classmethod
    def validate_positive(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("El subtotal debe ser mayor a cero")
        return v


class InvoiceOut(BaseModel):
    id: int
    invoice_number: str
    customer_nit: str
    customer_name: str
    subtotal: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    paid_amount: Decimal
    status: InvoiceStatus
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


# --- Pagos y Conciliación (Webhook Idempotente) ---
class PaymentWebhookIn(BaseModel):
    idempotency_key: str = Field(..., min_length=8, max_length=100, examples=["evt_wompi_99887766"])
    invoice_number: str = Field(..., examples=["FE-1001"])
    amount: Decimal = Field(..., gt=0, decimal_places=2)
    gateway_reference: str = Field(..., min_length=3, max_length=100, examples=["TXN-2026-001"])


class PaymentReceiptOut(BaseModel):
    id: int
    idempotency_key: str
    invoice_id: int
    journal_entry_id: int
    amount: Decimal
    gateway_reference: str
    received_at: datetime
    idempotent_replay: bool = False

    model_config = ConfigDict(from_attributes=True)