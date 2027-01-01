"""Firmware update information for GHL devices."""
# pyright: reportMissingImports=false

from __future__ import annotations

from homeassistant.components.update import UpdateDeviceClass, UpdateEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import ATTR_GHL_FEATURE_TYPE, ATTR_GHL_RESOURCE_TYPE, DOMAIN
from .coordinator import GHLDataUpdateCoordinator, system_firmware_key
from .functions import GHLIdentityMixin, device_identifier, device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Replace the old firmware sensor with a read-only update entity."""
    entry_data = hass.data[DOMAIN][entry.entry_id]
    if not any(
        resource.resource == "SYSTEM"
        and resource.features.get("FIRMWARE", False)
        for resource in entry_data["resources"]
    ):
        return

    registry = er.async_get(hass)
    old_entity_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{device_identifier(entry)}_system_firmware"
    )
    if old_entity_id is not None:
        registry.async_remove(old_entity_id)

    async_add_entities([
        GHLSystemFirmwareUpdate(entry_data["coordinator"], entry)
    ])


class GHLSystemFirmwareUpdate(
    GHLIdentityMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    UpdateEntity,
):
    """Report device firmware versions without offering installation."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_translation_key = "system_firmware"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{device_identifier(entry)}_system_firmware"
        self._attr_device_info = device_info(entry)

    @property
    def installed_version(self) -> str | None:
        """Return the installed device firmware."""
        return self.coordinator.data.get(system_firmware_key())

    @property
    def latest_version(self) -> str | None:
        """Return the latest eligible online device firmware."""
        return self.coordinator.data.get("system_firmware_latest")

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Return the modification time of the latest firmware file."""
        return {
            ATTR_GHL_RESOURCE_TYPE: "system",
            ATTR_GHL_FEATURE_TYPE: "info",
            "firmware_last_modified": self.coordinator.data.get(
                "system_firmware_last_modified"
            ),
        }
