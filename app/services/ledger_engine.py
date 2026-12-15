from decimal import Decimal, ROUND_HALF_UP
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.ledger import (
    Account,
    AccountType,
    Invoice,
    InvoiceStatus,
    JournalEntry,
    JournalLine,
    PaymentEvent,
)
from app.schemas.ledger import InvoiceCreate, JournalLineCreate, PaymentWebhookIn

# Códigos PUC base requeridos por el motor
CODE_CASH_BANK = "111005"      # Bancos Nacionales (Activo)
CODE_AR_CUSTOMERS = "130505"   # Clientes Nacionales / CxC (Activo)
CODE_VAT_PAYABLE = "240801"    # IVA Generado por Pagar (Pasivo)
CODE_REVENUE_SALES = "413501"  # Comercio / Prestación de Servicios (Ingreso)


def seed_default_accounts(db: Session) -> None:
    """Inicializa el Plan Único de Cuentas mínimo si no existe."""
    defaults = [
        (CODE_CASH_BANK, "Bancos Nacionales", AccountType.ASSET),
        (CODE_AR_CUSTOMERS, "Clientes Nacionales (CxC)", AccountType.ASSET),
        (CODE_VAT_PAYABLE, "IVA Generado por Pagar", AccountType.LIABILITY),
        (CODE_REVENUE_SALES, "Ingresos Operacionales", AccountType.REVENUE),
    ]
    for code, name, acc_type in defaults:
        exists = db.scalar(select(Account).where(Account.code == code))
        if not exists:
            db.add(Account(code=code, name=name, account_type=acc_type))
    db.commit()


def _get_account_by_code(db: Session, code: str) -> Account:
    account = db.scalar(select(Account).where(Account.code == code))
    if not account:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Cuenta contable '{code}' no encontrada en el catálogo.",
        )
    return account


def create_journal_entry(
    db: Session,
    reference: str,
    description: str,
    lines_in: list[JournalLineCreate],
) -> JournalEntry:
    """Crea un asiento contable verificando estrictamente la partida doble."""
    if len(lines_in) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Un asiento contable requiere al menos 2 líneas (débito y crédito).",
        )

    total_debit = sum((line.debit for line in lines_in), Decimal("0.00"))
    total_credit = sum((line.credit for line in lines_in), Decimal("0.00"))

    if total_debit != total_credit or total_debit <= Decimal("0.00"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Asiento descuadrado: Débitos ({total_debit}) != Créditos ({total_credit}).",
        )

    entry = JournalEntry(reference=reference, description=description)
    db.add(entry)
    db.flush()  # Obtiene entry.id sin cerrar la transacción

    for line in lines_in:
        if line.debit == 0 and line.credit == 0:
            continue
        account = _get_account_by_code(db, line.account_code)
        db.add(
            JournalLine(
                entry_id=entry.id,
                account_id=account.id,
                debit=line.debit,
                credit=line.credit,
            )
        )

    return entry


def issue_invoice_with_accounting(db: Session, payload: InvoiceCreate) -> Invoice:
    """Emite una factura y registra su causación contable en una sola transacción."""
    existing = db.scalar(
        select(Invoice).where(Invoice.invoice_number == payload.invoice_number)
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"La factura '{payload.invoice_number}' ya existe.",
        )

    tax_amount = (payload.subtotal * payload.tax_rate).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )
    total_amount = payload.subtotal + tax_amount

    invoice = Invoice(
        invoice_number=payload.invoice_number,
        customer_nit=payload.customer_nit,
        customer_name=payload.customer_name,
        subtotal=payload.subtotal,
        tax_amount=tax_amount,
        total_amount=total_amount,
        paid_amount=Decimal("0.00"),
        status=InvoiceStatus.ISSUED,
    )
    db.add(invoice)
    db.flush()

    # Armar líneas de causación: Débito CxC, Crédito Ingreso, Crédito IVA
    journal_lines = [
        JournalLineCreate(account_code=CODE_AR_CUSTOMERS, debit=total_amount),
        JournalLineCreate(account_code=CODE_REVENUE_SALES, credit=payload.subtotal),
    ]
    if tax_amount > Decimal("0.00"):
        journal_lines.append(
            JournalLineCreate(account_code=CODE_VAT_PAYABLE, credit=tax_amount)
        )

    create_journal_entry(
        db=db,
        reference=f"CAUS-{invoice.invoice_number}",
        description=f"Causación factura {invoice.invoice_number} - {invoice.customer_name}",
        lines_in=journal_lines,
    )

    db.commit()
    db.refresh(invoice)
    return invoice


def process_payment_webhook(db: Session, payload: PaymentWebhookIn) -> dict:
    """Procesa un pago con idempotencia estricta y conciliación automática."""
    # 1. Verificación de Idempotencia
    existing_event = db.scalar(
        select(PaymentEvent).where(
            PaymentEvent.idempotency_key == payload.idempotency_key
        )
    )
    if existing_event:
        return {"event": existing_event, "idempotent_replay": True}

    # 2. Buscar factura y validar saldo
    invoice = db.scalar(
        select(Invoice).where(Invoice.invoice_number == payload.invoice_number)
    )
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factura '{payload.invoice_number}' no encontrada.",
        )

    if invoice.status in (InvoiceStatus.PAID, InvoiceStatus.CANCELLED):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"La factura '{invoice.invoice_number}' no admite pagos (estado: {invoice.status.value}).",
        )

    pending_balance = invoice.total_amount - invoice.paid_amount
    if payload.amount > pending_balance:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"El pago ({payload.amount}) excede el saldo pendiente ({pending_balance}).",
        )

    # 3. Generar asiento de recaudo (Débito Bancos / Crédito CxC)
    entry = create_journal_entry(
        db=db,
        reference=f"REC-{payload.gateway_reference}",
        description=f"Recaudo factura {invoice.invoice_number} vía {payload.gateway_reference}",
        lines_in=[
            JournalLineCreate(account_code=CODE_CASH_BANK, debit=payload.amount),
            JournalLineCreate(account_code=CODE_AR_CUSTOMERS, credit=payload.amount),
        ],
    )
    db.flush()

    # 4. Actualizar estado de la factura y guardar evento de pago
    invoice.paid_amount += payload.amount
    invoice.status = (
        InvoiceStatus.PAID
        if invoice.paid_amount == invoice.total_amount
        else InvoiceStatus.PARTIALLY_PAID
    )

    payment_event = PaymentEvent(
        idempotency_key=payload.idempotency_key,
        invoice_id=invoice.id,
        journal_entry_id=entry.id,
        amount=payload.amount,
        gateway_reference=payload.gateway_reference,
    )
    db.add(payment_event)

    db.commit()
    db.refresh(payment_event)
    return {"event": payment_event, "idempotent_replay": False}


def get_trial_balance(db: Session) -> list[dict]:
    """Calcula el Balance de Prueba agrupando débitos y créditos por cuenta."""
    stmt = (
        select(
            Account.id,
            Account.code,
            Account.name,
            Account.account_type,
            func.coalesce(func.sum(JournalLine.debit), Decimal("0.00")).label("total_debit"),
            func.coalesce(func.sum(JournalLine.credit), Decimal("0.00")).label("total_credit"),
        )
        .outerjoin(JournalLine, Account.id == JournalLine.account_id)
        .group_by(Account.id)
        .order_by(Account.code)
    )
    rows = db.execute(stmt).all()

    result = []
    for row in rows:
        debit = Decimal(row.total_debit)
        credit = Decimal(row.total_credit)
        # Naturaleza débito (Activo/Gasto) vs naturaleza crédito (Pasivo/Patrimonio/Ingreso)
        if row.account_type in (AccountType.ASSET, AccountType.EXPENSE):
            balance = debit - credit
        else:
            balance = credit - debit

        result.append(
            {
                "id": row.id,
                "code": row.code,
                "name": row.name,
                "account_type": row.account_type,
                "total_debit": debit,
                "total_credit": credit,
                "balance": balance,
            }
        )
    return result