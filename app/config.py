from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    bot_token: str
    admin_group_id: int
    owner_telegram_id: int
    webhook_base_url: str = ""
    webhook_secret: str = ""
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/dawit"
    environment: str = "development"


settings = Settings()
