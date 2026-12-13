"""Cancellation and ownership of controller operations during a sequence run."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
from time import monotonic
from typing import Protocol
from uuid import uuid4

logger = logging.getLogger(__name__)


class RunOperation(Protocol):
    """An operation registered before the provider arms hardware."""

    def request_cancel(self) -> None:
        """Signal cancellation without waiting for hardware or the GUI."""

    def wait_terminal(self, timeout: float) -> bool:
        """Wait for completion or handover to the provider's fault recovery."""


class RunCancelled(KeyboardInterrupt):
    """The owning run was cancelled before this operation could proceed."""


class RunOperations:
    """Own a run's operations, including work started by parallel branches."""

    def __init__(self, pause_changed: Callable[[bool], None] | None = None) -> None:
        self.run_id = uuid4().hex
        self.cancelled = Event()
        self._operations: dict[int, tuple[RunOperation, bool]] = {}
        self._lock = Lock()
        self._finishing = False
        self._pause_changed = pause_changed

    def register(self, operation: RunOperation, *, pausable: bool = True) -> None:
        """Register an operation atomically with respect to Stop."""
        with self._lock:
            if self.cancelled.is_set() or self._finishing:
                raise RunCancelled("The controller operation's run is ending.")
            self._operations[id(operation)] = (operation, pausable)
        self._update_pause()

    def retire(self, operation: RunOperation) -> None:
        """Release a terminal operation from the run."""
        with self._lock:
            self._operations.pop(id(operation), None)
        self._update_pause()

    def _update_pause(self) -> None:
        if self._pause_changed is not None:
            self._pause_changed(self.can_pause)

    @property
    def can_pause(self) -> bool:
        """Return whether all current operations permit script pause."""
        with self._lock:
            return all(pausable for _, pausable in self._operations.values())

    def request_cancel(self) -> None:
        """Request cancellation from all active participants without waiting."""
        with self._lock:
            self.cancelled.set()
            operations = tuple(self._operations.values())
        for error in self._cancel(operations):
            logger.error(
                "Could not request controller cancellation for run %s: %s", self.run_id, error
            )

    @staticmethod
    def _cancel(operations: tuple[tuple[RunOperation, bool], ...]) -> list[Exception]:
        errors = []
        for operation, _ in operations:
            try:
                operation.request_cancel()
            except Exception as error:
                errors.append(error)
        return errors

    def finish(self, timeout: float = 5.0) -> None:
        """Cancel outstanding work and wait within one shared deadline."""
        with self._lock:
            if self._finishing:
                return
            self._finishing = True
            operations = tuple(self._operations.values())
        deadline = monotonic() + timeout
        errors = self._cancel(operations)
        for operation, _ in operations:
            try:
                if not operation.wait_terminal(max(0.0, deadline - monotonic())):
                    raise TimeoutError(
                        f"Controller operation {operation!r} did not stop in run {self.run_id}."
                    )
                self.retire(operation)
            except Exception as error:
                errors.append(error)
        if errors:
            raise ExceptionGroup("Controller operation cleanup failed", errors)


_current_run: ContextVar[RunOperations | None] = ContextVar("controller_run", default=None)


def current_run() -> RunOperations | None:
    """Return the run inherited by this script or parallel branch."""
    return _current_run.get()


@contextmanager
def activate_run(run: RunOperations) -> Iterator[RunOperations]:
    """Expose a run to actions, resetting the context at exit."""
    token = _current_run.set(run)
    try:
        yield run
    finally:
        _current_run.reset(token)


@contextmanager
def operation_run() -> Iterator[RunOperations]:
    """Reuse the script's run, or own a local scope for direct execution."""
    run = current_run()
    if run is not None:
        yield run
        return
    run = RunOperations()
    with activate_run(run):
        try:
            yield run
        finally:
            run.finish()


def finish_current_operations() -> None:
    """Drain forgotten operations before generated safe actions and cleanup."""
    run = current_run()
    if run is not None:
        run.finish()
