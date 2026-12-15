from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.ledger import Invoice
from app.schemas.ledger import (
    AccountResponse,
    CreditNoteCreate,
    CreditNoteResponse,
    InvoiceCreate,
    InvoiceResponse,
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    TrialBalanceResponse,
)
from app.services.ledger_engine import (
    create_invoice_and_accrue,
    get_trial_balance,
    issue_credit_note,
    process_payment_webhook,
)

router = APIRouter(prefix="/ledger", tags=["Ledger & Billing"])


@router.get("/accounts", response_model=list[AccountResponse])
def list_accounts(db: Session = Depends(get_db)):
    return db.scalars(select(AccountResponse.model_fields)).all() if False else db.execute(
        select(__import__("app.models.ledger", fromlist=["Account"]).Account).order_by(
            __import__("app.models.ledger", fromlist=["Account"]).Account.code
        )
    ).scalars().all()


@router.post("/invoices", response_model=InvoiceResponse, status_code=status.HTTP_201_CREATED)
def create_invoice(payload: InvoiceCreate, db: Session = Depends(get_db)):
    return create_invoice_and_accrue(db, payload)


@router.get("/invoices/{invoice_number}", response_model=InvoiceResponse)
def get_invoice(invoice_number: str, db: Session = Depends(get_db)):
    invoice = db.execute(
        select(Invoice).where(Invoice.invoice_number == invoice_number)
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Factura no encontrada")
    return invoice


@router.post("/webhooks/payments", response_model=PaymentWebhookResponse)
def receive_payment_webhook(payload: PaymentWebhookRequest, db: Session = Depends(get_db)):
    return process_payment_webhook(db, payload)


@router.post("/credit-notes", response_model=CreditNoteResponse, status_code=status.HTTP_201_CREATED)
def create_credit_note(payload: CreditNoteCreate, db: Session = Depends(get_db)):
    return issue_credit_note(db, payload)


@router.get("/trial-balance", response_model=TrialBalanceResponse)
def trial_balance(db: Session = Depends(get_db)):
    return get_trial_balance(db)