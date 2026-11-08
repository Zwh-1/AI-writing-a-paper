"""Explicit routing to free implementations; no arbitrary paid-provider fallback."""
def execute(pid, identity, arguments, config):
    if config.get('local_model'):
        from .free_language import execute
        return execute(pid, identity, arguments, config)
    number = int(identity[1:])
    if number <= 13 or identity in ('M41', 'M44'):
        from .free_sources import execute
    elif number <= 27:
        from .free_research import execute
    elif number <= 43 or identity == 'M53':
        from .free_compute import execute
    else:
        from .free_exchange import execute
    return execute(pid, identity, arguments, config)
