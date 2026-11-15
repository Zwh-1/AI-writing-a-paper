"""Bound vault, file and SQLite operations away from the shared MCP loop."""
import functools

import anyio
from anyio.lowlevel import RunVar

_limiters = RunVar('mcp_io_limiters')


async def run(function, *args, lane='storage', **kwargs):
    try:
        limiters = _limiters.get()
    except LookupError:
        limiters = {'storage': anyio.CapacityLimiter(8), 'monitor': anyio.CapacityLimiter(4)}
        _limiters.set(limiters)
    # Do not abandon ledger or credential mutations on cancellation.
    return await anyio.to_thread.run_sync(functools.partial(function, *args, **kwargs), limiter=limiters[lane])
