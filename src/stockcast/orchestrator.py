"""Run tasks in dependency order, retry what can recover, and skip what cannot run."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from graphlib import TopologicalSorter

from .client import SourceUnavailable, no_events


@dataclass(frozen=True, slots=True)
class Task:
    name: str
    run: Callable[[], dict]
    needs: tuple[str, ...] = ()
    retries: int = 0


def run_tasks(
    tasks: list[Task],
    sleep: Callable[[float], None] = time.sleep,
    notify: Callable[..., None] = no_events,
) -> list[dict]:
    """Return one log entry per task.

    Only SourceUnavailable is retried. A failed data check or a bug would fail the same
    way again, and retrying it would only hide the problem.
    """
    by_name = {task.name: task for task in tasks}  # find a task by name in one step
    unknown = {need for task in tasks for need in task.needs} - by_name.keys()
    if unknown:
        raise ValueError(f"unknown dependencies: {sorted(unknown)}")

    log: list[dict] = []
    done: set[str] = set()
    # TopologicalSorter gives a valid order and raises CycleError if tasks form a loop.
    for name in TopologicalSorter({t.name: t.needs for t in tasks}).static_order():
        task = by_name[name]
        if not done.issuperset(task.needs):
            log.append({"task": name, "status": "skipped"})
            notify("task", **log[-1])
            continue
        started, attempts = time.monotonic(), 0
        notify("task", task=name, status="started")
        while True:
            attempts += 1
            try:
                entry = {"status": "success", **task.run()}
                done.add(name)
            except SourceUnavailable as error:
                if attempts <= task.retries:
                    sleep(2.0**attempts)
                    continue
                entry = {"status": "failed", "error": str(error)}
            except Exception as error:
                entry = {"status": "failed", "error": f"{type(error).__name__}: {error}"}
            break
        seconds = round(time.monotonic() - started, 2)
        log.append({"task": name, **entry, "attempts": attempts, "seconds": seconds})
        notify("task", **log[-1])
    return log
