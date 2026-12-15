from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.core.database import get_db
from app.models.ledger import Account, Invoice, JournalEntry
from app.schemas.ledger import (
    AccountCreate,
    AccountOut,
    InvoiceCreate,
    InvoiceOut,
    JournalEntryOut,
    PaymentReceiptOut,
    PaymentWebhookIn,
)
from app.services.ledger_engine import (
    get_trial_balance,
    issue_invoice_with_accounting,
    process_payment_webhook,
)

router = APIRouter(prefix="/ledger", tags=["Ledger & Reconciliation"])


@router.post("/accounts", response_model=AccountOut, status_code=status.HTTP_201_CREATED)
def create_account(payload: AccountCreate, db: Session = Depends(get_db)):
    exists = db.scalar(select(Account).where(Account.code == payload.code))
    if exists:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"La cuenta '{payload.code}' ya está registrada.",
        )
    account = Account(
        code=payload.code,
        name=payload.name,
        account_type=payload.account_type,
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


@router.get("/trial-balance")
def read_trial_balance(db: Session = Depends(get_db)):
    """Devuelve el Balance de Prueba y valida que Débitos Totales == Créditos Totales."""
    accounts = get_trial_balance(db)
    total_debits = sum(a["total_debit"] for a in accounts)
    total_credits = sum(a["total_credit"] for a in accounts)
    return {
        "balanced": total_debits == total_credits,
        "total_debits": total_debits,
        "total_credits": total_credits,
        "accounts": accounts,
    }


@router.post("/invoices", response_model=InvoiceOut, status_code=status.HTTP_201_CREATED)
def create_invoice(payload: InvoiceCreate, db: Session = Depends(get_db)):
    """Emite una factura y genera automáticamente su asiento de causación."""
    return issue_invoice_with_accounting(db, payload)


@router.get("/invoices", response_model=list[InvoiceOut])
def list_invoices(db: Session = Depends(get_db)):
    return list(db.scalars(select(Invoice).order_by(Invoice.id.desc())).all())


@router.post("/webhooks/payments", response_model=PaymentReceiptOut)
def receive_payment_webhook(payload: PaymentWebhookIn, db: Session = Depends(get_db)):
    """
    Endpoint idempotente para pasarelas de pago.
    Si se envía la misma 'idempotency_key' varias veces, retorna el recibo original sin duplicar.
    """
    result = process_payment_webhook(db, payload)
    event = result["event"]
    return PaymentReceiptOut(
        id=event.id,
        idempotency_key=event.idempotency_key,
        invoice_id=event.invoice_id,
        journal_entry_id=event.journal_entry_id,
        amount=event.amount,
        gateway_reference=event.gateway_reference,
        received_at=event.received_at,
        idempotent_replay=result["idempotent_replay"],
    )


@router.get("/journal-entries", response_model=list[JournalEntryOut])
def list_journal_entries(db: Session = Depends(get_db)):
    """Lista todos los asientos contables inmutables con sus líneas débito/crédito."""
    stmt = (
        select(JournalEntry)
        .options(selectinload(JournalEntry.lines))
        .order_by(JournalEntry.id.desc())
    )
    return list(db.scalars(stmt).all())