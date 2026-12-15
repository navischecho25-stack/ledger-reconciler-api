from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    PROJECT_NAME: str = "Ledger Reconciler API"
    DATABASE_URL: str = "sqlite:///./ledger.db"

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()