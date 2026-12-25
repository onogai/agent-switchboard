"""One private Admin origin, session, and optional module catalog."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe

from starlette.applications import Starlette
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from gateway import admin as gateway_admin, activity_admin
from gateway.registry import Registry, RegistryError

from . import auth, http as admin_http, host_api


BASE = "/admin"


@dataclass(frozen=True)
class AdminConfig:
    gateway_db_path: Path | None = None
    admin_db_path: Path | None = None
    session_secret: str | None = None
    pin_pepper: str | None = None
    static_dir: Path = Path(__file__).parent.parent / "admin_ui" / "dist"
    secure_cookie: bool = True

    @classmethod
    def from_env(cls):
        def path(name):
            value = os.environ.get(name)
            return Path(value) if value else None
        return cls(
            gateway_db_path=path("GATEWAY_DB_PATH"),
            admin_db_path=path("ADMIN_DB_PATH"),
            session_secret=os.environ.get("ADMIN_SESSION_SECRET"),
            pin_pepper=os.environ.get("ADMIN_PIN_PEPPER"),
            secure_cookie=os.environ.get("ADMIN_SECURE_COOKIE", "1") == "1",
        )


async def security_context(request):
    required, version = await asyncio.to_thread(auth.security_state,
                                                request.app.state.config.admin_db_path)
    session = request.session
    # A browser context exists independently of successful PIN verification.
    # A stale no-PIN context cannot be promoted into an authenticated session.
    valid = (bool(session.get("session_id")) and session.get("pin_version") == version
             and session.get("pin_authenticated") is required)
    if not valid and (not required or session.get("session_id") is not None):
        session.clear()
        if not required:
            session.update(session_id=token_urlsafe(24), pin_version=version, pin_authenticated=False)
            admin_http.csrf(request)
    authenticated = required and valid
    return required, version, authenticated


def protected(handler):
    async def wrapped(request):
        required, version, authenticated = await security_context(request)
        if required and not authenticated:
            return admin_http.response({"error": "Admin login required"}, 401)
        request.state.security = (required, version)
        return await handler(request)
    return wrapped


async def session(request):
    required, _, authenticated = await security_context(request)
    return admin_http.response({
        "pin_required": required, "authenticated": authenticated,
        "csrf_token": admin_http.csrf(request),
    })


async def login(request):
    try:
        # Keep the pre-login CSRF cookie valid while PIN is required.
        body = await admin_http.body(request)
        config = request.app.state.config
        version = await asyncio.to_thread(auth.verify_pin, body.get("pin", ""),
                                          config.pin_pepper, config.admin_db_path)
        if version is None:
            return admin_http.response({"error": "Invalid PIN or temporarily locked"}, 401)
        request.session.clear()
        request.session.update(pin_version=version, session_id=token_urlsafe(24),
                               pin_authenticated=True)
        return admin_http.response({"pin_required": True, "authenticated": True,
                                    "csrf_token": admin_http.csrf(request)})
    except (RegistryError, ValueError) as exc:
        return admin_http.response({"error": str(exc)}, 400)


async def logout(request):
    try:
        await admin_http.body(request)
        request.session.clear()
        return admin_http.response({"authenticated": False})
    except (RegistryError, ValueError) as exc:
        return admin_http.response({"error": str(exc)}, 400)


async def ingress_policy(request):
    return admin_http.response(await asyncio.to_thread(request.app.state.registry.ingress_policy))


async def set_ingress_policy(request):
    try:
        value = await admin_http.body(request)
        result = await asyncio.to_thread(request.app.state.registry.set_ingress_policy, value)
        return admin_http.response(result)
    except (RegistryError, ValueError) as exc:
        return admin_http.response({"error": str(exc)}, 400)


async def change_pin(request):
    try:
        body = await admin_http.body(request)
        required, version = request.state.security
        config = request.app.state.config
        removing = body.get("new_pin") is None
        if required:
            fields = {"current_pin", "new_pin"} | ({"confirm"} if removing else set())
            if set(body) != fields or (removing and body.get("confirm") is not True):
                raise RegistryError("Current PIN and explicit confirmation are required for removal")
            verified = await asyncio.to_thread(auth.verify_pin, body["current_pin"],
                                               config.pin_pepper, config.admin_db_path)
            if verified is None:
                return admin_http.response({"error": "Current PIN is incorrect or temporarily locked"}, 401)
            if verified != version:
                raise auth.SecurityChanged("Manager security state changed; sign in or reload")
        elif set(body) != {"new_pin"} or removing:
            raise RegistryError("New PIN is required")
        await asyncio.to_thread(auth.set_pin, body["new_pin"], config.pin_pepper,
                                config.admin_db_path, expected=(required, version))
        request.session.clear()
        return admin_http.response({"pin_required": not removing, "authenticated": False})
    except auth.SecurityChanged as exc:
        return admin_http.response({"error": str(exc)}, 409)
    except (RegistryError, ValueError) as exc:
        return admin_http.response({"error": str(exc)}, 400)


async def index(request):
    static_dir = request.app.state.config.static_dir
    index_path = static_dir / "index.html"
    if not index_path.is_file():
        return Response("Infrastructure Admin build is missing", status_code=503)
    return FileResponse(index_path, media_type="text/html",
                        headers={"Cache-Control": "no-store"})


async def addon_panels(request):
    return admin_http.response({
        "panels": await asyncio.to_thread(request.app.state.registry.ui_panels)
    })


async def missing_api(request):
    return admin_http.response({"error": "Admin module or API route is unavailable"}, 404)


def _gateway_routes():
    base = BASE + "/api/gateway"
    guard = protected
    return [
        Route(base + "/settings", guard(gateway_admin.gateway_settings)),
        Route(base + "/settings", guard(gateway_admin.set_gateway_settings), methods=["PUT"]),
        Route(base + "/oauth", guard(gateway_admin.oauth_settings)),
        Route(base + "/oauth", guard(gateway_admin.set_oauth), methods=["PUT"]),
        Route(base + "/profiles", guard(gateway_admin.profiles)),
        Route(base + "/profiles", guard(gateway_admin.profile_create), methods=["POST"]),
        Route(base + "/profiles/{profile_id}", guard(gateway_admin.profile_set), methods=["PUT"]),
        Route(base + "/profiles/{profile_id}/delete", guard(gateway_admin.profile_delete), methods=["POST"]),
        Route(base + "/sources", guard(gateway_admin.sources)),
        Route(base + "/sources/{source_id}", guard(gateway_admin.source_set), methods=["PUT"]),
        Route(base + "/sources/{source_id}/delete", guard(gateway_admin.source_delete), methods=["POST"]),
        Route(base + "/sources/{source_id}/test", guard(gateway_admin.source_test), methods=["POST"]),
        Route(base + "/sources/{source_id}/refresh", guard(gateway_admin.source_refresh), methods=["POST"]),
        Route(base + "/tools", guard(gateway_admin.tools)),
        Route(base + "/tools/grant", guard(gateway_admin.tool_grant), methods=["POST"]),
        Route(base + "/tools/bulk/preview", guard(gateway_admin.tools_bulk_preview), methods=["POST"]),
        Route(base + "/tools/bulk/apply", guard(gateway_admin.tools_bulk_apply), methods=["POST"]),
        Route(base + "/tools/{tool_id:path}/variants", guard(gateway_admin.variant_create), methods=["POST"]),
        Route(base + "/tools/{tool_id:path}", guard(gateway_admin.tool_set), methods=["PUT"]),
        Route(base + "/activity", guard(gateway_admin.activity)),
        Route(base + "/activity/sources", guard(gateway_admin.source_activity)),
        Route(base + "/activity/analytics", guard(activity_admin.analytics)),
        Route(base + "/activity/executions", guard(activity_admin.executions)),
        Route(base + "/activity/calls", guard(activity_admin.calls)),
        Route(base + "/audit", guard(gateway_admin.audit)),
        Route(base + "/refresh", guard(gateway_admin.refresh), methods=["POST"]),
    ]


def create_app(config: AdminConfig | None = None) -> Starlette:
    config = config or AdminConfig.from_env()
    if (not config.session_secret or len(config.session_secret) < 32 or
            config.session_secret.startswith("CHANGE_ME") or
            not config.pin_pepper or len(config.pin_pepper) < 32 or
            config.pin_pepper.startswith("CHANGE_ME")):
        raise RuntimeError("Manager session secret and PIN pepper are required")
    auth.validate(config.admin_db_path)
    registry = Registry(config.gateway_db_path)
    registry.validate()
    routes = [
        Route(BASE, lambda _: RedirectResponse(BASE + "/", status_code=307)),
        Route(BASE + "/api/session", session),
        Route(BASE + "/api/login", login, methods=["POST"]),
        Route(BASE + "/api/logout", protected(logout), methods=["POST"]),
        Route(BASE + "/api/security/pin", protected(change_pin), methods=["POST"]),
        Route(BASE + "/api/security/ingress", protected(ingress_policy)),
        Route(BASE + "/api/security/ingress", protected(set_ingress_policy), methods=["PUT"]),
        *_gateway_routes(),
        *host_api.routes(BASE + "/api/host", protected),
        Route(BASE + "/api/addon-ui", protected(addon_panels)),
    ]
    # Generic managed add-on UI; the only trusted routes are host-registered.
    from . import addon_ui_adapter
    routes.append(Route(BASE + "/addon-ui/{instance}", protected(addon_ui_adapter.proxy),
                        methods=["GET", "POST", "PUT", "DELETE"]))
    routes.append(Route(BASE + "/addon-ui/{instance}/{tail:path}",
                        protected(addon_ui_adapter.proxy),
                        methods=["GET", "POST", "PUT", "DELETE"]))
    routes.append(Route(BASE + "/api/{path:path}", missing_api,
                        methods=["GET", "POST", "PUT", "DELETE", "PATCH"]))
    assets = config.static_dir / "assets"
    if assets.is_dir():
        routes.append(Mount(BASE + "/assets", app=StaticFiles(directory=assets), name="assets"))
    routes.append(Route(BASE + "/{path:path}", index))
    app = Starlette(routes=routes)
    app.state.config = config
    app.state.registry = registry
    app.add_middleware(SessionMiddleware, secret_key=config.session_secret,
                       session_cookie="infrastructure_admin_session", same_site="lax",
                       https_only=config.secure_cookie, max_age=43200, path=BASE)
    return app
