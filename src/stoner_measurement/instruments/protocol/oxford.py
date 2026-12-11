"""Oxford Instruments carriage-return-terminated protocol.

Oxford Instruments cryogenic equipment (ITC, IPS, ILM, …) uses a simple
ASCII protocol where:

* Every command is a single uppercase letter optionally followed by a
  numeric argument, terminated by a carriage return (``\\r``).
* Responses begin with the echo of the command letter, followed by data
  and terminated with a carriage return.
* Status is encoded in a single-character status byte embedded in
  certain responses.

References:
    Oxford Instruments ITC503 Operator's Handbook, Issue 4 (April 2000).
    Oxford Instruments IPS120-10 Operator's Handbook, Issue 06 (November 2000),
    sections 5.2, 5.3 and 6.1.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from stoner_measurement.instruments.errors import InstrumentError
from stoner_measurement.instruments.protocol.base import (
    DEFAULT_MAX_FRAME_SIZE,
    BaseProtocol,
)

if TYPE_CHECKING:
    from re import Pattern

    from stoner_measurement.instruments.transport.base import BaseTransport

#: Terminator appended to every outgoing Oxford message.
OXFORD_TERMINATOR = b"\r"
_STATUS_PROBE_READ_LIMIT = 3


def confirm_oxford_status(transport: BaseTransport, protocol: BaseProtocol, status_pattern: Pattern[str]) -> None:
    """Send one read-only X probe and accept a complete model-specific status reply.

    Discard leftover acknowledgements or data responses. Limit recovery to
    three receive operations, each using the transport's existing timeout.
    The caller holds the resource lock throughout the probe.
    """
    transport.write(protocol.format_query("X"))
    for _ in range(_STATUS_PROBE_READ_LIMIT):
        for frame in transport.read().splitlines(keepends=True):
            if frame.startswith(b"X") and frame.endswith((b"\r", b"\n")):
                status = frame[1:].rstrip(b"\r\n").decode("ascii", errors="replace")
                if status_pattern.fullmatch(status):
                    return
    raise InstrumentError("No complete Oxford status reply after communications reset", command="X")


class OxfordProtocol(BaseProtocol):
    """Oxford Instruments carriage-return-terminated ASCII protocol.

    Oxford Instruments instruments echo the command letter as the first
    character of each response.  An error is indicated when the response
    payload (after stripping the echo character) begins with ``"?"``.
    Because the error is carried in the normal response, this protocol sets
    :attr:`errors_in_response` to ``True``; callers should invoke
    :meth:`check_error` on every parsed query response. Actions require a
    single command-letter acknowledgement, except for Q communications-mode
    commands and explicitly dollar-prefixed commands that suppress replies.

    Attributes:
        terminator (bytes):
            Byte sequence appended to outgoing messages.
            Defaults to ``b"\\r"``.

    Examples:
        >>> from stoner_measurement.instruments.protocol import OxfordProtocol
        >>> p = OxfordProtocol()
        >>> p.format_command("S5")
        b'S5\\r'
        >>> p.format_query("R1")
        b'R1\\r'
        >>> p.parse_response(b'R1.234\\r')
        '1.234'
        >>> p.errors_in_response
        True
        >>> p.error_query is None
        True
    """

    @property
    def errors_in_response(self) -> bool:
        """``True`` — Oxford errors are embedded in the response payload.

        Returns:
            (bool):
                Always ``True`` for :class:`OxfordProtocol`.

        Examples:
            >>> from stoner_measurement.instruments.protocol import OxfordProtocol
            >>> OxfordProtocol().errors_in_response
            True
        """
        return True

    def __init__(
        self,
        terminator: bytes = OXFORD_TERMINATOR,
        *,
        max_frame_size: int = DEFAULT_MAX_FRAME_SIZE,
    ) -> None:
        """Initialise the Oxford Instruments protocol.

        Keyword Parameters:
            terminator (bytes):
                Byte sequence appended to every outgoing message.
                Defaults to ``b"\\r"``.
            max_frame_size (int):
                Maximum number of response bytes expected in one frame.
                Defaults to ``DEFAULT_MAX_FRAME_SIZE`` (``4096``).
        """
        self.terminator = terminator
        self._max_frame_size = max_frame_size

    @property
    def max_frame_size(self) -> int:
        """Maximum response-frame size expected for one Oxford reply.

        Returns:
            (int):
                Maximum number of bytes to read for one Oxford response.
        """
        return self._max_frame_size

    def format_command(self, command: str) -> bytes:
        """Format an Oxford Instruments command for transmission.

        Args:
            command (str):
                Command string without terminator.

        Returns:
            (bytes):
                ASCII-encoded command with carriage-return appended.

        Examples:
            >>> from stoner_measurement.instruments.protocol import OxfordProtocol
            >>> OxfordProtocol().format_command("H1")
            b'H1\\r'
        """
        return command.encode("ascii") + self.terminator

    def format_query(self, query: str) -> bytes:
        """Format an Oxford Instruments query for transmission.

        Oxford Instruments does not formally distinguish commands from
        queries; both are formatted identically.

        Args:
            query (str):
                Query string without terminator.

        Returns:
            (bytes):
                ASCII-encoded query with carriage-return appended.

        Examples:
            >>> from stoner_measurement.instruments.protocol import OxfordProtocol
            >>> OxfordProtocol().format_query("R1")
            b'R1\\r'
        """
        return query.encode("ascii") + self.terminator

    def command_expects_acknowledgement(self, command: str) -> bool:
        """Return whether an Oxford action returns a command-letter reply.

        Args:
            command (str): Action command without its terminator.

        Returns:
            (bool): False for communications-mode Q commands and explicit
                dollar-prefixed reply suppression; True otherwise.
        """
        return not command.startswith(("Q", "$"))

    def validate_acknowledgement(self, raw: bytes, *, command: str) -> None:
        """Require an accepted action's single command-letter acknowledgement.

        Args:
            raw (bytes): Action reply received from the transport.
            command (str): Action command that produced the reply.

        Raises:
            InstrumentError: The action was rejected or its reply is malformed.
        """
        response = raw.decode("ascii", errors="replace").strip()
        self.check_error(response, command=command)
        if response != command[:1]:
            raise InstrumentError(
                f"Oxford Instruments: invalid acknowledgement {response!r}", command=command
            )

    def parse_float(self, response: str, *, command: str) -> float:
        """Parse the first comma-separated numeric Oxford payload.

        Args:
            response (str): Payload after command-echo removal.
            command (str): Query command used for error context.

        Returns:
            (float): Numeric value in the first response field.

        Raises:
            ValueError: The first field is not numeric.
        """
        return super().parse_float(response.split(",", maxsplit=1)[0], command=command)

    def parse_response(self, raw: bytes, *, command: str | None = None) -> str:
        """Parse a raw Oxford Instruments response.

        Oxford responses often echo the command letter as their first
        character. This method strips that leading echo character only
        when it matches the first character of *command* (case-insensitively),
        then strips the trailing carriage return and surrounding whitespace.

        Args:
            raw (bytes):
                Raw bytes received from the instrument.

        Keyword Parameters:
            command (str | None):
                Command/query string that produced *raw*.  When provided,
                a leading echoed command character is removed only if it
                matches the first character of this command, ignoring case. Defaults to
                ``None``.

        Returns:
            (str):
                Response payload with any matching echo character and the
                terminator removed.

        Notes:
            When *command* is not provided, this method uses legacy
            behaviour and strips the first character for multi-character
            responses.

        Examples:
            >>> from stoner_measurement.instruments.protocol import OxfordProtocol
            >>> OxfordProtocol().parse_response(b'R1.234\\r', command="R1")
            '1.234'
            >>> OxfordProtocol().parse_response(b'ITC503 Version 1.11\\r', command="V")
            'ITC503 Version 1.11'
            >>> OxfordProtocol().parse_response(b'S$A0C0H1L0R0B0\\r', command="S")
            '$A0C0H1L0R0B0'
        """
        decoded = raw.decode("ascii", errors="replace").strip()
        if len(decoded) <= 1:
            return decoded

        if command:
            first_command_char = command[:1]
            if first_command_char and decoded[:1].upper() == first_command_char.upper():
                return decoded[1:]
            return decoded

        # Backward-compatible fallback when command context is unavailable.
        return decoded[1:]

    def check_error(self, response: str, *, command: str | None = None) -> None:
        """Raise :exc:`~stoner_measurement.instruments.errors.InstrumentError` if *response* indicates an Oxford error.

        Oxford instruments respond with a payload starting with ``"?"`` when
        the instrument did not understand the command.

        Args:
            response (str):
                Parsed response string (echo character already stripped by
                :meth:`parse_response`).

        Keyword Parameters:
            command (str | None):
                The original command that was sent.

        Raises:
            InstrumentError:
                If the response starts with ``"?"``.

        Examples:
            >>> from stoner_measurement.instruments.protocol import OxfordProtocol
            >>> OxfordProtocol().check_error("1.234")  # no exception
            >>> try:
            ...     OxfordProtocol().check_error("?", command="R99")
            ... except Exception as exc:
            ...     print(type(exc).__name__, exc)
            InstrumentError Oxford Instruments: unrecognised command (command: R99)
        """
        if response.startswith("?"):
            raise InstrumentError(
                "Oxford Instruments: unrecognised command",
                command=command,
            )
