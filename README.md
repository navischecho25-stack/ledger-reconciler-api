# Ledger Reconciler API

Motor backend de **Facturación Electrónica, Contabilidad de Partida Doble e Idempotencia de Pagos** construido con **FastAPI**, **SQLAlchemy 2.0** y **Pydantic**.

## Arquitectura y Reglas de Negocio

- **Partida Doble Estricta:** Cada asiento contable (`JournalEntry`) valida a nivel de servicio y de base de datos (`CheckConstraint`) que la suma de débitos sea exactamente igual a la suma de créditos y que ninguna línea tenga débito y crédito simultáneos.
- **Causación Automática:** Al emitir una factura (`POST /api/v1/ledger/invoices`), el sistema calcula impuestos con aritmética decimal exacta (`Decimal`) y genera automáticamente su asiento contable (Débito CxC `130505` / Crédito Ingresos `413501` e IVA `240801`).
- **Webhooks Idempotentes:** El endpoint `POST /api/v1/ledger/webhooks/payments` exige una `idempotency_key` única. Ante reintentos de red de la pasarela de pagos, devuelve el comprobante original (`idempotent_replay: true`) sin duplicar asientos ni alterar saldos.
- **Balance de Prueba en Tiempo Real:** `GET /api/v1/ledger/trial-balance` consolida movimientos por cuenta respetando la naturaleza débito/crédito del Plan Único de Cuentas (PUC).

## Ejecución Local

```bash
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn app.main:app --reload