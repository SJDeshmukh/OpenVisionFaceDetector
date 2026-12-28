#!/usr/bin/env python3
"""Start the face worker on demand and stop it after a safe idle window.

The supervisor runs as the deployment user.  Its sudo policy permits only
starting and stopping ``openvision-celery.service``; the web API is never given
service-management privileges.
"""

from __future__ import annotations

import logging
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Callable, Mapping, Optional


LOGGER = logging.getLogger("face_worker_supervisor")
SERVICE = "openvision-celery.service"
SYSTEMCTL = "/usr/bin/systemctl"
SUDO = "/usr/bin/sudo"


def _bounded_int(
    environ: Mapping[str, str], key: str, default: int, minimum: int, maximum: int,
) -> int:
    raw = str(environ.get(key, default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be an integer") from exc
    if not minimum <= value <= maximum:
        raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return value


@dataclass(frozen=True)
class SupervisorConfig:
    mode: str
    idle_seconds: int
    poll_seconds: int
    minimum_uptime_seconds: int

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> "SupervisorConfig":
        mode = str(environ.get("FACE_WORKER_MODE", "always_on")).strip().lower()
        if mode not in {"always_on", "on_demand"}:
            raise ValueError("FACE_WORKER_MODE must be always_on or on_demand")
        return cls(
            mode=mode,
            idle_seconds=_bounded_int(
                environ, "FACE_WORKER_IDLE_SECONDS", 300, 30, 86400,
            ),
            poll_seconds=_bounded_int(
                environ, "FACE_WORKER_POLL_SECONDS", 2, 1, 300,
            ),
            minimum_uptime_seconds=_bounded_int(
                environ, "FACE_WORKER_MIN_UPTIME_SECONDS", 60, 0, 3600,
            ),
        )


class SystemdFaceWorker:
    """Narrow wrapper around fixed systemctl commands (no shell expansion)."""

    @staticmethod
    def is_active() -> bool:
        result = subprocess.run(
            [SYSTEMCTL, "is-active", "--quiet", SERVICE],
            check=False,
            timeout=5,
        )
        return result.returncode == 0

    @staticmethod
    def start() -> None:
        subprocess.run(
            [SUDO, "-n", SYSTEMCTL, "start", SERVICE],
            check=True,
            timeout=30,
        )

    @staticmethod
    def stop() -> None:
        # Celery receives SIGTERM and performs a warm shutdown. The unit's
        # generous stop timeout lets an in-flight image finish first.
        subprocess.run(
            [SUDO, "-n", SYSTEMCTL, "stop", SERVICE],
            check=True,
            timeout=660,
        )


class BrokerProbe:
    """Broker-neutral queue and worker activity probe."""

    def __init__(self) -> None:
        from celery_app import celery

        if celery is None:
            raise RuntimeError("Celery broker is not configured")
        self._celery = celery

    def queue_depth(self) -> int:
        from services.queue_service import queue_depths

        depths, errors = queue_depths(self._celery, ("face_priority",))
        if "face_priority" in errors or "face_priority" not in depths:
            raise RuntimeError(
                f"Unable to inspect face_priority queue: "
                f"{errors.get('face_priority', 'missing queue')}"
            )
        return int(depths["face_priority"]["messages"])

    def has_active_tasks(self) -> Optional[bool]:
        """Return None when the worker cannot be inspected safely."""
        replies = self._celery.control.inspect(timeout=1.0).active()
        if not replies:
            return None
        face_replies = [
            tasks for node, tasks in replies.items()
            if str(node).startswith("face@")
        ]
        if not face_replies:
            return None
        return any(bool(tasks) for tasks in face_replies)


class FaceWorkerSupervisor:
    def __init__(
        self,
        config: SupervisorConfig,
        worker: SystemdFaceWorker,
        queue_depth: Callable[[], int],
        has_active_tasks: Callable[[], Optional[bool]],
    ) -> None:
        self.config = config
        self.worker = worker
        self.queue_depth = queue_depth
        self.has_active_tasks = has_active_tasks
        self.idle_since: Optional[float] = None
        self.running_since: Optional[float] = None

    def tick(self, now: float) -> str:
        active = self.worker.is_active()
        if self.config.mode == "always_on":
            self.idle_since = None
            if not active:
                self.worker.start()
                self.running_since = now
                return "started"
            self.running_since = self.running_since or now
            return "running"

        depth = self.queue_depth()
        if not active:
            self.idle_since = None
            self.running_since = None
            if depth > 0:
                self.worker.start()
                self.running_since = now
                return "started"
            return "stopped"

        self.running_since = self.running_since or now
        task_state = self.has_active_tasks()
        if depth > 0 or task_state is True or task_state is None:
            self.idle_since = None
            return "busy" if depth > 0 or task_state is True else "starting"

        self.idle_since = self.idle_since or now
        idle_for = now - self.idle_since
        up_for = now - self.running_since
        if (
            idle_for >= self.config.idle_seconds
            and up_for >= self.config.minimum_uptime_seconds
        ):
            # Recheck the durable queue immediately before requesting a warm
            # stop. A task submitted after this check remains queued and wakes
            # the worker again on the next poll.
            if self.queue_depth() == 0 and self.has_active_tasks() is False:
                self.worker.stop()
                self.idle_since = None
                self.running_since = None
                return "stopped_idle"
            self.idle_since = None
            return "busy"
        return "idle"


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        config = SupervisorConfig.from_environ(os.environ)
        probe = BrokerProbe()
        supervisor = FaceWorkerSupervisor(
            config, SystemdFaceWorker(), probe.queue_depth, probe.has_active_tasks,
        )
    except Exception:
        LOGGER.exception("Face worker supervisor configuration failed")
        return 2

    LOGGER.info(
        "Supervisor ready mode=%s idle=%ss poll=%ss minimum_uptime=%ss",
        config.mode,
        config.idle_seconds,
        config.poll_seconds,
        config.minimum_uptime_seconds,
    )
    last_action = None
    while True:
        try:
            action = supervisor.tick(time.monotonic())
            if action != last_action:
                LOGGER.info("Face worker state: %s", action)
                last_action = action
        except KeyboardInterrupt:
            return 0
        except Exception:
            # Broker or systemd failures must fail closed: never stop a worker
            # when activity cannot be proven absent.
            LOGGER.exception("Supervisor poll failed; retrying without stopping worker")
            last_action = "error"
        time.sleep(config.poll_seconds)


if __name__ == "__main__":
    raise SystemExit(main())
