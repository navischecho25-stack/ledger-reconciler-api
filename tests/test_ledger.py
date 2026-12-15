from decimal import Decimal
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.main import app
from app.services.ledger_engine import seed_default_accounts

# Base de datos SQLite en memoria aislada para pruebas (no ensucia ledger.db)
SQLALCHEMY_TEST_URL = "sqlite://"
engine = create_engine(
    SQLALCHEMY_TEST_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def override_get_db():
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = override_get_db


@pytest.fixture(autouse=True)
def setup_database():
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    seed_default_accounts(db)
    db.close()
    yield
    Base.metadata.drop_all(bind=engine)


client = TestClient(app)


def test_full_invoice_payment_and_idempotency():
    # 1. Emitir factura por 100.000 + 19% IVA = 119.000
    inv_res = client.post(
        "/api/v1/ledger/invoices",
        json={
            "invoice_number": "FE-TEST-01",
            "customer_nit": "900555444-1",
            "customer_name": "Cliente Prueba SAS",
            "subtotal": "100000.00",
            "tax_rate": "0.19",
        },
    )
    assert inv_res.status_code == 201
    inv_data = inv_res.json()
    assert Decimal(inv_data["tax_amount"]) == Decimal("19000.00")
    assert Decimal(inv_data["total_amount"]) == Decimal("119000.00")
    assert inv_data["status"] == "ISSUED"

    # 2. Primer webhook de pago parcial (50.000)
    pay_payload = {
        "idempotency_key": "idem-key-001",
        "invoice_number": "FE-TEST-01",
        "amount": "50000.00",
        "gateway_reference": "GW-001",
    }
    pay_1 = client.post("/api/v1/ledger/webhooks/payments", json=pay_payload)
    assert pay_1.status_code == 200
    assert pay_1.json()["idempotent_replay"] is False

    # 3. Reintento duplicado del mismo webhook -> debe ser idempotente
    pay_2 = client.post("/api/v1/ledger/webhooks/payments", json=pay_payload)
    assert pay_2.status_code == 200
    assert pay_2.json()["idempotent_replay"] is True
    assert pay_2.json()["id"] == pay_1.json()["id"]
    assert pay_2.json()["journal_entry_id"] == pay_1.json()["journal_entry_id"]

    # 4. Segundo pago por el saldo restante (69.000) -> factura queda PAID
    pay_3 = client.post(
        "/api/v1/ledger/webhooks/payments",
        json={
            "idempotency_key": "idem-key-002",
            "invoice_number": "FE-TEST-01",
            "amount": "69000.00",
            "gateway_reference": "GW-002",
        },
    )
    assert pay_3.status_code == 200
    assert pay_3.json()["idempotent_replay"] is False

    # 5. Validar Balance de Prueba cuadrado y saldos exactos
    tb_res = client.get("/api/v1/ledger/trial-balance")
    assert tb_res.status_code == 200
    tb = tb_res.json()
    assert tb["balanced"] is True
    assert Decimal(tb["total_debits"]) == Decimal(tb["total_credits"])

    balances = {acc["code"]: Decimal(acc["balance"]) for acc in tb["accounts"]}
    assert balances["111005"] == Decimal("119000.00")  # Bancos
    assert balances["130505"] == Decimal("0.00")       # Clientes saldado
    assert balances["240801"] == Decimal("19000.00")   # IVA por pagar
    assert balances["413501"] == Decimal("100000.00")  # Ingresos


def test_reject_overpayment():
    client.post(
        "/api/v1/ledger/invoices",
        json={
            "invoice_number": "FE-TEST-02",
            "customer_nit": "800111222-3",
            "customer_name": "Empresa Sobrepago",
            "subtotal": "50000.00",
            "tax_rate": "0.00",
        },
    )

    res = client.post(
        "/api/v1/ledger/webhooks/payments",
        json={
            "idempotency_key": "idem-overpay-01",
            "invoice_number": "FE-TEST-02",
            "amount": "60000.00",
            "gateway_reference": "GW-OVER-01",
        },
    )
    assert res.status_code == 422
    assert "excede el saldo pendiente" in res.json()["detail"]


def test_reject_duplicate_invoice_number():
    payload = {
        "invoice_number": "FE-DUP-01",
        "customer_nit": "900999888-1",
        "customer_name": "Cliente Duplicado",
        "subtotal": "10000.00",
        "tax_rate": "0.19",
    }
    first = client.post("/api/v1/ledger/invoices", json=payload)
    second = client.post("/api/v1/ledger/invoices", json=payload)
    assert first.status_code == 201
    assert second.status_code == 409