"""Bound synchronous HTTP work without starving task controls and progress."""
import functools
import inspect

import anyio
from anyio.lowlevel import RunVar
from fastapi.routing import APIRoute, request_response


CAPACITIES = {'business': 16, 'status': 8, 'control': 4, 'health': 2}
_limiters = RunVar('paper_http_io_limiters')


def read_request(function, **values):
    from . import db, security
    with db.read_session(), security.redaction_session():
        return function(**values)


async def run(function, *args, lane='business', **kwargs):
    try:
        limiters = _limiters.get()
    except LookupError:
        limiters = {key: anyio.CapacityLimiter(value) for key, value in CAPACITIES.items()}
        _limiters.set(limiters)
    # Keep writes attached until completion, even when the caller disconnects.
    return await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs), limiter=limiters[lane])


def install(app):
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith('/api/'):
            continue
        original = route.dependant.call
        if inspect.iscoroutinefunction(original) or getattr(original, '_paper_http_io', False):
            continue
        path = route.path
        lane = 'business'
        if path.endswith(('/health', '/session')):
            lane = 'health'
        elif path.endswith(('/cancel', '/stop', '/oauth/callback')):
            lane = 'control'
        elif path == '/api/v1/tasks' or path.startswith('/api/v1/tasks/') and route.methods <= {'GET', 'HEAD'}:
            lane = 'status'

        def wrap(function, selected, read_only):
            @functools.wraps(function)
            async def dispatch(**values):
                if read_only:
                    return await run(read_request, function, lane=selected, **values)
                return await run(function, lane=selected, **values)
            dispatch._paper_http_io = True
            return dispatch
        # Preserve module functions for internal synchronous calls and contracts.
        route.dependant.call = wrap(original, lane, route.methods <= {'GET', 'HEAD'})
        route.app = request_response(route.get_route_handler())
