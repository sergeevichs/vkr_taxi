"""Представление диспетчерской. Часы и подписи общие для всех четырёх страниц."""

from datetime import datetime
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import Request, Response
from fastapi.templating import Jinja2Templates

from app.core.errors import ServiceError
from app.dispatcher.forms import LOGIN, SESSION, csrf_token, login_id, set_cookie

ROOT = Path(__file__).parent
MOSCOW = ZoneInfo("Europe/Moscow")
templates = Jinja2Templates(directory=ROOT / "templates")
STATUSES = {
    "searching": "Поиск машины",
    "waiting": "Ожидает освобождения",
    "en_route": "Едет к пассажиру",
    "arrived": "Прибыл",
    "in_trip": "В поездке",
    "completed": "Завершён",
    "cancelled": "Отменён",
    "unfulfilled": "Не выполнен",
    "interrupted": "Прерван",
}
REVIEWS = {"pending": "На проверке", "approved": "Допущено", "rejected": "Отклонено"}
REASONS = {
    "arrival_check": "Проверка прибытия",
    "no_show_check": "Проверка неявки",
    "breakdown": "Поломка",
    "routing_error": "Ошибка маршрутизации",
    "passenger_cancelled": "Отмена пассажиром",
    "no_show": "Пассажир не вышел",
    "completed": "Оплата получена",
    "queue_exhausted": "Очередь исчерпана",
    "no_driver": "Нет подходящих машин",
    "invalid_response": "Некорректный ответ OSRM",
    "unavailable": "Нет ответа от OSRM",
}
EVENTS = {
    "created": "Заказ зарегистрирован",
    "offer_sent": "Выдано предложение",
    "offer_declined": "Водитель отказался",
    "offer_expired": "Срок предложения истёк",
    "offer_revoked": "Предложение отозвано",
    "assigned": "Водитель принял заказ",
    "pickup_started": "Началась подача",
    "arrived": "Водитель прибыл",
    "trip_started": "Поездка началась",
    "completed": "Поездка завершена",
    "cancelled": "Заказ отменён",
    "unfulfilled": "Заказ не выполнен",
    "interrupted": "Поездка прервана",
    "review_requested": "Нужна проверка",
    "report_rejected": "Сообщение отклонено",
    "search_restarted": "Повторный поиск",
    "search_resumed": "Поиск возобновлён",
}
CHOICES = {
    "confirm_arrival": "Подтвердить прибытие",
    "confirm_no_show": "Подтвердить неявку",
    "confirm_breakdown": "Подтвердить поломку",
    "confirm_unavailable": "Подтвердить недоступность",
    "resume_search": "Возобновить поиск",
    "reject_report": "Отклонить сообщение",
}
OUTCOMES = {
    "pending": "Ожидание ответа",
    "accepted": "Принято",
    "expired": "Срок истёк",
    "declined": "Отказ",
    "revoked": "Отозвано",
}


def local_time(value: datetime | str | None, fmt: str = "%d.%m.%Y, %H:%M:%S") -> str:
    if not value:
        return "—"
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.astimezone(MOSCOW).strftime(fmt)


templates.env.filters["local_time"] = local_time
templates.env.globals.update(
    statuses=STATUSES,
    reviews=REVIEWS,
    reasons=REASONS,
    events=EVENTS,
    choices=CHOICES,
    outcomes=OUTCOMES,
    request_key=uuid4,
)


def page(
    request: Request, name: str, *, error: ServiceError | None = None, **context
) -> Response:
    anonymous = name == "login"
    token = login_id(request) if anonymous else request.cookies.get(SESSION)
    headers = {
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    }
    if error and error.retry_after is not None:
        headers["Retry-After"] = str(error.retry_after)
    response = templates.TemplateResponse(
        request=request,
        name=f"{name}.html",
        context={
            "screen": name,
            "error": error,
            "csrf_token": csrf_token(token) if token else None,
            **context,
        },
        status_code=error.status if error else 200,
        headers=headers,
    )
    if anonymous:
        set_cookie(response, LOGIN, token, age=900)
    return response
