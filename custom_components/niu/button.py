"""Seat compartment release button for NIU scooters."""

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import NiuAuthError, NiuConnectionError
from .const import CONF_SCOOTER_ID, DEFAULT_SCOOTER_ID, DOMAIN, REGIONS
from .coordinator import NiuDataCoordinator


async def async_setup_entry(
    hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the seat compartment release for a domestic scooter."""
    coordinator: NiuDataCoordinator = config_entry.runtime_data.coordinator
    if coordinator.region == "cn" and coordinator.sn:
        scooter_id = config_entry.data.get(CONF_SCOOTER_ID, DEFAULT_SCOOTER_ID)
        async_add_entities([NiuCushionButton(coordinator, coordinator.sn, scooter_id)])


class NiuCushionButton(CoordinatorEntity[NiuDataCoordinator], ButtonEntity):
    """Release the seat compartment with a single command."""

    _attr_has_entity_name = True
    _attr_translation_key = "cushion_lock"
    _attr_icon = "mdi:archive-arrow-up"

    def __init__(self, coordinator: NiuDataCoordinator, sn: str, scooter_id: int) -> None:
        super().__init__(coordinator)
        self._sn = sn
        self._attr_unique_id = f"{sn}_cushion_lock"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"niu_scooter_{scooter_id}_{sn}")},
            name=f"NIU Scooter {scooter_id}",
            manufacturer="NIU",
            model="Electric Scooter",
            configuration_url=REGIONS[coordinator.region]["account_base_url"],
        )

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.sn == self._sn

    async def async_press(self) -> None:
        """Submit the release request."""
        try:
            await self.coordinator.async_open_cushion(self._sn)
        except (NiuAuthError, NiuConnectionError) as err:
            raise HomeAssistantError(f"开启箱盖请求失败：{err}") from err
