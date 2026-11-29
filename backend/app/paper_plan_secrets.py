"""Configured credentials are never prompt data, including derived plan text."""
from . import security,provider
from .writing_agent.common import fail

def guard(text):
    keys=[security.get_key(profile) for profile in ('','gpt-fallback','material-summary')]
    snapshot=provider._REQUEST.get()
    if snapshot:keys.append(snapshot.get('key'))
    if any(key and len(key)>12 and key in text for key in keys):
        fail('SECRET_IN_CONTEXT','输入包含已配置凭据，已阻止外发；请移除凭据后再处理',403)
