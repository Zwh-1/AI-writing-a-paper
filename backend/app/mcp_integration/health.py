"""Configuration readiness is distinct from protocol and business acceptance."""
from importlib.metadata import version, PackageNotFoundError
import sqlite3
from .. import db


def status():
    try: sdk = version('mcp')
    except PackageNotFoundError: sdk = None
    try:
        count = db.one("SELECT COUNT(*) n FROM mcp_servers WHERE state='enabled'")['n']
        catalogs = db.one('SELECT COUNT(*) n FROM mcp_catalogs WHERE complete=1')['n']
        enabled = db.one('SELECT COUNT(*) n FROM mcp_bindings WHERE enabled=1')['n']
    except sqlite3.OperationalError: count = catalogs = enabled = 0
    return {'available': bool(sdk), 'sdk_version': sdk, 'status': 'configured' if enabled and catalogs and sdk else 'needs_configuration' if sdk else 'dependency_missing',
            'registered_servers': count, 'catalogs_discovered': catalogs, 'external_tools_enabled': bool(enabled and sdk),
            'self_hosted_available': bool(sdk), 'business_acceptance': 'not_verified',
            'reason': '就绪仅表示依赖与配置存在；实际调用、业务适配和最终包须分别验收'}
