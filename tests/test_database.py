from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Connection

from app.db.testing import check_test_connection, get_test_database_url


@pytest.mark.parametrize(
    ("github_actions", "host", "port"),
    [
        ("false", "127.0.0.1", 5434),
        ("false", "localhost", 5434),
        ("true", "127.0.0.1", 5432),
    ],
)
def test_allowed_database_target(
    monkeypatch: pytest.MonkeyPatch, github_actions: str, host: str, port: int
) -> None:
    monkeypatch.setenv("GITHUB_ACTIONS", github_actions)
    monkeypatch.setenv(
        "DATABASE_URL", f"postgresql+asyncpg://test@{host}:{port}/app_test_db"
    )
    assert get_test_database_url().port == port


@pytest.mark.parametrize(
    "url",
    [
        "",
        "invalid",
        "postgresql://test@localhost:5434/app_test_db",
        "postgresql+asyncpg://test@db:5434/app_test_db",
        "postgresql+asyncpg://other@localhost:5434/app_test_db",
        "postgresql+asyncpg://test@localhost:5434/app_db",
        "postgresql+asyncpg://test@localhost:5433/app_test_db",
        "postgresql+asyncpg://test@localhost:5432/app_test_db",
        "postgresql+asyncpg://test@localhost:5434/app_test_db?host=db",
    ],
)
def test_refuse_wrong_database_target(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setenv("DATABASE_URL", url)
    with pytest.raises(ValueError):
        get_test_database_url()


@pytest.mark.parametrize("target", [("app_db", "test"), ("app_test_db", "other")])
def test_refuse_unexpected_database_or_role(target: tuple[str, str]) -> None:
    connection = Mock(spec=Connection)
    connection.exec_driver_sql.return_value.one.return_value = target
    with pytest.raises(RuntimeError):
        check_test_connection(connection)
