"""Exclude known generated directories without hiding business source names."""
from pathlib import PurePosixPath

GENERATED_DIRECTORIES = frozenset({
    'playwright-report', 'blob-report', 'test-results', 'htmlcov',
    '.next', '.nuxt', '.output', '.turbo', '.vite', '.nyc_output',
})


def generated_path(path):
    parts = PurePosixPath(str(path).replace('\\', '/')).parts
    return any(part.casefold() in GENERATED_DIRECTORIES or
               part.casefold().startswith('.next-') for part in parts)
