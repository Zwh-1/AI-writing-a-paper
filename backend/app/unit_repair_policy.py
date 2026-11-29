"""Server-frozen routing for new units; historical requests keep their retry path."""
VERSION = 'writing.unit.repair.v2'
FORMAT_ATTEMPTS = 2


def enabled(task):
    from .ai_runtime.policy import frozen
    return frozen(task).get('unit_repair_version') == VERSION
