"""LangSmith tracing is requested by default and requires an API key to run."""
import os


def enabled():
    tracing = os.environ.get('LANGSMITH_TRACING', 'true').strip().lower()
    return tracing in {'1', 'true', 'yes', 'on'} and bool(os.environ.get('LANGSMITH_API_KEY', '').strip())


def status():
    requested = os.environ.get('LANGSMITH_TRACING', 'true').strip().lower() in {'1', 'true', 'yes', 'on'}
    has_key = bool(os.environ.get('LANGSMITH_API_KEY', '').strip())
    return {'enabled': requested and has_key, 'requested': requested, 'api_key_configured': has_key,
            'project_configured': bool(os.environ.get('LANGSMITH_PROJECT', '').strip())}


def trace_context():
    from langsmith import tracing_context
    return tracing_context(enabled=enabled())
