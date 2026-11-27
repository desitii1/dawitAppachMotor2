from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings


def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://"):]
    return url


def _database_url() -> str:
    return normalize_database_url(settings.database_url)


engine = create_async_engine(_database_url(), pool_pre_ping=True)
SessionFactory = async_sessionmaker(engine, expire_on_commit=False)
