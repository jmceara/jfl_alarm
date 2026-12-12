"""The panel siren, driven the way the JFL mobile app drives it.

Author: Jonis Maurin Ceará <jmceara AT gmail.com>
Based on the code developed by Carlos Jose Fernandes,
available at https://github.com/fernac03/JFL_ACTIVE

**Turning it on is an audible panic.** No JFL command switches the siren directly. The app's
*Pânico audível* button sends `0x5E` with panic type `0x02`, the panel reports Contact ID `1123` and
sounds the siren; *parar sirene* sends `0x5F`. Both were recovered by decompiling the app
(`br.virtus.jfl.amiot`) — no ActiveNet version sends either. See `docs/protocol/commands.md`.

So the entity map's old objection to a `siren` entity ("we can only read it") no longer holds:
`turn_on` and `turn_off` are real commands. The state is `PanelStatus.siren_sounding`: an audible
panic in `PA_SIR` (the active-panic byte) or a partition/fence in alarm.

⚠️ Whoever monitors the panel receives a real panic event every time this is turned on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.components.siren import SirenEntity, SirenEntityDescription
from homeassistant.components.siren.const import SirenEntityFeature
from homeassistant.core import HomeAssistant
from pyjfl import PanicType

from .const import CONF_SERIAL, SUBENTRY_TYPE_PANEL
from .entity import JflEntity

if TYPE_CHECKING:
    from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

    from . import JflConfigEntry
    from .coordinator import JflPanelCoordinator

PARALLEL_UPDATES = 1

SIREN = SirenEntityDescription(key="panic_siren", translation_key="panic_siren")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: JflConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one siren per configured panel."""
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TYPE_PANEL:
            continue
        coordinator = entry.runtime_data.coordinators[str(subentry.data[CONF_SERIAL])]
        async_add_entities([JflSiren(coordinator)], config_subentry_id=subentry.subentry_id)


class JflSiren(JflEntity, SirenEntity):
    """On = audible panic (`0x5E 02`), off = stop the siren (`0x5F`), state = actually sounding."""

    entity_description = SIREN
    _attr_supported_features = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF

    def __init__(self, coordinator: JflPanelCoordinator) -> None:
        """Create the siren for this panel."""
        super().__init__(coordinator, SIREN.key)

    @property
    def is_on(self) -> bool | None:
        """Whether the siren is actually sounding — `PanelStatus.siren_sounding`.

        Not simply `PA_SIR != 0`: that byte is the active *panic*, and a silent panic (panic,
        medical, fire) sets it without sounding anything. The author saw the siren entity read
        "on" during those on 2026-12-12; the capture shows why (`0x11`/`0x13`/`0x14` vs `0x02`).
        """
        status = self.snapshot.status
        return status.siren_sounding if status else None

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Which panic is running, if any, so an automation can tell fire from medical."""
        status = self.snapshot.status
        panic = status.active_panic if status else None
        return {"active_panic": panic.name.lower() if panic else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send an audible panic. The panel reports it as Contact ID `1123`."""
        await self.coordinator.async_panic(PanicType.AUDIBLE)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send *parar sirene*."""
        await self.coordinator.async_stop_panic()
