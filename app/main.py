from contextlib import asynccontextmanager
from fastapi import FastAPI

from app.api.v1.ledger import router as ledger_router
from app.core.config import settings
from app.core.database import Base, SessionLocal, engine
from app.services.ledger_engine import seed_default_accounts


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Crea las tablas y precarga las cuentas PUC mínimas al arrancar
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_default_accounts(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    version="1.0.0",
    description="Motor de Facturación Electrónica, Partida Doble y Conciliación Idempotente",
    lifespan=lifespan,
)

app.include_router(ledger_router, prefix="/api/v1")


@app.get("/health", tags=["System"])
def healthcheck():
    return {"status": "ok", "service": settings.PROJECT_NAME}