from decimal import Decimal, ROUND_HALF_UP
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.ledger import (
    Account,
    AccountType,
    CreditNote,
    Invoice,
    InvoiceStatus,
    JournalEntry,
    JournalLine,
    NormalBalance,
    PaymentReceipt,
)
from app.schemas.ledger import (
    CreditNoteCreate,
    CreditNoteResponse,
    InvoiceCreate,
    PaymentWebhookRequest,
    PaymentWebhookResponse,
    TrialBalanceAccount,
    TrialBalanceResponse,
)

TWO_PLACES = Decimal("0.01")


def q2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


DEFAULT_ACCOUNTS = [
    ("111005", "Bancos Nacionales", AccountType.ASSET, NormalBalance.DEBIT),
    ("130505", "Clientes Nacionales (CxC)", AccountType.ASSET, NormalBalance.DEBIT),
    ("240801", "IVA Generado por Pagar", AccountType.LIABILITY, NormalBalance.CREDIT),
    ("413501", "Ingresos Operacionales", AccountType.REVENUE, NormalBalance.CREDIT),
]


def seed_default_accounts(db: Session) -> None:
    existing_codes = {code for (code,) in db.execute(select(Account.code)).all()}
    created = False
    for code, name, acc_type, normal_bal in DEFAULT_ACCOUNTS:
        if code not in existing_codes:
            db.add(
                Account(
                    code=code,
                    name=name,
                    account_type=acc_type,
                    normal_balance=normal_bal,
                    is_active=True,
                )
            )
            created = True
    if created:
        db.commit()


def _get_account_by_code(db: Session, code: str) -> Account:
    account = db.execute(select(Account).where(Account.code == code)).scalar_one_or_none()
    if not account or not account.is_active:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Cuenta contable requerida no disponible: {code}",
        )
    return account


def _create_balanced_journal_entry(
    db: Session,
    reference: str,
    description: str,
    lines_spec: list[tuple[str, Decimal, Decimal]],
) -> JournalEntry:
    total_debit = Decimal("0.00")
    total_credit = Decimal("0.00")
    prepared_lines: list[JournalLine] = []

    for acc_code, raw_debit, raw_credit in lines_spec:
        debit = q2(raw_debit)
        credit = q2(raw_credit)
        if debit < Decimal("0.00") or credit < Decimal("0.00"):
            raise HTTPException(status_code=400, detail="Débitos y créditos no pueden ser negativos")
        if debit > Decimal("0.00") and credit > Decimal("0.00"):
            raise HTTPException(status_code=400, detail="Una línea no puede tener débito y crédito a la vez")
        if debit == Decimal("0.00") and credit == Decimal("0.00"):
            raise HTTPException(status_code=400, detail="Una línea debe tener débito o crédito mayor a cero")

        account = _get_account_by_code(db, acc_code)
        total_debit += debit
        total_credit += credit
        prepared_lines.append(JournalLine(account_id=account.id, debit=debit, credit=credit))

    if q2(total_debit) != q2(total_credit):
        raise HTTPException(
            status_code=422,
            detail=f"Asiento desbalanceado: débitos ({total_debit}) != créditos ({total_credit})",
        )

    entry = JournalEntry(reference=reference, description=description, lines=prepared_lines)
    db.add(entry)
    db.flush()
    return entry


def create_invoice_and_accrue(db: Session, payload: InvoiceCreate) -> Invoice:
    existing = db.execute(
        select(Invoice).where(Invoice.invoice_number == payload.invoice_number)
    ).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"La factura {payload.invoice_number} ya existe",
        )

    subtotal = q2(payload.subtotal)
    tax_amount = q2(subtotal * payload.tax_rate)
    total_amount = q2(subtotal + tax_amount)

    lines_spec = [
        ("130505", total_amount, Decimal("0.00")),
        ("413501", Decimal("0.00"), subtotal),
    ]
    if tax_amount > Decimal("0.00"):
        lines_spec.append(("240801", Decimal("0.00"), tax_amount))

    entry = _create_balanced_journal_entry(
        db=db,
        reference=f"INV-{payload.invoice_number}",
        description=f"Causación factura {payload.invoice_number} - {payload.customer_name}",
        lines_spec=lines_spec,
    )

    invoice = Invoice(
        invoice_number=payload.invoice_number,
        customer_nit=payload.customer_nit,
        customer_name=payload.customer_name,
        subtotal=subtotal,
        tax_rate=payload.tax_rate,
        tax_amount=tax_amount,
        total_amount=total_amount,
        balance_due=total_amount,
        status=InvoiceStatus.ISSUED,
        journal_entry_id=entry.id,
    )
    db.add(invoice)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"No se pudo registrar la factura {payload.invoice_number}",
        ) from exc

    db.refresh(invoice)
    return invoice


def process_payment_webhook(db: Session, payload: PaymentWebhookRequest) -> PaymentWebhookResponse:
    existing_receipt = db.execute(
        select(PaymentReceipt).where(PaymentReceipt.idempotency_key == payload.idempotency_key)
    ).scalar_one_or_none()
    if existing_receipt:
        return PaymentWebhookResponse(
            id=existing_receipt.id,
            idempotency_key=existing_receipt.idempotency_key,
            invoice_id=existing_receipt.invoice_id,
            journal_entry_id=existing_receipt.journal_entry_id,
            amount=q2(existing_receipt.amount),
            gateway_reference=existing_receipt.gateway_reference,
            received_at=existing_receipt.received_at,
            idempotent_replay=True,
        )

    invoice = db.execute(
        select(Invoice)
        .where(Invoice.invoice_number == payload.invoice_number)
        .with_for_update()
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factura {payload.invoice_number} no encontrada",
        )

    if invoice.status == InvoiceStatus.VOIDED:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"La factura {invoice.invoice_number} está anulada y no admite pagos",
        )

    if invoice.status == InvoiceStatus.PAID or q2(invoice.balance_due) <= Decimal("0.00"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"La factura {invoice.invoice_number} ya se encuentra saldada",
        )

    payment_amount = q2(payload.amount)
    current_balance = q2(invoice.balance_due)

    if payment_amount > current_balance:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"El pago ({payment_amount}) excede el saldo pendiente ({current_balance})",
        )

    entry = _create_balanced_journal_entry(
        db=db,
        reference=f"PAY-{payload.gateway_reference}",
        description=f"Recaudo factura {invoice.invoice_number} ({payload.gateway_reference})",
        lines_spec=[
            ("111005", payment_amount, Decimal("0.00")),
            ("130505", Decimal("0.00"), payment_amount),
        ],
    )

    new_balance = q2(current_balance - payment_amount)
    invoice.balance_due = new_balance
    invoice.status = InvoiceStatus.PAID if new_balance == Decimal("0.00") else InvoiceStatus.PARTIALLY_PAID

    receipt = PaymentReceipt(
        idempotency_key=payload.idempotency_key,
        invoice_id=invoice.id,
        journal_entry_id=entry.id,
        amount=payment_amount,
        gateway_reference=payload.gateway_reference,
    )
    db.add(receipt)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        replay = db.execute(
            select(PaymentReceipt).where(PaymentReceipt.idempotency_key == payload.idempotency_key)
        ).scalar_one_or_none()
        if replay:
            return PaymentWebhookResponse(
                id=replay.id,
                idempotency_key=replay.idempotency_key,
                invoice_id=replay.invoice_id,
                journal_entry_id=replay.journal_entry_id,
                amount=q2(replay.amount),
                gateway_reference=replay.gateway_reference,
                received_at=replay.received_at,
                idempotent_replay=True,
            )
        raise HTTPException(status_code=409, detail="Conflicto al registrar el pago") from exc

    db.refresh(receipt)
    return PaymentWebhookResponse(
        id=receipt.id,
        idempotency_key=receipt.idempotency_key,
        invoice_id=receipt.invoice_id,
        journal_entry_id=receipt.journal_entry_id,
        amount=q2(receipt.amount),
        gateway_reference=receipt.gateway_reference,
        received_at=receipt.received_at,
        idempotent_replay=False,
    )


def issue_credit_note(db: Session, payload: CreditNoteCreate) -> CreditNoteResponse:
    existing_cn = db.execute(
        select(CreditNote).where(CreditNote.credit_note_number == payload.credit_note_number)
    ).scalar_one_or_none()
    if existing_cn:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"La nota crédito {payload.credit_note_number} ya existe",
        )

    invoice = db.execute(
        select(Invoice)
        .where(Invoice.invoice_number == payload.invoice_number)
        .with_for_update()
    ).scalar_one_or_none()
    if not invoice:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Factura {payload.invoice_number} no encontrada",
        )

    if invoice.status == InvoiceStatus.VOIDED:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"La factura {invoice.invoice_number} ya está anulada",
        )

    cn_amount = q2(payload.amount)
    current_balance = q2(invoice.balance_due)
    if cn_amount > current_balance:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"La nota crédito ({cn_amount}) excede el saldo pendiente de la factura ({current_balance})",
        )

    # Proporción de base gravable e IVA según la factura original
    invoice_total = Decimal(invoice.total_amount)
    subtotal_ratio = Decimal(invoice.subtotal) / invoice_total
    subtotal_reversed = q2(cn_amount * subtotal_ratio)
    tax_reversed = q2(cn_amount - subtotal_reversed)

    lines_spec = [
        ("413501", subtotal_reversed, Decimal("0.00")),
        ("130505", Decimal("0.00"), cn_amount),
    ]
    if tax_reversed > Decimal("0.00"):
        lines_spec.append(("240801", tax_reversed, Decimal("0.00")))

    entry = _create_balanced_journal_entry(
        db=db,
        reference=f"CN-{payload.credit_note_number}",
        description=f"Nota crédito {payload.credit_note_number} sobre factura {invoice.invoice_number}: {payload.reason}",
        lines_spec=lines_spec,
    )

    new_balance = q2(current_balance - cn_amount)
    invoice.balance_due = new_balance
    if new_balance == Decimal("0.00"):
        invoice.status = InvoiceStatus.VOIDED
    elif q2(invoice.total_amount) > new_balance:
        invoice.status = InvoiceStatus.PARTIALLY_PAID

    credit_note = CreditNote(
        credit_note_number=payload.credit_note_number,
        invoice_id=invoice.id,
        journal_entry_id=entry.id,
        reason=payload.reason,
        subtotal_reversed=subtotal_reversed,
        tax_reversed=tax_reversed,
        amount=cn_amount,
    )
    db.add(credit_note)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="Conflicto al registrar la nota crédito") from exc

    db.refresh(credit_note)
    db.refresh(invoice)
    return CreditNoteResponse(
        id=credit_note.id,
        credit_note_number=credit_note.credit_note_number,
        invoice_id=credit_note.invoice_id,
        journal_entry_id=credit_note.journal_entry_id,
        reason=credit_note.reason,
        subtotal_reversed=q2(credit_note.subtotal_reversed),
        tax_reversed=q2(credit_note.tax_reversed),
        amount=q2(credit_note.amount),
        invoice_status=invoice.status,
        invoice_balance_due=q2(invoice.balance_due),
        issued_at=credit_note.issued_at,
    )


def get_trial_balance(db: Session) -> TrialBalanceResponse:
    rows = db.execute(
        select(
            Account.id,
            Account.code,
            Account.name,
            Account.account_type,
            Account.normal_balance,
            func.coalesce(func.sum(JournalLine.debit), Decimal("0.00")).label("total_debit"),
            func.coalesce(func.sum(JournalLine.credit), Decimal("0.00")).label("total_credit"),
        )
        .outerjoin(JournalLine, JournalLine.account_id == Account.id)
        .where(Account.is_active.is_(True))
        .group_by(
            Account.id,
            Account.code,
            Account.name,
            Account.account_type,
            Account.normal_balance,
        )
        .order_by(Account.code.asc())
    ).all()

    total_debits = Decimal("0.00")
    total_credits = Decimal("0.00")
    account_items: list[TrialBalanceAccount] = []

    for row in rows:
        debit_sum = q2(Decimal(row.total_debit))
        credit_sum = q2(Decimal(row.total_credit))
        total_debits += debit_sum
        total_credits += credit_sum

        if row.normal_balance == NormalBalance.DEBIT:
            balance = q2(debit_sum - credit_sum)
        else:
            balance = q2(credit_sum - debit_sum)

        account_items.append(
            TrialBalanceAccount(
                id=row.id,
                code=row.code,
                name=row.name,
                account_type=row.account_type,
                total_debit=debit_sum,
                total_credit=credit_sum,
                balance=balance,
            )
        )

    total_debits = q2(total_debits)
    total_credits = q2(total_credits)

    return TrialBalanceResponse(
        balanced=(total_debits == total_credits),
        total_debits=total_debits,
        total_credits=total_credits,
        accounts=account_items,
    )