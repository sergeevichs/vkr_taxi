from fastapi import APIRouter, Depends

from app.api.common import PathID, RequestKey, no_body, no_query
from app.auth.dependencies import MobileAccess
from app.db.session import SessionDep
from app.dispatch.answers import Accepted, Declined, answer
from app.drivers import positions, profiles, shifts, state
from app.drivers.schemas import (
    Availability,
    DriverState,
    MyProfile,
    OpenedShift,
    OpenShift,
    PositionResult,
    PositionUpdate,
    Profile,
    ProfileSubmission,
    ShiftNumber,
    ShiftResult,
    VehicleInfo,
    VehicleList,
    VehicleSelection,
    VehicleSubmission,
)
from app.orders.execution import (
    Action,
    Breakdown,
    CompleteTrip,
    Report,
    StartTrip,
    execute,
)
from app.orders.schemas import Receipt

router = APIRouter(
    prefix="/driver", tags=["Водитель"], dependencies=[Depends(no_query)]
)


@router.get("/profile", dependencies=[Depends(no_body)])
async def get_profile(access: MobileAccess, session: SessionDep) -> MyProfile:
    return await profiles.get_profile(session, access)


@router.post("/profile/submit")
async def submit_profile(
    access: MobileAccess,
    key: RequestKey,
    data: ProfileSubmission,
    session: SessionDep,
) -> Profile:
    return await profiles.submit_profile(session, access, key, data)


@router.get("/vehicles", dependencies=[Depends(no_body)])
async def list_vehicles(access: MobileAccess, session: SessionDep) -> VehicleList:
    return await profiles.list_vehicles(session, access)


@router.post("/vehicles", status_code=201)
async def add_vehicle(
    access: MobileAccess,
    key: RequestKey,
    data: VehicleSubmission,
    session: SessionDep,
) -> VehicleInfo:
    return await profiles.submit_vehicle(session, access, key, data)


@router.post("/vehicles/{vehicle_id}/resubmit")
async def resubmit_vehicle(
    vehicle_id: PathID,
    access: MobileAccess,
    key: RequestKey,
    data: VehicleSubmission,
    session: SessionDep,
) -> VehicleInfo:
    return await profiles.submit_vehicle(session, access, key, data, vehicle_id)


@router.put("/selected-vehicle")
async def select_vehicle(
    access: MobileAccess,
    key: RequestKey,
    data: VehicleSelection,
    session: SessionDep,
) -> Profile:
    return await profiles.select_vehicle(session, access, key, data.vehicle_id)


@router.post("/shift/open")
async def open_shift(
    access: MobileAccess, key: RequestKey, data: OpenShift, session: SessionDep
) -> OpenedShift:
    return await shifts.open_shift(session, access, key, data)


@router.put("/shift/availability")
async def set_availability(
    access: MobileAccess, key: RequestKey, data: Availability, session: SessionDep
) -> Availability:
    return await shifts.update_shift(session, access, key, data)


@router.post("/shift/close")
async def close_shift(
    access: MobileAccess, key: RequestKey, data: ShiftNumber, session: SessionDep
) -> ShiftResult:
    return await shifts.update_shift(session, access, key, data)


@router.put("/position")
async def position(
    access: MobileAccess, data: PositionUpdate, session: SessionDep
) -> PositionResult:
    return await positions.update_position(session, access, data)


@router.post("/heartbeat", status_code=204)
async def heartbeat(
    access: MobileAccess, data: ShiftNumber, session: SessionDep
) -> None:
    await positions.heartbeat(session, access, data.shift_no)


@router.get("/state", dependencies=[Depends(no_body)])
async def driver_state(access: MobileAccess, session: SessionDep) -> DriverState:
    return await state.driver_state(session, access)


@router.post("/offers/{offer_id}/accept", dependencies=[Depends(no_body)])
async def accept_offer(
    offer_id: PathID, access: MobileAccess, key: RequestKey, session: SessionDep
) -> Accepted:
    return await answer(session, access, key, offer_id, accept=True)


@router.post("/offers/{offer_id}/decline", dependencies=[Depends(no_body)])
async def decline_offer(
    offer_id: PathID, access: MobileAccess, key: RequestKey, session: SessionDep
) -> Declined:
    return await answer(session, access, key, offer_id, accept=False)


@router.post("/assignments/{assignment_id}/arrive", dependencies=[Depends(no_body)])
async def arrive(
    assignment_id: PathID, access: MobileAccess, key: RequestKey, session: SessionDep
) -> Report:
    return await execute(session, access, key, assignment_id, Action.ARRIVE)


@router.post("/assignments/{assignment_id}/start")
async def start(
    assignment_id: PathID,
    access: MobileAccess,
    key: RequestKey,
    session: SessionDep,
    data: StartTrip,
) -> Receipt:
    return await execute(session, access, key, assignment_id, Action.START, data)


@router.post("/assignments/{assignment_id}/complete")
async def complete(
    assignment_id: PathID,
    access: MobileAccess,
    key: RequestKey,
    session: SessionDep,
    data: CompleteTrip,
) -> Receipt:
    return await execute(session, access, key, assignment_id, Action.COMPLETE, data)


@router.post("/assignments/{assignment_id}/no-show", dependencies=[Depends(no_body)])
async def no_show(
    assignment_id: PathID, access: MobileAccess, key: RequestKey, session: SessionDep
) -> Report:
    return await execute(session, access, key, assignment_id, Action.NO_SHOW)


@router.post("/assignments/{assignment_id}/breakdown")
async def breakdown(
    assignment_id: PathID,
    access: MobileAccess,
    key: RequestKey,
    session: SessionDep,
    data: Breakdown,
) -> Report:
    return await execute(session, access, key, assignment_id, Action.BREAKDOWN, data)
