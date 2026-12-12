"""Fixtures for the tests that need a running Home Assistant.

Author: Jonis Maurin Ceará <jmceara AT gmail.com>
Based on the code developed by Carlos Jose Fernandes,
available at https://github.com/fernac03/JFL_ACTIVE

These tests drive the integration over a **real TCP socket** rather than a mocked one. The sprint's
acceptance criteria are about socket behaviour — a reconnect mid-session, a malformed frame, three
panels on one port, the port actually being freed on unload — and a mocked socket cannot fail any of
them. Nothing here binds a fixed port: one is claimed and released just before use, so the suite is
safe to run on a machine that is also running the lab.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncGenerator, Callable, Generator
from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigSubentryData
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant, ServiceRegistry, StateMachine
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pyjfl import PgmRecord
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.jfl_alarm.const import (
    CONF_READ_ONLY,
    CONF_SERIAL,
    DOMAIN,
    SUBENTRY_TYPE_PANEL,
)
from custom_components.jfl_alarm.coordinator import JflPanelCoordinator
from tests.panel_sim import FakePanel

LOOPBACK = "127.0.0.1"


def free_port() -> int:
    """Claim an unused TCP port and release it again.

    There is an unavoidable race between releasing and rebinding, but binding to a fixed port would
    collide with the developer's own lab, which is a far more likely failure.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOOPBACK, 0))
        return int(probe.getsockname()[1])


@pytest.fixture(autouse=True)
def allow_real_sockets(socket_enabled: None) -> None:
    """Let these tests open real sockets.

    The Home Assistant harness blocks `socket.socket` by default, and rightly so — a unit test that
    reaches the network is a flaky test. Here the socket *is* the subject: this integration exists
    to listen on one, and the sprint's acceptance criteria are about what happens on it. Everything
    bound stays on the loopback interface.
    """


@pytest.fixture(autouse=True)
def slow_status_poll() -> Generator[None]:
    """Stretch the status-poll interval so `_poll_forever` never fires mid-test.

    `status_interval` is not user-configurable — every entry gets `DEFAULT_STATUS_INTERVAL` — so a
    suite that left it at 30 seconds would still be short enough for a slow CI run to catch a real
    poll landing between a test's own status frame and its assertions. Patched to an hour instead of
    threaded through `make_entry`, because nothing about the setting is per-entry anymore.
    """
    with patch("custom_components.jfl_alarm.DEFAULT_STATUS_INTERVAL", 3600):
        yield


def _resolve_entity_id(states: StateMachine, entity_id: str) -> str:
    """Map a test's short `entity_id` onto the one this Home Assistant version generated.

    Home Assistant 2026.9 replaced `via_device` with real child devices (`parent_device_id`), and
    from then on an entity on a child device (the fence, a partition, a zone) has the **parent's
    name in its `entity_id`**: `switch.active_32_duo_electric_fence` rather than
    `switch.electric_fence`. `device.py` supports both mechanisms at runtime, so the suite must run
    on both too. Tests keep the short form; an id that does not exist is resolved to the single
    entity of the same domain whose id ends in `_<object_id>`. Ambiguity is left unresolved, so a
    wrong match fails the test instead of passing it.
    """
    if not isinstance(entity_id, str) or "." not in entity_id:
        return entity_id
    if _ORIGINAL_GET(states, entity_id) is not None:
        return entity_id
    domain, object_id = entity_id.split(".", 1)
    matches = [
        candidate
        for candidate in states.async_entity_ids(domain)
        if candidate.endswith(f"_{object_id}")
    ]
    return matches[0] if len(matches) == 1 else entity_id


def _resolve_registry_id(registry: er.EntityRegistry, entity_id: str) -> str:
    """The same mapping as `_resolve_entity_id`, against the entity registry.

    Needed for entities that are registered but disabled by default, which never reach the state
    machine — the per-zone connectivity sensors, for example.
    """
    if not isinstance(entity_id, str) or "." not in entity_id or entity_id in registry.entities:
        return entity_id
    domain, object_id = entity_id.split(".", 1)
    matches = [
        candidate
        for candidate in registry.entities
        if candidate.startswith(f"{domain}.") and candidate.endswith(f"_{object_id}")
    ]
    return matches[0] if len(matches) == 1 else entity_id


_ORIGINAL_REGISTRY_GET = er.EntityRegistry.async_get
_ORIGINAL_REGISTRY_UPDATE = er.EntityRegistry.async_update_entity
_ORIGINAL_GET = StateMachine.get
_ORIGINAL_CALL = ServiceRegistry.async_call


@pytest.fixture(autouse=True)
def child_device_entity_ids() -> Generator[None]:
    """Let short `entity_id`s work on Home Assistant before and after 2026.9. See above."""

    def get(self: StateMachine, entity_id: str) -> Any:  # noqa: ANN401
        return _ORIGINAL_GET(self, _resolve_entity_id(self, entity_id))

    async def async_call(
        self: ServiceRegistry,
        domain: str,
        service: str,
        service_data: Any = None,  # noqa: ANN401
        *args: Any,  # noqa: ANN401
        **kwargs: Any,  # noqa: ANN401
    ) -> Any:  # noqa: ANN401
        if isinstance(service_data, dict) and "entity_id" in service_data:
            states = self._hass.states
            target = service_data["entity_id"]
            resolved = (
                [_resolve_entity_id(states, item) for item in target]
                if isinstance(target, list)
                else _resolve_entity_id(states, target)
            )
            service_data = {**service_data, "entity_id": resolved}
        return await _ORIGINAL_CALL(self, domain, service, service_data, *args, **kwargs)

    def registry_get(self: er.EntityRegistry, entity_id: str) -> Any:  # noqa: ANN401
        return _ORIGINAL_REGISTRY_GET(self, _resolve_registry_id(self, entity_id))

    def registry_update(self: er.EntityRegistry, entity_id: str, **kwargs: Any) -> Any:  # noqa: ANN401
        return _ORIGINAL_REGISTRY_UPDATE(self, _resolve_registry_id(self, entity_id), **kwargs)

    with (
        patch.object(StateMachine, "get", get),
        patch.object(ServiceRegistry, "async_call", async_call),
        patch.object(er.EntityRegistry, "async_get", registry_get),
        patch.object(er.EntityRegistry, "async_update_entity", registry_update),
    ):
        yield


@pytest.fixture
def port() -> int:
    """A free TCP port for this test's listener."""
    return free_port()


@pytest.fixture
def panel() -> FakePanel:
    """An Active 32 Duo with two partitions and an electric fence."""
    return FakePanel()


def make_entry(
    port: int,
    *,
    serials: list[str] | None = None,
    options: dict[str, Any] | None = None,
    subentry_data: dict[str, Any] | None = None,
    title: str | None = None,
) -> MockConfigEntry:
    """Build a config entry with one panel subentry per serial in *serials*.

    The subentry title becomes the device name, and therefore the `entity_id` prefix, so it is set
    to something short and predictable rather than to the serial.
    """
    subentries: list[ConfigSubentryData] = [
        ConfigSubentryData(
            data={CONF_SERIAL: serial, CONF_READ_ONLY: True, **(subentry_data or {})},
            subentry_type=SUBENTRY_TYPE_PANEL,
            title=title or "Active 32 Duo",
            unique_id=serial,
        )
        for serial in (serials if serials is not None else ["0000000001"])
    ]
    return MockConfigEntry(
        domain=DOMAIN,
        title=f"JFL Alarm ({port})",
        data={CONF_HOST: LOOPBACK, CONF_PORT: port},
        options=options or {},
        unique_id=str(port),
        subentries_data=subentries,
    )


def announce_programming(
    coordinator: JflPanelCoordinator, pgms: dict[int, int] | None = None
) -> None:
    """Tell *coordinator* its programming has been read, without driving thirty round trips.

    **The PGM switches wait for the panel's functions** — `pgm_functions_known`, ADR-0017 — because
    a function decides which device the switch belongs to, whether it is a control and whether it is
    created enabled. A test that is about the *command* a PGM switch sends still has to get past
    that gate, and a real read is the wrong way to do it here: `serve_programming` consumes the same
    socket the test then reads its command frames from.

    *pgms* maps PGM number to function byte. A number left out has no record at all, which is what
    a panel whose PGM region did not come back looks like, and which produces an ordinary switch.

    `tests/integration/test_capability_detection.py` (this repository's own tree; the `core` publish
    target renames it to `tests/components/jfl_alarm/test_capability_detection.py`) covers the real
    path — a read served over the socket, placing the fence's output on the fence device — so
    nothing here is the only cover for it.
    """
    coordinator.programming = replace(
        coordinator.programming,
        read_at=dt_util.utcnow(),
        pgms={
            number: PgmRecord(number=number, name="", attributes=bytes([0, 0, 0, 0, 0, function]))
            for number, function in (pgms or {}).items()
        },
    )
    coordinator.async_update_listeners()


@pytest.fixture
def entry(port: int) -> MockConfigEntry:
    """A config entry for one Active 32 Duo, with polling effectively switched off.

    The poll interval is pushed out to an hour so that no test depends on a timer firing; the tests
    that care about polling drive it explicitly.
    """
    return make_entry(port)


@pytest.fixture
async def setup_entry(
    hass: HomeAssistant, entry: MockConfigEntry
) -> AsyncGenerator[MockConfigEntry]:
    """Add and set up the entry, and make sure it is unloaded afterwards.

    Unloading matters more than usual here: a listener left running holds a port, and the next test
    that asked for "a free port" may have been handed the same one.
    """
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield entry
    if entry.state.recoverable:
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


async def wait_until(
    hass: HomeAssistant, predicate: Callable[[], bool], timeout: float = 5.0
) -> None:
    """Let the event loop run until *predicate* holds.

    Bytes written to a socket do not arrive because `async_block_till_done` was called — they arrive
    when the reader task is scheduled and the kernel has them. Polling a condition is the honest way
    to wait for that; a fixed sleep is either flaky or slow, and usually both.
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition was never met")
        await asyncio.sleep(0.01)
        await hass.async_block_till_done()


class PanelConnection:
    """A fake panel's end of a real TCP connection to the listener."""

    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, panel: FakePanel
    ) -> None:
        """Wrap an open socket to the listener."""
        self.reader = reader
        self.writer = writer
        self.panel = panel
        self._programming_task: asyncio.Task[None] | None = None

    async def send(self, frame: bytes) -> None:
        """Write one frame and let the event loop deliver it."""
        self.writer.write(frame)
        await self.writer.drain()

    async def read_reply(self, timeout: float = 2.0) -> bytes:
        """Read whatever the listener sends back."""
        async with asyncio.timeout(timeout):
            return await self.reader.read(256)

    async def introduce(self, hass: HomeAssistant) -> bytes:
        """Send the connection frame and return the acknowledgement."""
        await self.send(self.panel.connection())
        reply = await self.read_reply()
        await hass.async_block_till_done()
        return reply

    async def report_status(self, hass: HomeAssistant, coordinator) -> None:
        """Send a status frame and wait until the coordinator has actually absorbed it."""
        before = coordinator.data.status
        await self.send(self.panel.status())
        await wait_until(hass, lambda: coordinator.data.status is not before)

    def serve_programming(self) -> None:
        """Answer `0x44` requests in the background, the way a real panel does.

        A programming read is thirty-odd request/reply round trips, and driving those by hand from a
        test would say nothing about the pacing and the correlation that make the read work. So the
        fake panel answers for itself, from the synthetic memory in `FakePanel.programming`.
        """
        if self._programming_task is not None:
            return
        self._programming_task = asyncio.create_task(self._serve_programming())

    async def _serve_programming(self) -> None:
        from pyjfl import Cmd, FrameReader

        reader = FrameReader()
        with contextlib.suppress(Exception):
            while True:
                data = await self.reader.read(4096)
                if not data:
                    return
                for frame in reader.feed(data):
                    if frame.cmd == Cmd.READ_PROGRAMMING and len(frame.raw) == 8:
                        address = (frame.raw[4] << 8) | frame.raw[5]
                        await self.send(self.panel.programming(address, frame.raw[6]))
                    elif frame.cmd == Cmd.READ_WIRELESS and len(frame.raw) >= 6:
                        # `0x59` carries [per_page, page] and its reply is correlated by sequence,
                        # so the answer has to echo the sequence byte it was asked with.
                        await self.send(self.panel.wireless_inventory(frame.seq, frame.raw[5]))
                    elif frame.cmd == Cmd.READ_EVENTS and len(frame.raw) == 10:
                        # `0x48` carries [per_page, cursor(4)] and, like `0x59`, is correlated by
                        # sequence: the reply holds records and nothing that identifies the request.
                        cursor = int.from_bytes(frame.raw[5:9], "big")
                        await self.send(self.panel.event_buffer(frame.seq, cursor))

    async def close(self) -> None:
        """Hang up, the way a panel that loses power does."""
        if self._programming_task is not None:
            self._programming_task.cancel()
            self._programming_task = None
        self.writer.close()
        with contextlib.suppress(ConnectionError, OSError):
            await self.writer.wait_closed()


@pytest.fixture
def connect_panel(port: int) -> Generator[Any]:
    """Return a factory that opens a real socket to the listener as a given fake panel."""
    opened: list[PanelConnection] = []

    async def _connect(panel: FakePanel | None = None) -> PanelConnection:
        reader, writer = await asyncio.open_connection(LOOPBACK, port)
        connection = PanelConnection(reader, writer, panel or FakePanel())
        opened.append(connection)
        return connection

    yield _connect

    for connection in opened:
        if connection._programming_task is not None:
            connection._programming_task.cancel()
        connection.writer.close()
