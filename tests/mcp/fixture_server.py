"""Synthetic protocol peer with durable side-effect counters; never production code."""
import os
import hashlib
from pathlib import Path
import runpy
import sys
ROOT = Path(__file__).resolve().parents[2]
runpy.run_path(str(ROOT / 'runner.py'), run_name='mcp_fixture_setup')
import app.mcp_integration
import anyio
from mcp.server.mcpserver import MCPServer, Context
from mcp.server.request_state import RequestStateSecurity
from mcp.types import CallToolResult, TextContent, InputRequiredResult, ElicitRequest, ElicitRequestFormParams, ToolAnnotations
from pydantic import BaseModel

counter = Path(sys.argv[1])
server = MCPServer('MCP fault fixture', log_level='CRITICAL',
    request_state_security=RequestStateSecurity(keys=[os.urandom(32) if 'ephemeral' in sys.argv else hashlib.sha256(str(counter).encode()).digest()]))


@server.tool()
async def counted(crash: bool = False, delay: int = 0) -> dict[str, object]:
    """Count exactly once, then optionally terminate before replying."""
    with counter.open('ab') as target:
        target.write(b'effect\n'); target.flush(); os.fsync(target.fileno())
    if crash: os._exit(19)
    if delay: await anyio.sleep(delay)
    return {'effects': len(counter.read_bytes().splitlines())}


@server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False))
def ask_label(ctx: Context) -> CallToolResult | InputRequiredResult:
    if not ctx.input_responses:
        return InputRequiredResult(input_requests={'label': ElicitRequest(params=ElicitRequestFormParams(
            message='请输入本次合成测试的名称', requested_schema={'type': 'object', 'properties': {'label': {'type': 'string'}}, 'required': ['label']}))}, request_state='fixture-original-state')
    assert ctx.request_state == 'fixture-original-state'
    response = ctx.input_responses['label']
    return CallToolResult(content=[TextContent(type='text', text=str(response.content))], structured_content={'action': response.action, 'content': response.content})


class Label(BaseModel):
    label: str


@server.tool()
def process_id() -> dict[str, object]:
    return {'pid': os.getpid()}


@server.tool()
async def legacy_label(ctx: Context) -> dict[str, object]:
    answer = await ctx.elicit('合成legacy名称', Label)
    return {'action': answer.action, 'label': answer.data.label if getattr(answer, 'data', None) else '', 'pid': os.getpid()}


@server.tool()
def job_start() -> dict[str, object]:
    with counter.open('ab') as target: target.write(b'start\n')
    return {'job_id': 'synthetic-stable-job', 'state': 'running'}


@server.tool()
def job_status(job_id: str) -> dict[str, object]:
    return {'job_id': job_id, 'state': 'completed', 'result': {'answer': 42}}


@server.tool()
def job_cancel(job_id: str) -> dict[str, object]:
    return {'job_id': job_id, 'state': 'cancelled'}


server.run('stdio')
