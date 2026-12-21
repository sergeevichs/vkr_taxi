from decimal import ROUND_HALF_UP, Decimal

TARIFF_VERSION = "1"
BASE_RUB = 100
RATE_RUB_PER_KM = 20


def fare_rub(distance_m: Decimal | float | int) -> int:
    """Стоимость только маршрута пассажира. Округление один раз до рублей."""
    meters = Decimal(str(distance_m))
    if not meters.is_finite() or meters < 0:
        raise ValueError("Некорректная длина поездки")
    total = BASE_RUB + RATE_RUB_PER_KM * meters / 1000
    return int(total.to_integral_value(rounding=ROUND_HALF_UP))
