"""All tests share the same fresh queue-stop state, never a preceding failure."""
import pytest
from app import tasks


@pytest.fixture(autouse=True)
def reset_worker_stop_state():
    tasks.STOP.clear()
    yield
    tasks.STOP.clear()
