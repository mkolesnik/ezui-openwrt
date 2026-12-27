"""Route-level regression guard for intentional public vs authenticated surfaces."""

from __future__ import annotations

import pytest
from ezui.main import create_app
from ezui.web.common import require_admin
from ezui.web.dashboard import _update_status_auth
from ezui.web.settings import _require_service_status
from fastapi.routing import APIRoute

PUBLIC_ROUTES = {
    ("GET", "/healthz"),
    ("GET", "/login"),
    ("POST", "/login"),
    ("GET", "/setup"),
    ("POST", "/setup"),
    ("POST", "/logout"),
    ("GET", "/quick-toggle"),
    ("POST", "/quick-toggle/mode"),
    ("GET", "/api/parental/status"),
    ("POST", "/api/parental/global/toggle"),
    ("POST", "/api/parental/{child_id}/toggle"),
    ("POST", "/network/reconnect/probe"),
    ("POST", "/network/reconnect/confirm"),
    ("POST", "/network/reconnect/status"),
}


def _call_names(dependant) -> set[object]:
    names = {dependant.call}
    for child in dependant.dependencies:
        names |= _call_names(child)
    return names


def _route_methods(methods) -> set[str]:
    return {method for method in methods if method != "HEAD"}


def _effective_routes(routes):
    """Yield (path, methods, dependant) through FastAPI included-router layers."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route.path, route.methods, route.dependant
            continue
        effective = getattr(route, "effective_candidates", None)
        if effective is None:
            continue
        for candidate in effective():
            dependant = getattr(candidate, "dependant", None)
            if dependant is not None:
                yield candidate.path, candidate.methods, dependant
            elif hasattr(candidate, "effective_candidates"):
                yield from _effective_routes([candidate])


def test_only_explicit_public_routes_skip_admin_auth():
    app = create_app()
    public = set()
    missing = []
    for path, methods, dependant in _effective_routes(app.routes):
        calls = _call_names(dependant)
        for method in _route_methods(methods):
            key = (method, path)
            if calls & {require_admin, _require_service_status, _update_status_auth}:
                continue
            public.add(key)
            missing.append(key)
    assert public == PUBLIC_ROUTES, missing
    assert not [key for key in missing if key not in PUBLIC_ROUTES]


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/"),
        ("GET", "/network"),
        ("GET", "/firewall"),
        ("GET", "/adblock"),
        ("GET", "/parental"),
        ("GET", "/settings"),
        ("GET", "/dashboard.json"),
        ("GET", "/dashboard/update.json"),
        ("GET", "/settings/services/status.json"),
        ("POST", "/network/lan/action"),
        ("POST", "/settings/password"),
        ("POST", "/firewall/rules/action"),
    ],
)
def test_protected_routes_keep_admin_dependency(method: str, path: str):
    app = create_app()
    dependant = next(
        dependant
        for route_path, methods, dependant in _effective_routes(app.routes)
        if route_path == path and method in methods
    )
    assert _call_names(dependant) & {
        require_admin,
        _require_service_status,
        _update_status_auth,
    }
