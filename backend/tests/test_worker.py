import threading

from deeco.core.config import Settings
from deeco.worker import run


def test_worker_exits_cleanly_when_stopped() -> None:
    stop = threading.Event()
    stop.set()
    assert run(stop, Settings(_env_file=None)) == 0
