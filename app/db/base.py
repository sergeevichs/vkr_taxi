from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, Double, MetaData, Numeric, Text
from sqlalchemy.orm import DeclarativeBase

NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_N_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        float: Double(),
        Decimal: Numeric(),
        str: Text(),
    }


def enum_values(values: Iterable[StrEnum]) -> str:
    """Стабильный фрагмент DDL только для констант перечисления."""
    return "(" + ", ".join(f"'{value}'" for value in sorted(values)) + ")"


def enum_check(column: str, values: type[StrEnum]) -> CheckConstraint:
    return CheckConstraint(f"{column} IN {enum_values(values)}", name=column)


def measure_check(column: str) -> CheckConstraint:
    # В PostgreSQL NaN больше Infinity. Обе границы нужны и для numeric.
    return CheckConstraint(
        f"{column} >= 0 AND {column} < 'Infinity'::numeric", name=column
    )
