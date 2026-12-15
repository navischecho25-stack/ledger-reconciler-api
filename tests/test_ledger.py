from decimal import Decimal
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.services.ledger_engine import seed_default_accounts

engine = create_engine(
    "sqlite://",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base.metadata.create_all(bind=engine)
with TestingSessionLocal() as db:
    seed_default_accounts(db)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db
client = TestClient(app)


def test_invoice_partial_and_full_payment_trial_balance():
    inv_res = client.post(
        "/api/v1/ledger/invoices",
        json={
            "invoice_number": "FE-1001",
            "customer_nit": "900111222-1",
            "customer_name": "Comercializadora Caribe",
            "subtotal": "200000.00",
            "tax_rate": "0.19",
        },
    )
    assert inv_res.status_code == 201
    inv_data = inv_res.json()
    assert Decimal(inv_data["total_amount"]) == Decimal("238000.00")
    assert inv_data["status"] == "ISSUED"

    pay1 = client.post(
        "/api/v1/ledger/webhooks/payments",
        json={
            "idempotency_key": "idem-fe1001-1",
            "invoice_number": "FE-1001",
            "amount": "100000.00",
            "gateway_reference": "GW-1001-A",
        },
    )
    assert pay1.status_code == 200
    assert pay1.json()["idempotent_replay"] is False

    inv_partial = client.get("/api/v1/ledger/invoices/FE-1001").json()
    assert inv_partial["status"] == "PARTIALLY_PAID"
    assert Decimal(inv_partial["balance_due"]) == Decimal("138000.00")

    pay2 = client.post(
        "/api/v1/ledger/webhooks/payments",
        json={
            "idempotency_key": "idem-fe1001-2",
            "invoice_number": "FE-1001",
            "amount": "138000.00",
            "gateway_reference": "GW-1001-B",
        },
    )
    assert pay2.status_code == 200

    inv_paid = client.get("/api/v1/ledger/invoices/FE-1001").json()
    assert inv_paid["status"] == "PAID"
    assert Decimal(inv_paid["balance_due"]) == Decimal("0.00")

    tb = client.get("/api/v1/ledger/trial-balance").json()
    assert tb["balanced"] is True
    assert Decimal(tb["total_debits"]) == Decimal(tb["total_credits"])


def test_credit_note_voids_invoice_and_blocks_payment():
    inv_res = client.post(
        "/api/v1/ledger/invoices",
        json={
            "invoice_number": "FE-CN-01",
            "customer_nit": "900777888-2",
            "customer_name": "Cliente Nota Credito",
            "subtotal": "100000.00",
            "tax_rate": "0.19",
        },
    )
    assert inv_res.status_code == 201

    cn_res = client.post(
        "/api/v1/ledger/credit-notes",
        json={
            "credit_note_number": "NC-001",
            "invoice_number": "FE-CN-01",
            "amount": "119000.00",
            "reason": "Anulación total por devolución",
        },
    )
    assert cn_res.status_code == 201
    cn_data = cn_res.json()
    assert cn_data["invoice_status"] == "VOIDED"
    assert Decimal(cn_data["invoice_balance_due"]) == Decimal("0.00")

    pay_res = client.post(
        "/api/v1/ledger/webhooks/payments",
        json={
            "idempotency_key": "idem-void-01",
            "invoice_number": "FE-CN-01",
            "amount": "10000.00",
            "gateway_reference": "GW-VOID-01",
        },
    )
    assert pay_res.status_code == 422

    tb = client.get("/api/v1/ledger/trial-balance").json()
    assert tb["balanced"] is True
    assert Decimal(tb["total_debits"]) == Decimal(tb["total_credits"])