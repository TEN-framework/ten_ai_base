#
# This file is part of TEN Framework, an open source project.
# Licensed under the Apache License, Version 2.0.
# See the LICENSE file for more information.
#
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from .message import ModuleConnectionStatus, metadata_with_connection_session_id


@dataclass(frozen=True)
class ConnectionStatusTransition:
    current: ModuleConnectionStatus
    last: ModuleConnectionStatus
    connection_session_id: str = ""
    code: int = 0
    message: str = ""
    valid: bool = True


class ConnectionStatusMachine:
    """
    Owns connecting / connected / disconnected transitions for long-lived
    vendor connections. Event emission stays with the caller.

    ``_status`` tracks the event sequence for reporting and observation only;
    the authoritative connection state is the vendor's ``is_connected()``.
    Do not treat ``machine.status == CONNECTED`` as proof of a live connection.
    """

    def __init__(
        self,
        initial: ModuleConnectionStatus = ModuleConnectionStatus.DISCONNECTED,
    ) -> None:
        self._status = initial
        self._connection_session_id: str | None = None

    @property
    def status(self) -> ModuleConnectionStatus:
        return self._status

    @staticmethod
    def is_valid_transition(
        last_status: ModuleConnectionStatus,
        new_status: ModuleConnectionStatus,
    ) -> bool:
        if last_status == new_status:
            return False

        if new_status == ModuleConnectionStatus.DISCONNECTED:
            return True

        if new_status == ModuleConnectionStatus.CONNECTING:
            return last_status in (
                ModuleConnectionStatus.DISCONNECTED,
                ModuleConnectionStatus.CONNECTED,
            )

        if new_status == ModuleConnectionStatus.CONNECTED:
            return last_status == ModuleConnectionStatus.CONNECTING

        return False

    def try_connecting(self) -> ConnectionStatusTransition | None:
        if self._status == ModuleConnectionStatus.CONNECTING:
            return None
        return self._apply(ModuleConnectionStatus.CONNECTING)

    def try_connected(self) -> ConnectionStatusTransition | None:
        if self._status == ModuleConnectionStatus.CONNECTED:
            return None
        return self._apply(ModuleConnectionStatus.CONNECTED)

    def try_disconnected(
        self, *, code: int = 0, message: str = "closed"
    ) -> ConnectionStatusTransition | None:
        if self._status == ModuleConnectionStatus.DISCONNECTED:
            return None
        return self._apply(
            ModuleConnectionStatus.DISCONNECTED,
            code=code,
            message=message,
        )

    def _mint_connection_session_id(self) -> str:
        self._connection_session_id = uuid.uuid4().hex
        return self._connection_session_id

    def _apply(
        self,
        new_status: ModuleConnectionStatus,
        *,
        code: int = 0,
        message: str = "",
    ) -> ConnectionStatusTransition:
        last_status = self._status
        valid = self.is_valid_transition(last_status, new_status)
        if new_status == ModuleConnectionStatus.CONNECTING:
            connection_session_id = self._mint_connection_session_id()
        elif self._connection_session_id is None:
            connection_session_id = self._mint_connection_session_id()
        else:
            connection_session_id = self._connection_session_id
        self._status = new_status
        disconnected = new_status == ModuleConnectionStatus.DISCONNECTED
        if disconnected:
            self._connection_session_id = None
        return ConnectionStatusTransition(
            current=new_status,
            last=last_status,
            connection_session_id=connection_session_id,
            code=code if disconnected else 0,
            message=message if disconnected else "",
            valid=valid,
        )


def transition_for_connection_state(
    machine: ConnectionStatusMachine,
    state: str,
    *,
    code: int = 0,
    message: str = "",
    on_invalid: Callable[[ConnectionStatusTransition], None] | None = None,
) -> ConnectionStatusTransition | None:
    match state:
        case "connecting":
            transition = machine.try_connecting()
        case "connected":
            transition = machine.try_connected()
        case "disconnected":
            transition = machine.try_disconnected(code=code, message=message or "closed")
        case _:
            return None
    if transition is not None and not transition.valid and on_invalid is not None:
        on_invalid(transition)
    return transition


def connection_state_report_transition(
    machine: ConnectionStatusMachine,
    state: str,
    *,
    reason: str | None = None,
    error_reason: str | None = None,
    normal_closure_reason: str = "normal_closure",
    on_invalid: Callable[[ConnectionStatusTransition], None] | None = None,
) -> tuple[ConnectionStatusTransition | None, bool, int, str]:
    is_error_disconnect = (
        state == "disconnected"
        and bool(reason)
        and reason != normal_closure_reason
    )
    disconnect_code = 1000 if is_error_disconnect else 0
    disconnect_message = (
        (error_reason or reason or "") if is_error_disconnect else ""
    )
    transition = transition_for_connection_state(
        machine,
        state,
        code=disconnect_code,
        message=disconnect_message,
        on_invalid=on_invalid,
    )
    return transition, is_error_disconnect, disconnect_code, disconnect_message


def connection_status_wire_fields(
    transition: ConnectionStatusTransition,
    current: str,
    *,
    metadata: dict[str, object] | None = None,
    code: int = 0,
    message: str = "",
) -> dict[str, object]:
    is_disconnected = current == "disconnected"
    return {
        "last": transition.last.value if transition.last else None,
        "code": code if is_disconnected else 0,
        "message": message if is_disconnected else "",
        "metadata": metadata_with_connection_session_id(
            metadata,
            transition.connection_session_id,
        ),
    }