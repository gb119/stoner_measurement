"""Abstract base class for instrument transport layers.

All transport implementations must inherit from :class:`BaseTransport` and
implement the abstract methods to provide a uniform communication interface
regardless of the underlying physical connection.
"""

from __future__ import annotations

import logging
import re
import urllib.parse
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum

from stoner_measurement.instruments.lock_registry import canonical_resource_key
from stoner_measurement.instruments.protocol.base import DEFAULT_MAX_FRAME_SIZE

# Matches the start of a VISA resource string and captures the prefix for
# later classification.  ASRL resources may have a non-numeric path component
# (e.g. "ASRL/dev/ttyUSB0::INSTR"), so any non-colon characters are allowed
# after the prefix rather than digits only.
_VISA_RE = re.compile(r"^(GPIB|TCPIP|ASRL)[^:]*::", re.IGNORECASE)
_COMMS_LOGGER_NAMESPACE = "stoner_measurement.sequence.comms"


class CommsMode(StrEnum):
    """Enum class representing possible transport comms logging modes."""

    RX = "RX"
    TX = "TX"
    IEEE = "IEEE"

    @classmethod
    def valid(cls, value):
        """Check if a string is a valid mode."""
        return value in {m.value for m in cls}

    @classmethod
    def invalid(cls, value):
        """Inverse of CommsMode.valid()."""
        return not cls.valid(value)


class BaseTransport(ABC):
    """Abstract base for all instrument transport layers.

    A transport is responsible for the physical transmission and reception
    of raw bytes over a specific interface (serial port, Ethernet socket,
    GPIB bus, etc.).  Higher-level protocol formatting is handled separately
    by :class:`~stoner_measurement.instruments.protocol.base.BaseProtocol`.

    Attributes:
        timeout (float):
            Read timeout in seconds.  A value of ``0`` means non-blocking and
            ``None`` means block indefinitely.

    Examples:
        >>> from stoner_measurement.instruments.transport import NullTransport
        >>> t = NullTransport()
        >>> t.is_open
        False
        >>> t.open()
        >>> t.is_open
        True
        >>> t.close()
        >>> t.is_open
        False
    """

    def __init__(self, timeout: float = 2.0) -> None:
        """Initialise the transport with a default timeout.

        Args:
            timeout (float):
                Read timeout in seconds.  Defaults to ``2.0``.
        """
        self._timeout: float = timeout
        self._is_open: bool = False
        self._protocol: object | None = None
        self._max_frame_size: int = DEFAULT_MAX_FRAME_SIZE
        self._read_terminator: bytes | None = None
        self._comms_logger = logging.getLogger(
            f"{_COMMS_LOGGER_NAMESPACE}.{self.__class__.__name__}"
        )

    @property
    def timeout(self) -> float:
        """Read timeout in seconds."""
        return self._timeout

    @timeout.setter
    def timeout(self, value: float) -> None:
        self._timeout = value
        self._apply_timeout(value)

    def _apply_timeout(self, value: float) -> None:
        """Apply a new timeout to the underlying connection.

        Called automatically when :attr:`timeout` is set after the transport
        has been opened.  The default implementation is a no-op; override in
        subclasses that support live timeout updates.
        """

    @property
    def is_open(self) -> bool:
        """``True`` if the transport connection is currently open."""
        return self._is_open

    @property
    def transport_address(self) -> str:
        """Human-readable address string identifying the remote endpoint.

        Subclasses override this to expose the connection address in a format
        appropriate to the transport type (e.g. ``"192.168.1.100:5025"`` for
        TCP, ``"GPIB0::22::INSTR"`` for GPIB, ``"/dev/ttyUSB0"`` for serial).

        The default implementation returns an empty string, which is used by
        :class:`~stoner_measurement.instruments.transport.null_transport.NullTransport`
        and any transport that does not carry an addressable endpoint.

        Returns:
            (str):
                Address string, or ``""`` if not applicable.

        Examples:
            >>> from stoner_measurement.instruments.transport import NullTransport
            >>> NullTransport().transport_address
            ''
        """
        return ""

    @property
    def lock_key(self) -> str | None:
        """Canonical key used to coordinate transport-level access locks.

        Returns:
            (str | None):
                Canonicalised key derived from :attr:`transport_address`, or
                ``None`` when no stable resource identity is available.
        """
        return canonical_resource_key(self.transport_address)

    @abstractmethod
    def open(self) -> None:
        """Open the physical connection to the instrument.

        Raises:
            ConnectionError:
                If the connection cannot be established.
        """

    @abstractmethod
    def close(self) -> None:
        """Close the physical connection to the instrument."""

    @abstractmethod
    def write(self, data: bytes, slow:int|None = None) -> int:
        """Send *data* to the instrument.

        Args:
            data (bytes):
                Raw bytes to transmit.

        Keyword Arguments:
            slow (int|none, None):
                Whether to except the response to be slow and thus to pause for
                *slow* milliseconds.

        Returns:
            A status byte where available

        Raises:
            ConnectionError:
                If the transport is not open.
            OSError:
                If a low-level I/O error occurs.
            InstrumentError:
                If the write method can detect an error immeditately
        """

    @abstractmethod
    def read(self, num_bytes: int | None = None) -> bytes:
        """Read one response frame from the instrument.

        Args:
            num_bytes (int | None):
                Optional maximum frame size for this call.  When ``None``,
                the transport uses the protocol-defined frame-size limit.

        Returns:
            (bytes):
                The bytes received from the instrument.

        Raises:
            ConnectionError:
                If the transport is not open.
            TimeoutError:
                If no data is received within :attr:`timeout` seconds.
        """

    def query(self,data: bytes, num_bytes: int | None = None, slow: int | None = False) -> bytes:
        """Perform a write and then read operation in series.

        Args:
            data (bytes):
                Raw bytes to transmit.

        Keyword Arguments;
            num_bytes (int | None):
                Optional maximum frame size for this call.  When ``None``,
                the transport uses the protocol-defined frame-size limit.
            slow (int|None, None):
                Whether to expect the write to result in a slow query and thus
                to pause for *slow* milliseconds afterwards.

        Returns:
            (bytes):
                The bytes received from the instrument.

        Raises:
            ConnectionError:
                If the transport is not open.
            TimeoutError:
                If no data is received within :attr:`timeout` seconds.
            OSError:
                If a low-level I/O error occurs.
        """
        self.write(data, slow=slow)
        return self.read(num_bytes)

    def read_until(self, terminator: bytes = b"\n") -> bytes:
        """Read bytes from the instrument until *terminator* is encountered.

        The default implementation repeatedly calls :meth:`read` and appends
        complete frames until *terminator* is found.

        Args:
            terminator (bytes):
                Byte sequence that marks the end of a response.
                Defaults to ``b"\\n"``.

        Returns:
            (bytes):
                All bytes received up to and including the *terminator*.

        Raises:
            ConnectionError:
                If the transport is not open.
            TimeoutError:
                If no data is received within :attr:`timeout` seconds.

        Examples:
            >>> from stoner_measurement.instruments.transport import NullTransport
            >>> t = NullTransport(responses=[b"hello\\n"])
            >>> t.open()
            >>> t.read_until(b"\\n")
            b'hello\\n'
            >>> t.close()
        """
        buf = b""
        while True:
            chunk = self.read()
            buf += chunk
            if buf.endswith(terminator):
                break
        return buf

    def set_protocol(self, protocol: object) -> None:
        """Bind a protocol instance to this transport.

        Transports that need protocol-specific framing details (for example, a
        read terminator) can override :meth:`_apply_protocol` to consume the
        supplied protocol object.

        Args:
            protocol (object):
                Protocol instance used by the owning instrument.
        """
        self._protocol = protocol
        frame_size = getattr(protocol, "max_frame_size", DEFAULT_MAX_FRAME_SIZE)
        try:
            frame_size = int(frame_size)
        except (TypeError, ValueError):
            frame_size = DEFAULT_MAX_FRAME_SIZE
        if frame_size <= 0:
            frame_size = DEFAULT_MAX_FRAME_SIZE
        self._max_frame_size = frame_size

        terminator = getattr(protocol, "terminator", None)
        if isinstance(terminator, bytes):
            self._read_terminator = terminator
        elif isinstance(terminator, str):
            self._read_terminator = terminator.encode("latin-1")
        else:
            self._read_terminator = None
        self._apply_protocol(protocol)

    def _resolve_max_frame_size(self, num_bytes: int | None = None) -> int:
        """Return the frame-size limit to use for a read operation.

        Args:
            num_bytes (int | None):
                Optional per-call limit.

        Returns:
            (int):
                Effective frame-size limit in bytes.
        """
        if num_bytes is None:
            return self._max_frame_size
        return max(1, int(num_bytes))

    def _apply_protocol(self, protocol: object) -> None:
        """Apply protocol-specific settings to an active transport.

        The base implementation is a no-op.  Subclasses may override this when
        the underlying link layer supports protocol-driven configuration.

        Args:
            protocol (object):
                Protocol instance previously provided via :meth:`set_protocol`.
        """

    def flush(self) -> None:
        """Flush any pending data in the transport buffers.

        The default implementation is a no-op; override in subclasses where
        a hardware flush operation is meaningful.
        """

    def recover_query_timeout(self) -> bool:
        """Restore framing after a query times out, if supported.

        Return true only after discarding any partial request or stale reply
        so another query can be sent safely. Callers hold the resource lock.
        """
        return False

    def read_status_byte(self) -> int | None:
        """Return the instrument status byte via an out-of-band mechanism.

        Some transports (notably GPIB) can perform a *serial poll* to read
        the IEEE 488.2 status byte (STB) without sending a command, allowing
        the caller to check whether an error condition exists before issuing
        an expensive error-queue query.

        The default implementation returns ``None``, indicating that no
        out-of-band mechanism is available.  Subclasses that support
        hardware-level status polling (e.g. :class:`GpibTransport`) should
        override this method.

        If :meth:`read_status_byte` returns ``None``,
        :meth:`~stoner_measurement.instruments.base_instrument.BaseInstrument.check_for_errors`
        will fall back to issuing the protocol's
        :attr:`~stoner_measurement.instruments.protocol.base.BaseProtocol.error_query`
        command directly.

        Returns:
            (int | None):
                The 8-bit status byte, or ``None`` if not supported.

        Examples:
            >>> from stoner_measurement.instruments.transport import NullTransport
            >>> NullTransport().read_status_byte() is None
            True
        """
        return None

    @contextmanager
    def suppress_status_error_check(self) -> Iterator[None]:
        """Temporarily permit recovery commands despite a stale status error.

        Most transports do not reject writes based on an out-of-band status
        byte, so the base implementation is a no-op. Status-aware transports
        override this context manager to suspend only their low-level status
        rejection while an instrument driver clears or resets the device.
        """
        yield

    def wait_for_srq(self, timeout: float) -> bool | None:
        """Wait for SRQ natively, or return ``None`` when unsupported."""
        return None

    @classmethod
    def from_uri(cls, uri: str) -> BaseTransport:
        """Construct the appropriate transport instance from a URI or VISA resource string.

        Two input formats are recognised:

        **URI strings** use a ``scheme://...`` format:

        * ``serial:///dev/ttyUSB0?baud_rate=9600`` — :class:`SerialTransport`.
          On Windows use ``serial://COM3?baud_rate=9600``.  Query parameters
          mirror the :class:`SerialTransport` constructor keyword arguments:
          ``baud_rate`` (alias ``baud``), ``data_bits``, ``stop_bits``,
          ``parity``, ``timeout``.
        * ``tcp://host:port?timeout=2.0`` — :class:`EthernetTransport`.
        * ``udp://host:port?timeout=2.0`` — :class:`UdpTransport`.
        * ``gpib://board:address/?timeout=2.0`` or ``gpib://address/?timeout=2.0``
          — :class:`GpibTransport`.  When only one component is present it is
          treated as the *address*; the *board* defaults to ``0``.

        **VISA resource strings** follow the IVI/VISA convention and do not
        contain ``://``:

        * ``GPIB[N]::primary[::secondary][::INSTR]`` — :class:`GpibTransport`.
        * ``TCPIP[N]::host::port::SOCKET`` — :class:`EthernetTransport`.
        * ``TCPIP[N]::host::INSTR`` — :class:`EthernetTransport` on the
          default SCPI port ``5025``.
        * ``ASRL<port>::INSTR`` — :class:`SerialTransport`.  The port name is
          everything after ``ASRL`` and before ``::INSTR``, e.g.
          ``ASRL/dev/ttyUSB0::INSTR`` or ``ASRLCOM3::INSTR``.

        Args:
            uri (str):
                URI string or VISA resource string describing the transport.

        Returns:
            (BaseTransport):
                A concrete transport instance corresponding to *uri*.

        Raises:
            ValueError:
                If the URI scheme or VISA resource type is not supported, or if
                required components (host, port, address) are missing.

        Examples:
            >>> from stoner_measurement.instruments.transport import BaseTransport, SerialTransport
            >>> t = BaseTransport.from_uri("serial:///dev/ttyUSB0?baud_rate=9600")
            >>> isinstance(t, SerialTransport)
            True
            >>> t.port
            '/dev/ttyUSB0'
            >>> t.baud_rate
            9600
            >>> from stoner_measurement.instruments.transport import EthernetTransport
            >>> t = BaseTransport.from_uri("tcp://192.168.1.100:5025")
            >>> isinstance(t, EthernetTransport)
            True
            >>> t.host
            '192.168.1.100'
            >>> t.port
            5025
            >>> from stoner_measurement.instruments.transport import GpibTransport
            >>> t = BaseTransport.from_uri("GPIB0::22::INSTR")
            >>> isinstance(t, GpibTransport)
            True
            >>> t.address
            22
            >>> t.board
            0
        """
        if "://" not in uri:
            return cls._from_visa_resource_string(uri)
        return cls._from_uri_string(uri)

    @staticmethod
    def _parse_timeout(query: dict) -> float:
        """Extract the timeout value from a parsed URI query dict, defaulting to 2.0."""
        values = query.get("timeout")
        timeout_str = values[0] if values else None
        return float(timeout_str) if timeout_str is not None else 2.0

    @classmethod
    def _serial_transport_from_uri(
        cls, parsed: urllib.parse.ParseResult, query: dict, timeout: float, uri: str
    ) -> BaseTransport:
        """Build a :class:`SerialTransport` from URI components."""
        from stoner_measurement.instruments.transport.serial_transport import (
            SerialTransport,
        )

        def _qp(name: str, default: str | None = None) -> str | None:
            values = query.get(name)
            return values[0] if values else default

        port = parsed.netloc if parsed.netloc else parsed.path
        if not port:
            raise ValueError(f"No serial port specified in URI: {uri!r}")
        baud_str = _qp("baud_rate") or _qp("baud")
        return SerialTransport(
            port=port,
            baud_rate=int(baud_str) if baud_str is not None else 9600,
            data_bits=int(_qp("data_bits") or 8),
            stop_bits=float(_qp("stop_bits") or 1),
            parity=(_qp("parity") or "N").upper(),
            xonxoff=(_qp("xonxoff") or "").lower() in ("1", "true", "yes"),
            rtscts=(_qp("rtscts") or "").lower() in ("1", "true", "yes"),
            timeout=timeout,
        )

    @classmethod
    def _from_uri_string(cls, uri: str) -> BaseTransport:
        """Parse a ``scheme://...`` URI and return the matching transport."""
        parsed = urllib.parse.urlparse(uri)
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
        scheme = parsed.scheme.lower()
        timeout = cls._parse_timeout(query)

        if scheme == "serial":
            return cls._serial_transport_from_uri(parsed, query, timeout, uri)

        if scheme in ("tcp", "tcpip"):
            from stoner_measurement.instruments.transport.ethernet_transport import (
                EthernetTransport,
            )

            host = parsed.hostname
            port_num = parsed.port
            if not host or port_num is None:
                raise ValueError(f"TCP URI must include host and port: {uri!r}")
            return EthernetTransport(host=host, port=port_num, timeout=timeout)

        if scheme == "udp":
            from stoner_measurement.instruments.transport.udp_transport import (
                UdpTransport,
            )

            host = parsed.hostname
            port_num = parsed.port
            if not host or port_num is None:
                raise ValueError(f"UDP URI must include host and port: {uri!r}")
            return UdpTransport(host=host, port=port_num, timeout=timeout)

        if scheme == "gpib":
            from stoner_measurement.instruments.transport.gpib_transport import (
                GpibTransport,
            )

            if parsed.port is not None:
                board = int(parsed.hostname or 0)
                address = parsed.port
            else:
                board = 0
                address = int(parsed.hostname or parsed.path.strip("/"))
            return GpibTransport(address=address, board=board, timeout=timeout)

        raise ValueError(f"Unsupported URI scheme: {scheme!r}")

    @classmethod
    def _from_visa_resource_string(cls, resource: str) -> BaseTransport:
        """Parse a VISA resource string and return the matching transport.

        Recognised prefixes: ``GPIB``, ``TCPIP``, ``ASRL``.
        """
        if resource.strip().upper().startswith("GPIB"):
            from stoner_measurement.instruments.transport.gpib_transport import GpibTransport

            return GpibTransport.from_resource_string(resource)

        if not _VISA_RE.match(resource):
            raise ValueError(f"Unrecognised VISA resource string: {resource!r}")

        parts = resource.split("::")
        prefix_upper = parts[0].upper()

        if prefix_upper.startswith("TCPIP"):
            from stoner_measurement.instruments.transport.ethernet_transport import (
                EthernetTransport,
            )

            host = parts[1]
            suffix = parts[-1].upper()
            if suffix == "SOCKET":
                port = int(parts[2])
            else:
                port = 5025
            return EthernetTransport(host=host, port=port)

        if prefix_upper.startswith("ASRL"):
            from stoner_measurement.instruments.transport.serial_transport import (
                SerialTransport,
            )

            port = parts[0][4:]
            if not port:
                raise ValueError(f"No serial port in VISA resource string: {resource!r}")
            return SerialTransport(port=port)

        raise ValueError(f"Unsupported VISA resource string: {resource!r}")

    def __enter__(self) -> BaseTransport:
        """Open the transport and return ``self`` for use as a context manager.

        Returns:
            (BaseTransport):
                This transport instance.

        Examples:
            >>> from stoner_measurement.instruments.transport import NullTransport
            >>> with NullTransport() as t:
            ...     t.is_open
            True
        """
        self.open()
        return self

    def __exit__(self, *_: object) -> None:
        """Close the transport when leaving a ``with`` block."""
        self.close()

    def _log_comms_traffic(self, direction: str, payload: bytes|str|int) -> None:
        """Emit a transcript log entry for one instrument I/O event.

        Args:
            direction (str):
                Traffic direction token: ``"TX"`` for transmitted bytes or
                ``"RX"`` for received bytes.
            payload (bytes):
                Raw payload bytes sent to or received from the instrument.

        Notes:
            ``errors='backslashreplace'`` is used when decoding *payload* so
            that instruments which send non-UTF-8 binary frames (e.g. raw
            IEEE 488.2 binary block data) are still represented as printable
            text in the log rather than causing a ``UnicodeDecodeError``.
        """
        if CommsMode.invalid(direction.upper()):
            raise ValueError(f"Unreognised traffic direction {direction}")
        direction=direction.upper()
        match payload:
            case str():
                decoded_payload = payload
            case int():
                decoded_payload = f"{payload}"
            case bytes():
                decoded_payload = payload.decode(
                    "utf-8",
                    errors="backslashreplace",
                    )
            case _:
                raise TypeError(f"Bad type to log: {type(payload)}")
        decoded_payload = decoded_payload.rstrip("\r\n").encode("unicode_escape").decode()
        address = self.transport_address
        address_prefix = f"[{address}] " if address else ""
        self._comms_logger.debug(
            f"{address_prefix}{direction} {decoded_payload}",
            extra={
                "sm_traffic_channel": "instrument_comms",
                "sm_traffic_direction": direction,
                "sm_transport_address": address,
            },
        )
