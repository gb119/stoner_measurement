"""Process-local leases for physical NI-DAQmx resources."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from threading import Lock


class DaqResourceBusy(RuntimeError):
    """One or more DAQ resources already belong to another operation."""


@dataclass(frozen=True)
class DaqResource:
    """A physical channel, timing engine, terminal, or conservative device claim."""

    device: str
    kind: str
    name: str = ""

    def overlaps(self, other: DaqResource) -> bool:
        if self.device != other.device and "*" not in (self.device, other.device):
            return False
        if "*" in (self.kind, other.kind):
            return True
        if self.kind != other.kind:
            return False
        if self.kind == "digital":
            return (
                self.name == other.name
                or self.name.startswith(other.name + "/")
                or other.name.startswith(self.name + "/")
            )
        return self.name == other.name

    @classmethod
    def physical(cls, value: str) -> DaqResource:
        """Canonicalise a physical channel or line, independent of its task alias."""
        device, channel = value.strip().strip("/").casefold().split("/", 1)
        kind = "digital" if channel.startswith("port") else "channel"
        return cls(device, kind, channel)

    @classmethod
    def route(cls, value: str) -> DaqResource:
        """Canonicalise a terminal name used as part of a timing plan."""
        device, terminal = value.strip().strip("/").casefold().split("/", 1)
        return cls(device, "route", terminal)


class DaqLease:
    """Own an atomic group of reservations until its task owner releases it."""

    def __init__(self, broker: DaqReservations, owner: str, resources: frozenset[DaqResource]):
        self._broker = broker
        self.owner = owner
        self.resources = resources

    def release(self) -> None:
        """Release this lease without affecting another task owner."""
        self._broker.release(self)


class DaqReservations:
    """Prevent conflicting in-process task plans from arming concurrently."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._leases: set[DaqLease] = set()

    def acquire(self, owner: str, resources: Iterable[DaqResource]) -> DaqLease:
        """Claim the entire plan atomically, or report its first conflict."""
        required = frozenset(resources)
        with self._lock:
            for lease in self._leases:
                for resource in required:
                    if any(resource.overlaps(existing) for existing in lease.resources):
                        raise DaqResourceBusy(
                            f"{owner} cannot reserve {resource.device}/{resource.name or resource.kind}; "
                            f"it is reserved by {lease.owner}."
                        )
            lease = DaqLease(self, owner, required)
            self._leases.add(lease)
        return lease

    def release(self, lease: DaqLease) -> None:
        """Retire a lease idempotently."""
        with self._lock:
            self._leases.discard(lease)


DAQ_RESERVATIONS = DaqReservations()
