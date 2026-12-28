import importlib.util
from pathlib import Path
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "face_worker_supervisor.py"
SPEC = importlib.util.spec_from_file_location("face_worker_supervisor", SCRIPT)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class FakeWorker:
    def __init__(self, active=False):
        self.active = active
        self.starts = 0
        self.stops = 0

    def is_active(self):
        return self.active

    def start(self):
        self.active = True
        self.starts += 1

    def stop(self):
        self.active = False
        self.stops += 1


def config(mode="on_demand", idle=300, poll=2, minimum=60):
    return MODULE.SupervisorConfig(mode, idle, poll, minimum)


def test_configuration_is_validated_and_bounded():
    parsed = MODULE.SupervisorConfig.from_environ({
        "FACE_WORKER_MODE": "on_demand",
        "FACE_WORKER_IDLE_SECONDS": "300",
        "FACE_WORKER_POLL_SECONDS": "2",
        "FACE_WORKER_MIN_UPTIME_SECONDS": "60",
    })
    assert parsed == config()

    with pytest.raises(ValueError):
        MODULE.SupervisorConfig.from_environ({"FACE_WORKER_MODE": "invalid"})
    with pytest.raises(ValueError):
        MODULE.SupervisorConfig.from_environ({"FACE_WORKER_POLL_SECONDS": "0"})


def test_on_demand_worker_starts_when_a_job_is_queued():
    worker = FakeWorker(active=False)
    supervisor = MODULE.FaceWorkerSupervisor(
        config(), worker, lambda: 1, lambda: None,
    )

    assert supervisor.tick(100.0) == "started"
    assert worker.starts == 1
    assert worker.active is True


def test_worker_does_not_stop_while_busy_or_uninspectable():
    worker = FakeWorker(active=True)
    task_state = {"value": True}
    supervisor = MODULE.FaceWorkerSupervisor(
        config(idle=30, minimum=0), worker, lambda: 0,
        lambda: task_state["value"],
    )

    assert supervisor.tick(100.0) == "busy"
    task_state["value"] = None
    assert supervisor.tick(200.0) == "starting"
    assert worker.stops == 0


def test_worker_stops_only_after_continuous_idle_window():
    worker = FakeWorker(active=True)
    supervisor = MODULE.FaceWorkerSupervisor(
        config(idle=30, minimum=10), worker, lambda: 0, lambda: False,
    )

    assert supervisor.tick(100.0) == "idle"
    assert supervisor.tick(129.0) == "idle"
    assert supervisor.tick(130.0) == "stopped_idle"
    assert worker.stops == 1


def test_new_queue_activity_cancels_idle_shutdown():
    worker = FakeWorker(active=True)
    queue = {"depth": 0}
    supervisor = MODULE.FaceWorkerSupervisor(
        config(idle=30, minimum=0), worker,
        lambda: queue["depth"], lambda: False,
    )

    assert supervisor.tick(100.0) == "idle"
    queue["depth"] = 1
    assert supervisor.tick(125.0) == "busy"
    queue["depth"] = 0
    assert supervisor.tick(131.0) == "idle"
    assert worker.stops == 0


def test_always_on_mode_recovers_a_stopped_worker():
    worker = FakeWorker(active=False)
    supervisor = MODULE.FaceWorkerSupervisor(
        config(mode="always_on"), worker, lambda: 0, lambda: False,
    )

    assert supervisor.tick(100.0) == "started"
    assert worker.starts == 1
