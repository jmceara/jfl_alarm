"""The panel siren, driven the way the JFL mobile app drives it.

Author: Jonis Maurin Ceará <jmceara AT gmail.com>
Based on the code developed by Carlos Jose Fernandes,
available at https://github.com/fernac03/JFL_ACTIVE

**Turning it on is an audible panic.** No JFL command switches the siren directly. The app's
*Pânico audível* button sends `0x5E` with panic type `0x02`, the panel reports Contact ID `1123` and
sounds the siren; *parar sirene* sends `0x5F`. Both were recovered by decompiling the app
(`br.virtus.jfl.amiot`) — no ActiveNet version sends either. See `docs/protocol/commands.md`.

So the entity map's old objection to a `siren` entity ("we can only read it") no longer holds:
`turn_on` and `turn_off` are real commands, and the state is `PA_SIR`, the status byte that was
already proven to follow the siren on hardware (`docs/protocol/observed-frames.md`).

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
    """On = audible panic (`0x5E 02`), off = stop the siren (`0x5F`), state = `PA_SIR`."""

    entity_description = SIREN
    _attr_supported_features = SirenEntityFeature.TURN_ON | SirenEntityFeature.TURN_OFF

    def __init__(self, coordinator: JflPanelCoordinator) -> None:
        """Create the siren for this panel."""
        super().__init__(coordinator, SIREN.key)

    @property
    def is_on(self) -> bool | None:
        """Whether the siren is sounding, from `PA_SIR` (status offset 120)."""
        status = self.snapshot.status
        return bool(status.siren) if status else None

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send an audible panic. The panel reports it as Contact ID `1123`."""
        await self.coordinator.async_panic(PanicType.AUDIBLE)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send *parar sirene*."""
        await self.coordinator.async_stop_panic()
