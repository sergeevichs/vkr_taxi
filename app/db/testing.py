"""Проверки выделенной PostgreSQL для pytest и тестовых миграций."""

import os

from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import ArgumentError


def get_test_database_url() -> URL:
    # Не подставлять рабочий адрес из .env при пропущенной переменной процесса.
    try:
        url = make_url(os.environ.get("DATABASE_URL", ""))
    except (ArgumentError, ValueError):
        raise ValueError("Для тестов требуется корректный DATABASE_URL") from None

    expected_port = 5432 if os.environ.get("GITHUB_ACTIONS") == "true" else 5434
    if (
        url.drivername != "postgresql+asyncpg"
        or url.host not in {"127.0.0.1", "localhost"}
        or url.port != expected_port
        or url.username != "test"
        or url.database != "app_test_db"
        or url.query
    ):
        raise ValueError("Ожидается локальная тестовая БД на выделенном порту")
    return url


def check_test_connection(connection: Connection) -> None:
    target = connection.exec_driver_sql("SELECT current_database(), current_user").one()
    if target != ("app_test_db", "test"):
        raise RuntimeError("Фактическая база или роль отличается от тестовой")
