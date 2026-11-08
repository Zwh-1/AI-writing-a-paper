"""Bound bytes before SDK JSON parsing; use SDK 2.3 process-tree lifecycle."""
from contextlib import asynccontextmanager, suppress
import anyio
from mcp import types
from mcp.client import stdio as sdk
from mcp.shared.message import SessionMessage

MAX_FRAME_BYTES = 8 * 1024 * 1024


class FrameTooLarge(ValueError):
    pass


class Frames:
    def __init__(self, maximum=MAX_FRAME_BYTES):
        self.maximum = maximum
        self.buffer = bytearray()

    def feed(self, chunk):
        start = 0
        while start < len(chunk):
            end = chunk.find(b'\n', start)
            part = chunk[start:end if end >= 0 else len(chunk)]
            if len(self.buffer) + len(part) > self.maximum:
                raise FrameTooLarge('MCP stdio frame exceeds the configured byte limit')
            self.buffer.extend(part)
            if end < 0: return
            line = bytes(self.buffer); self.buffer.clear(); start = end + 1
            if line.strip(): yield line


@asynccontextmanager
async def bounded_stdio_client(spec, errlog):
    command = await sdk._get_executable_command(spec.command)
    process = await sdk._create_platform_compatible_process(command, spec.args, sdk.get_default_environment() | (spec.env or {}), errlog, spec.cwd)
    output, incoming = anyio.create_memory_object_stream(0)
    outgoing, input_stream = anyio.create_memory_object_stream(0)
    done = anyio.Event()

    async def reader():
        frames = Frames()
        async with output:
            try:
                while True:
                    chunk = await process.stdout.receive(65536)
                    for line in frames.feed(chunk):
                        try: message = SessionMessage(types.jsonrpc_message_adapter.validate_json(line, by_name=False))
                        except ValueError: message = ValueError('Invalid MCP JSON-RPC frame')
                        await output.send(message)
            except FrameTooLarge as error:
                await output.send(error)
            except (anyio.EndOfStream, anyio.ClosedResourceError, anyio.BrokenResourceError, OSError):
                pass

    async def writer():
        try:
            async with input_stream:
                async for message in input_stream:
                    data = message.message.model_dump_json(by_alias=True, exclude_unset=True).encode('utf-8')
                    if len(data) > MAX_FRAME_BYTES: raise FrameTooLarge('Outgoing MCP frame exceeds byte limit')
                    await process.stdin.send(data + b'\n')
        except (anyio.ClosedResourceError, anyio.BrokenResourceError, OSError):
            await output.aclose()
        finally: done.set()

    async with anyio.create_task_group() as group:
        group.start_soon(reader); group.start_soon(writer)
        try: yield incoming, outgoing
        finally:
            with anyio.CancelScope(shield=True):
                incoming.close(); outgoing.close()
                with anyio.move_on_after(.5): await done.wait()
                await sdk._stop_server_process(process)
                for stream in (incoming, outgoing, output, input_stream):
                    with suppress(anyio.ClosedResourceError, anyio.BrokenResourceError): await stream.aclose()
            group.cancel_scope.cancel()
