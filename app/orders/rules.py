from datetime import datetime
from enum import StrEnum

from app.core.policy import NO_SHOW_WAIT

ARRIVAL_RADIUS_M = 200


class OrderStatus(StrEnum):
    SEARCHING = "searching"
    WAITING = "waiting"
    EN_ROUTE = "en_route"
    ARRIVED = "arrived"
    IN_TRIP = "in_trip"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    UNFULFILLED = "unfulfilled"
    INTERRUPTED = "interrupted"


class OrderActor(StrEnum):
    PASSENGER = "passenger"
    DRIVER = "driver"
    DISPATCHER = "dispatcher"
    WORKER = "worker"


class AssignmentKind(StrEnum):
    CURRENT = "current"
    NEXT = "next"


class DispatcherReason(StrEnum):
    ARRIVAL_CHECK = "arrival_check"
    NO_SHOW_CHECK = "no_show_check"
    BREAKDOWN = "breakdown"
    ROUTING_ERROR = "routing_error"


INITIAL_STATUS = OrderStatus.SEARCHING

# Исполнитель — инициатор команды, включая последствия для второго заказа.
# Создание и события без смены статуса в граф не входят.
_TRANSITIONS = {
    OrderStatus.SEARCHING: {
        OrderStatus.WAITING: (OrderActor.DRIVER,),
        OrderStatus.EN_ROUTE: (OrderActor.DRIVER,),
        OrderStatus.UNFULFILLED: (OrderActor.WORKER,),
        OrderStatus.CANCELLED: (OrderActor.PASSENGER,),
    },
    OrderStatus.WAITING: {
        OrderStatus.EN_ROUTE: (OrderActor.DRIVER,),
        OrderStatus.SEARCHING: (OrderActor.DISPATCHER,),
        OrderStatus.UNFULFILLED: (OrderActor.DISPATCHER,),
        OrderStatus.CANCELLED: (OrderActor.PASSENGER,),
    },
    OrderStatus.EN_ROUTE: {
        OrderStatus.ARRIVED: (OrderActor.DRIVER, OrderActor.DISPATCHER),
        OrderStatus.SEARCHING: (OrderActor.DISPATCHER,),
        OrderStatus.UNFULFILLED: (OrderActor.DISPATCHER,),
        OrderStatus.CANCELLED: (OrderActor.PASSENGER,),
    },
    OrderStatus.ARRIVED: {
        OrderStatus.IN_TRIP: (OrderActor.DRIVER,),
        OrderStatus.SEARCHING: (OrderActor.DISPATCHER,),
        OrderStatus.UNFULFILLED: (OrderActor.DISPATCHER,),
        OrderStatus.CANCELLED: (
            OrderActor.PASSENGER,
            OrderActor.DRIVER,
            OrderActor.DISPATCHER,
        ),
    },
    OrderStatus.IN_TRIP: {
        OrderStatus.COMPLETED: (OrderActor.DRIVER,),
        OrderStatus.INTERRUPTED: (OrderActor.DISPATCHER,),
    },
}
ACTIVE_STATUSES = frozenset(_TRANSITIONS)


def can_transition(source: OrderStatus, target: OrderStatus, actor: OrderActor) -> bool:
    """Проверяет ребро графа. Принадлежность и условия команды проверяются отдельно."""
    return actor in _TRANSITIONS.get(source, {}).get(target, ())


def order_links_match(
    status: OrderStatus, *, pending_offer: bool, assignment: AssignmentKind | None
) -> bool:
    """Межстрочный инвариант S08. Единственность строк обеспечивают U2 и U4."""
    if status == OrderStatus.SEARCHING:
        return assignment is None
    if pending_offer:
        return False
    if status == OrderStatus.WAITING:
        return assignment == AssignmentKind.NEXT
    if status in ACTIVE_STATUSES:
        return assignment == AssignmentKind.CURRENT
    return assignment is None


def arrival_verified(distance_m: float | None, *, usable: bool) -> bool:
    return usable and distance_m is not None and 0 <= distance_m <= ARRIVAL_RADIUS_M


def no_show_available_at(arrived_at: datetime | None) -> datetime | None:
    return None if arrived_at is None else arrived_at + NO_SHOW_WAIT


def passenger_actions(status: OrderStatus, *, own_order: bool) -> tuple[str, ...]:
    if own_order and can_transition(
        status, OrderStatus.CANCELLED, OrderActor.PASSENGER
    ):
        return ("cancel",)
    return ()


def driver_actions(
    status: OrderStatus,
    *,
    kind: AssignmentKind | None,
    now: datetime,
    arrived_at: datetime | None,
    question: DispatcherReason | None,
) -> tuple[str, ...]:
    """kind относится к своему действующему назначению, иначе передаётся None."""
    if kind != AssignmentKind.CURRENT or question == DispatcherReason.BREAKDOWN:
        return ()
    actions = []
    if can_transition(status, OrderStatus.ARRIVED, OrderActor.DRIVER):
        if question is None:
            actions.append("arrive")
    elif can_transition(status, OrderStatus.IN_TRIP, OrderActor.DRIVER):
        eligible_at = no_show_available_at(arrived_at)
        if question is None and eligible_at is not None:
            actions.append("start")
            if now >= eligible_at:
                actions.append("no_show")
    elif can_transition(status, OrderStatus.COMPLETED, OrderActor.DRIVER):
        if question is None:
            actions.append("complete")
    else:
        return ()
    # Сообщение о поломке доступно и во время проверки прибытия или неявки.
    actions.append("breakdown")
    return tuple(actions)
