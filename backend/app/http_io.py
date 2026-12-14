"""Bound synchronous HTTP work without starving task controls and progress."""
import functools
import inspect

import anyio
from anyio.lowlevel import RunVar
from fastapi.routing import APIRoute, request_response
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from fastapi.utils import is_body_allowed_for_status_code


CAPACITIES = {'business': 16, 'status': 8, 'control': 4, 'health': 2, 'serialization': 4, 'recovery': 2}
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


def routes(app):
    """Visit effective included routes as well as directly registered endpoints."""
    for route in app.routes:
        if isinstance(route,APIRoute):yield route
        elif hasattr(route,'effective_route_contexts'):
            for context in route.effective_route_contexts():
                if isinstance(context.original_route,APIRoute):yield context


def _handler(route):
    if isinstance(route,APIRoute):return route.get_route_handler()
    # Installed FastAPI stores included routes in per-inclusion contexts. Build
    # against that context, preserving prefixes and overrides for each app.
    from fastapi.routing import _effective_route_context_var
    token=_effective_route_context_var.set(route)
    try:return route.original_route.get_route_handler()
    finally:_effective_route_context_var.reset(token)


def _execute(function,route,values):
    result=function(**values)
    response_class=getattr(route.response_class,'value',route.response_class)
    if isinstance(result,Response) or route.response_field is not None or response_class is not JSONResponse:
        return result
    # Encoding belongs to the same bounded worker as the synchronous endpoint.
    # Returning a Response prevents FastAPI from encoding the large result again
    # on its event loop. Keep injected status, repeated headers and backgrounds.
    injected=values.get(route.dependant.response_param_name)
    status=(injected.status_code if injected is not None and injected.status_code else route.status_code) or 200
    response=None
    if (route.response_model_include is None and route.response_model_exclude is None
            and not route.response_model_exclude_unset and not route.response_model_exclude_defaults
            and not route.response_model_exclude_none):
        try:
            # Already-JSON values need no recursive Python object conversion.
            # Retain FastAPI's SQLAlchemy-key filtering: any possible _sa key
            # takes the exact original encoder path (false positives are safe).
            direct=JSONResponse(result,status_code=status)
            if b'"_sa' not in direct.body:response=direct
        except (TypeError,ValueError,OverflowError):pass
    if response is None:
        content=jsonable_encoder(result,include=route.response_model_include,
            exclude=route.response_model_exclude,by_alias=route.response_model_by_alias,
            exclude_unset=route.response_model_exclude_unset,
            exclude_defaults=route.response_model_exclude_defaults,
            exclude_none=route.response_model_exclude_none)
        response=JSONResponse(content,status_code=status)
    if not is_body_allowed_for_status_code(status):response.body=b''
    if injected is not None:response.raw_headers.extend(injected.headers.raw)
    return response


def install(app):
    coverage={'sync_routes':0,'protected_routes':0,'async_routes':0}
    for route in routes(app):
        if not route.path.startswith('/api/'):continue
        original=route.dependant.call
        if getattr(original,'_paper_http_io',False):
            coverage['sync_routes']+=1;coverage['protected_routes']+=1;continue
        if inspect.iscoroutinefunction(original):coverage['async_routes']+=1;continue
        coverage['sync_routes']+=1
        path=route.path;lane='business'
        if path.endswith('/resume-preflight') and route.methods<={'GET','HEAD'}:lane='recovery'
        elif path.endswith(('/health','/session')):lane='health'
        elif path.endswith(('/cancel','/stop','/oauth/callback')) or path=='/api/v1/runtime/drain':lane='control'
        elif route.methods<={'GET','HEAD'} and (path=='/api/v1/tasks' or path.startswith('/api/v1/tasks/') or path.startswith('/api/v1/runtime/')):lane='status'

        def wrap(function,selected,read_only,endpoint):
            @functools.wraps(function)
            async def dispatch(**values):
                execute=functools.partial(_execute,function,endpoint,values)
                if read_only:
                    from .read_cache import cache
                    loader=functools.partial(read_request,execute)
                    execute=functools.partial(cache.response,endpoint.path,values,loader)
                response=await run(execute,lane=selected)
                return response
            dispatch._paper_http_io=True
            dispatch._paper_http_lane=selected
            return dispatch
        route.dependant.call=wrap(original,lane,route.methods<={'GET','HEAD'},route)
        route.app=request_response(_handler(route))
        coverage['protected_routes']+=1
    app.state.http_io_coverage=coverage
    return coverage
