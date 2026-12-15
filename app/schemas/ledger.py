from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, Field, field_validator

from app.models.ledger import AccountType, InvoiceStatus, NormalBalance


class AccountResponse(BaseModel):
    id: int
    code: str
    name: str
    account_type: AccountType
    normal_balance: NormalBalance
    is_active: bool

    model_config = {"from_attributes": True}


class InvoiceCreate(BaseModel):
    invoice_number: str = Field(..., min_length=3, max_length=40)
    customer_nit: str = Field(..., min_length=3, max_length=30)
    customer_name: str = Field(..., min_length=2, max_length=160)
    subtotal: Decimal = Field(..., gt=Decimal("0.00"), max_digits=14, decimal_places=2)
    tax_rate: Decimal = Field(default=Decimal("0.19"), ge=Decimal("0.0000"), le=Decimal("1.0000"))

    @field_validator("invoice_number", "customer_nit", "customer_name")
    @classmethod
    def strip_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("El campo no puede estar vacío")
        return cleaned


class InvoiceResponse(BaseModel):
    id: int
    invoice_number: str
    customer_nit: str
    customer_name: str
    subtotal: Decimal
    tax_rate: Decimal
    tax_amount: Decimal
    total_amount: Decimal
    balance_due: Decimal
    status: InvoiceStatus
    journal_entry_id: int | None
    created_at: datetime

    model_config = {"from_attributes": True}


class PaymentWebhookRequest(BaseModel):
    idempotency_key: str = Field(..., min_length=4, max_length=120)
    invoice_number: str = Field(..., min_length=3, max_length=40)
    amount: Decimal = Field(..., gt=Decimal("0.00"), max_digits=14, decimal_places=2)
    gateway_reference: str = Field(..., min_length=2, max_length=100)


class PaymentWebhookResponse(BaseModel):
    id: int
    idempotency_key: str
    invoice_id: int
    journal_entry_id: int
    amount: Decimal
    gateway_reference: str
    received_at: datetime
    idempotent_replay: bool


class CreditNoteCreate(BaseModel):
    credit_note_number: str = Field(..., min_length=3, max_length=40)
    invoice_number: str = Field(..., min_length=3, max_length=40)
    amount: Decimal = Field(..., gt=Decimal("0.00"), max_digits=14, decimal_places=2)
    reason: str = Field(..., min_length=4, max_length=255)


class CreditNoteResponse(BaseModel):
    id: int
    credit_note_number: str
    invoice_id: int
    journal_entry_id: int
    reason: str
    subtotal_reversed: Decimal
    tax_reversed: Decimal
    amount: Decimal
    invoice_status: InvoiceStatus
    invoice_balance_due: Decimal
    issued_at: datetime


class TrialBalanceAccount(BaseModel):
    id: int
    code: str
    name: str
    account_type: AccountType
    total_debit: Decimal
    total_credit: Decimal
    balance: Decimal


class TrialBalanceResponse(BaseModel):
    balanced: bool
    total_debits: Decimal
    total_credits: Decimal
    accounts: list[TrialBalanceAccount]