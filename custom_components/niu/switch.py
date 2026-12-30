"""Remote ignition switch for NIU scooters."""

import asyncio
import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import NiuAuthError, NiuConnectionError, NiuRateLimitError
from .const import CONF_SCOOTER_ID, DEFAULT_SCOOTER_ID, DOMAIN, REGIONS
from .coordinator import NiuDataCoordinator

_LOGGER = logging.getLogger(__name__)
IGNITION_CONFIRMATION_POLL_DELAYS = (2, 5, 10, 20, 35, 60)


async def async_setup_entry(
    hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the remote ignition switch for a domestic scooter."""
    coordinator: NiuDataCoordinator = config_entry.runtime_data.coordinator
    if coordinator.region == "cn" and coordinator.sn:
        scooter_id = config_entry.data.get(CONF_SCOOTER_ID, DEFAULT_SCOOTER_ID)
        async_add_entities([NiuIgnitionSwitch(coordinator, coordinator.sn, scooter_id)])


class NiuIgnitionSwitch(CoordinatorEntity[NiuDataCoordinator], SwitchEntity):
    """Control ACC and display the state reported by the scooter."""

    _attr_has_entity_name = True
    _attr_translation_key = "ignition"
    _attr_icon = "mdi:power"

    def __init__(self, coordinator: NiuDataCoordinator, sn: str, scooter_id: int) -> None:
        super().__init__(coordinator)
        self._sn = sn
        self._confirmation_task: asyncio.Task[None] | None = None
        self._command_generation = 0
        self._removed = False
        self._attr_unique_id = f"{sn}_ignition"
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

    @property
    def is_on(self) -> bool | None:
        value = self.coordinator.get_motor_data("isAccOn")
        if not isinstance(value, (bool, int, str)):
            return None
        if value in (1, "1"):
            return True
        if value in (0, "0"):
            return False
        return None

    async def async_turn_on(self, **kwargs) -> None:
        await self._async_set_ignition(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._async_set_ignition(False)

    async def _async_set_ignition(self, ignition: bool) -> None:
        self._command_generation += 1
        generation = self._command_generation
        self._cancel_confirmation()
        try:
            await self.coordinator.async_set_ignition(self._sn, ignition)
        except (NiuAuthError, NiuConnectionError) as err:
            raise HomeAssistantError(f"远程开关机请求失败：{err}") from err
        if not self._removed and generation == self._command_generation:
            self._confirmation_task = self.hass.async_create_task(
                self._async_confirm_ignition(ignition, asyncio.get_running_loop().time()),
                "NIU ignition confirmation",
            )

    def _cancel_confirmation(self) -> asyncio.Task[None] | None:
        task = self._confirmation_task
        if task is not None and not task.done() and not task.cancelling():
            task.cancel()
        return task

    async def async_will_remove_from_hass(self) -> None:
        """Cancel confirmation and let any in-flight read release the session."""
        self._removed = True
        if task := self._cancel_confirmation():
            await asyncio.gather(task, return_exceptions=True)
        self._confirmation_task = None
        await super().async_will_remove_from_hass()

    async def _async_confirm_ignition(self, ignition: bool, started: float) -> None:
        """Check the reported ACC state on a bounded post-command schedule."""
        loop = asyncio.get_running_loop()
        for delay in IGNITION_CONFIRMATION_POLL_DELAYS:
            remaining = started + delay - loop.time()
            if remaining <= 0:
                continue
            await asyncio.sleep(remaining)
            try:
                if not await self.coordinator.async_refresh_motor(self._sn):
                    return
            except (NiuAuthError, NiuRateLimitError):
                _LOGGER.debug("NIU 开关机确认提前停止：认证失败或服务端限流")
                return
            except NiuConnectionError:
                continue
            if self.is_on is ignition:
                return
        _LOGGER.debug("NIU 开关机确认超时")
