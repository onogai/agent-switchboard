"""Trusted Manager Host JSON endpoints; approval is PIN-only and CSRF-bound."""
import asyncio
from functools import partial

from starlette.routing import Route
from httpx import HTTPError

from gateway.host_management import HostManagement
from gateway.host_backend import HostError
from gateway.registry import RegistryError
from . import auth, http


def service(request):
    return HostManagement(request.app.state.registry)


async def recipes(request):
    return http.response({"recipes": await asyncio.to_thread(service(request).list_recipes)})


async def recipe_set(request):
    body = await http.body(request)
    return http.response(await asyncio.to_thread(service(request).put_recipe,
                                                 request.path_params["recipe_id"], body,
                                                 create_only=request.query_params.get("create_only") == "1"))


async def recipe_delete(request):
    if await http.body(request) != {}:
        raise ValueError("Expected empty JSON object")
    return http.response(await asyncio.to_thread(service(request).delete_recipe,
                                                 request.path_params["recipe_id"]))


async def installed(request):
    return http.response({"installations": await asyncio.to_thread(service(request).installed)})


async def runtime_status(request):
    return http.response(await service(request).runtime_status())


async def lifecycle(request):
    body = await http.body(request)
    if set(body) - {"action", "target"} or "action" not in body:
        raise ValueError("Expected lifecycle action and optional target")
    return http.response(await asyncio.to_thread(service(request).request_lifecycle, **body), 202)


async def inspect_installation(request):
    return http.response(await asyncio.to_thread(service(request).inspect_installation,
                                                 request.path_params["target"]))


async def logs(request):
    return http.response(await service(request).logs(request.path_params["target"]))


async def operations(request):
    return http.response({"operations": await asyncio.to_thread(service(request).operations)})


async def operation(request):
    return http.response(await asyncio.to_thread(service(request).operation,
                                                 request.path_params["operation_id"]))


async def create_request(request):
    body = await http.body(request)
    if set(body) - {"action", "target", "recipe_id"} or not {"action", "target"} <= set(body):
        raise ValueError("Expected action, target and optional recipe_id")
    return http.response(await asyncio.to_thread(service(request).create_request, **body), 201)


async def decide_request(request):
    required, version = request.state.security
    if not required or request.session.get("pin_authenticated") is not True:
        return http.response({"error": "A current PIN-authenticated Manager session is required"}, 403)
    body = await http.body(request)
    if set(body) != {"digest", "approve"} or type(body["approve"]) is not bool:
        raise ValueError("Expected digest and explicit boolean approval decision")
    decision = partial(service(request).decide_human, request.path_params["operation_id"],
                       body["digest"], approve=body["approve"], actor="manager-pin")
    result = await asyncio.to_thread(auth.with_current_pin_session,
                                     request.app.state.config.admin_db_path, version, decision)
    return http.response(result)


def routes(base, protected):
    def guard(handler):
        async def wrapped(request):
            try:
                return await handler(request)
            except auth.SecurityChanged as exc:
                return http.response({"error": str(exc)}, 409)
            except (ValueError, RegistryError) as exc:
                return http.response({"error": str(exc)}, 400)
            except (FileNotFoundError, HostError, OSError, TimeoutError, HTTPError):
                return http.response({"error": "Host runtime or operation journal unavailable"}, 503)
        return protected(wrapped)
    return [
        Route(base + "/recipes", guard(recipes)),
        Route(base + "/recipes/{recipe_id}", guard(recipe_set), methods=["PUT"]),
        Route(base + "/recipes/{recipe_id}", guard(recipe_delete), methods=["DELETE"]),
        Route(base + "/installed", guard(installed)),
        Route(base + "/installed/{target}", guard(inspect_installation)),
        Route(base + "/installed/{target}/logs", guard(logs)),
        Route(base + "/runtime", guard(runtime_status)),
        Route(base + "/lifecycle", guard(lifecycle), methods=["POST"]),
        Route(base + "/operations", guard(operations)),
        Route(base + "/operations", guard(create_request), methods=["POST"]),
        Route(base + "/operations/{operation_id}", guard(operation)),
        Route(base + "/operations/{operation_id}/decision", guard(decide_request), methods=["POST"]),
    ]
