"""Проверки контрактов мобильного API, диспетчерской и WebSocket."""

from app.dispatcher.router import router as dispatcher
from app.main import app
from app.notifications.router import router as signals

# Метод и путь → код успешного ответа и обязательность Idempotency-Key.
MOBILE = {
    ("POST", "/auth/otp/request"): ("200", False),
    ("POST", "/auth/otp/verify"): ("200", False),
    ("POST", "/auth/refresh"): ("200", False),
    ("POST", "/auth/logout"): ("204", False),
    ("GET", "/me"): ("200", False),
    ("POST", "/me/deactivate"): ("204", True),
    ("GET", "/places"): ("200", False),
    ("POST", "/quotes"): ("201", False),
    ("POST", "/orders"): ("201", True),
    ("GET", "/orders/active"): ("200", False),
    ("GET", "/orders/{order_id}"): ("200", False),
    ("GET", "/orders"): ("200", False),
    ("POST", "/orders/{order_id}/cancel"): ("200", True),
    ("GET", "/driver/profile"): ("200", False),
    ("POST", "/driver/profile/submit"): ("200", True),
    ("GET", "/driver/vehicles"): ("200", False),
    ("POST", "/driver/vehicles"): ("201", True),
    ("POST", "/driver/vehicles/{vehicle_id}/resubmit"): ("200", True),
    ("PUT", "/driver/selected-vehicle"): ("200", True),
    ("POST", "/driver/shift/open"): ("200", True),
    ("PUT", "/driver/shift/availability"): ("200", True),
    ("POST", "/driver/shift/close"): ("200", True),
    ("PUT", "/driver/position"): ("200", False),
    ("POST", "/driver/heartbeat"): ("204", False),
    ("GET", "/driver/state"): ("200", False),
    ("POST", "/driver/offers/{offer_id}/accept"): ("200", True),
    ("POST", "/driver/offers/{offer_id}/decline"): ("200", True),
    ("POST", "/driver/assignments/{assignment_id}/arrive"): ("200", True),
    ("POST", "/driver/assignments/{assignment_id}/start"): ("200", True),
    ("POST", "/driver/assignments/{assignment_id}/complete"): ("200", True),
    ("POST", "/driver/assignments/{assignment_id}/no-show"): ("200", True),
    ("POST", "/driver/assignments/{assignment_id}/breakdown"): ("200", True),
}
PUBLIC = {"/auth/otp/request", "/auth/otp/verify", "/auth/refresh"}

DISPATCHER = {
    ("GET", "/dispatcher/login"),
    ("POST", "/dispatcher/login/request"),
    ("POST", "/dispatcher/login/verify"),
    ("POST", "/dispatcher/logout"),
    ("GET", "/dispatcher/reviews"),
    ("POST", "/dispatcher/drivers/{driver_id}/review"),
    ("POST", "/dispatcher/vehicles/{vehicle_id}/review"),
    ("POST", "/dispatcher/vehicles/{vehicle_id}/serviceability"),
    ("GET", "/dispatcher/orders"),
    ("GET", "/dispatcher/orders/{order_id}"),
    ("POST", "/dispatcher/orders/{order_id}/resolve"),
}


def test_mobile_openapi_contract():
    paths = app.openapi()["paths"]
    assert sum(map(len, paths.values())) == len(MOBILE) == 32
    assert list(paths).index("/api/v1/orders/active") < list(paths).index(
        "/api/v1/orders/{order_id}"
    )
    for (method, path), (success, requires_key) in MOBILE.items():
        op = paths[f"/api/v1{path}"][method.lower()]
        assert success in op["responses"], path
        if path in PUBLIC:
            assert not op.get("security"), path
        else:
            assert op["security"] == [{"HTTPBearer": []}]
        keys = [
            field
            for field in op.get("parameters", [])
            if field["name"] == "Idempotency-Key"
        ]
        assert bool(keys) == requires_key, path
        if keys:
            assert keys[0]["required"] and keys[0]["schema"]["format"] == "uuid"
        response = op["responses"][success]
        if success == "204":
            assert "content" not in response
        else:
            assert "$ref" in response["content"]["application/json"]["schema"]
        for code in ("401", "403", "404", "409", "422", "429", "500", "503"):
            error = op["responses"][code]["content"]["application/json"]["schema"]
            assert error["$ref"].endswith("/ErrorResponse")


def test_dispatcher_and_websocket_paths_are_mounted_outside_openapi():
    assert len(DISPATCHER) == 11
    actual = {
        (method, route.path) for route in dispatcher.routes for method in route.methods
    }
    assert actual == DISPATCHER | {("GET", "/dispatcher/style.css")}
    for route in dispatcher.routes:
        arguments = dict.fromkeys(route.param_convertors, "1")
        assert app.url_path_for(route.name, **arguments) == route.path.format(
            **arguments
        )
    (socket,) = signals.routes
    path = app.url_path_for(socket.name)
    assert path == "/api/v1/ws"
    assert path.protocol == "websocket"
    public = app.openapi()["paths"]
    assert path not in public and all(not p.startswith("/dispatcher") for p in public)
