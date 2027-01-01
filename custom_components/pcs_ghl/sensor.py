"""Sensor platform for the GHL integration."""
# pyright: reportMissingImports=false

from __future__ import annotations

from .functions import GHLIdentityMixin, device_identifier, device_info, UNIT_PERCENTAGE

from datetime import datetime, timezone
import math

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SENSOR_TYPES,
    CONF_SENSOR_UNITS,
    DOMAIN,
    SENSOR_TYPE_AIR_TEMPERATURE,
    SENSOR_TYPE_CONDUCTIVITY_FRESHWATER,
    SENSOR_TYPE_CONDUCTIVITY_SEAWATER,
    SENSOR_TYPE_HIDDEN,
    SENSOR_TYPE_HUMIDITY,
    SENSOR_TYPE_OXYGEN,
    SENSOR_TYPE_PH,
    SENSOR_TYPE_REDOX,
    SENSOR_TYPE_TEMPERATURE,
    SENSOR_TYPE_UNKNOWN,
    SENSOR_TYPE_VOLTAGE,
    SENSOR_UNIT_KG_L,
    SENSOR_UNIT_MS,
    SENSOR_UNIT_PSU,
    ATTR_GHL_FEATURE_TYPE,
    ATTR_GHL_RESOURCE_TYPE,
    IONDIRECTOR_PARAMETER_KEYS,
)
from .coordinator import (
    GHLDescriptionNameMixin,
    GHLDataUpdateCoordinator,
    doser_capacity_key,
    doser_filllevel_key,
    flowsensor_flow_key,
    illumination_brightness_key,
    illumination_masterbrightness_key,
    iondirector_actvalue_key,
    khdirector_actvalue_key,
    last_update_key,
    mitras_heatsink_temperature_key,
    switchchannel_current_key,
    connection_status_key,
    system_serialnumber_key,
    system_unixtime_key,
)
from .discovery import GHLDiscoveredResource



async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up GHL sensor entities from a config entry."""

    entry_data = hass.data[DOMAIN][entry.entry_id]

    coordinator: GHLDataUpdateCoordinator = entry_data["coordinator"]
    resources: list[GHLDiscoveredResource] = entry_data["resources"]

    sensor_types = entry.options.get(
        CONF_SENSOR_TYPES,
        {},
    )

    sensor_units = entry.options.get(
        CONF_SENSOR_UNITS,
        {},
    )

    entity_registry = er.async_get(hass)

    entities: list[SensorEntity] = []

    for resource in resources:
        if resource.resource == "SENSOR":
            if resource.index is None:
                if resource.features.get("ACTVALUE", False):
                    entities.append(
                        GHLMitrasHeatsinkTemperatureSensor(
                            coordinator=coordinator,
                            entry=entry,
                        )
                    )

                continue

            sensor_key = str(resource.index)

            sensor_type = sensor_types.get(
                sensor_key,
                SENSOR_TYPE_UNKNOWN,
            )

            actvalue_unique_id = (
                f"{device_identifier(entry)}_sensor_"
                f"{resource.index}_actvalue"
            )


            if sensor_type == SENSOR_TYPE_HIDDEN:
                entity_id = entity_registry.async_get_entity_id(
                    "sensor",
                    DOMAIN,
                    actvalue_unique_id,
                )

                if entity_id is not None:
                    entity_registry.async_remove(entity_id)

                continue

            sensor_unit = sensor_units.get(
                sensor_key,
                SENSOR_UNIT_MS,
            )

            if resource.features.get("ACTVALUE", False):
                entities.append(
                    GHLSensor(
                        coordinator=coordinator,
                        entry=entry,
                        resource=resource,
                        sensor_type=sensor_type,
                        sensor_unit=sensor_unit,
                    )
                )


            continue

        if resource.resource == "KHDIRECTOR":
            if resource.features.get("ACTVALUE", False):
                entities.append(
                    GHLKHDirectorValueSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )


            continue

        if resource.resource == "IONDIRECTOR":
            if resource.index is None:
                continue

            if resource.index not in IONDIRECTOR_PARAMETER_KEYS:
                continue

            parameter_key = IONDIRECTOR_PARAMETER_KEYS[
                resource.index
            ]

            if resource.features.get("ACTVALUE", False):
                entities.append(
                    GHLIONDirectorValueSensor(
                        coordinator=coordinator,
                        entry=entry,
                        resource=resource,
                        parameter_key=parameter_key,
                    )
                )


            continue

        if resource.resource == "SWITCHCHANNEL":
            if resource.index is None:
                continue

            entities.append(
                GHLSwitchChannelCurrentSensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            continue

        if resource.resource == "DOSER":
            if resource.index is None:
                continue

            entities.append(
                GHLDoserFillLevelSensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            entities.append(
                GHLDoserFillLevelPercentageSensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            entities.append(
                GHLDoserCapacitySensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            continue

        if resource.resource == "FLOWSENSOR":
            if resource.index is None:
                continue

            entities.append(
                GHLFlowSensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            continue

        if resource.resource == "ILLUMINATION":
            if resource.index is None:
                if resource.features.get(
                    "MASTERBRIGHTNESS",
                    False,
                ):
                    entities.append(
                        GHLIlluminationMasterBrightnessSensor(
                            coordinator=coordinator,
                            entry=entry,
                        )
                    )

                continue

            if not resource.features.get(
                "ACTBRIGHTNESS",
                False,
            ):
                continue

            entities.append(
                GHLIlluminationBrightnessSensor(
                    coordinator=coordinator,
                    entry=entry,
                    resource=resource,
                )
            )

            continue

        if resource.resource == "SYSTEM":
            if resource.features.get("SERIALNUMBER", False):
                entities.append(
                    GHLConnectionStatusSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )

                entities.append(
                    GHLSystemSerialNumberSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )

            if resource.features.get("FIRMWARE", False):
                entities.append(
                    GHLFirmwareCheckRemainingSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )

            if resource.features.get("UNIXTIME", False):
                entities.append(
                    GHLSystemTimeSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )

                entities.append(
                    GHLSystemTimeAbsoluteSensor(
                        coordinator=coordinator,
                        entry=entry,
                    )
                )

    entities.append(
        GHLLastUpdateSensor(
            coordinator=coordinator,
            entry=entry,
        )
    )

    entities.append(
        GHLLastUpdateDurationSensor(
            coordinator=coordinator,
            entry=entry,
        )
    )

    entities.append(
        GHLDescriptionUpdatesRemainingSensor(
            coordinator=coordinator,
            entry=entry,
        )
    )

    entities.append(
        GHLCurveUpdatesRemainingSensor(
            coordinator=coordinator,
            entry=entry,
        )
    )

    async_add_entities(entities)


class GHLMitrasHeatsinkTemperatureSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the Mitras heatsink temperature."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "sensor",
        ATTR_GHL_FEATURE_TYPE: "value",
    }

    _attr_has_entity_name = True
    _attr_translation_key = "mitras_heatsink_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the Mitras heatsink temperature sensor."""

        super().__init__(coordinator)

        self._attr_unique_id = (
            f"{device_identifier(entry)}_mitras_heatsink_temperature"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the cached Mitras heatsink temperature."""

        return self.coordinator.data.get(
            mitras_heatsink_temperature_key(),
        )

    @property
    def available(self) -> bool:
        """Return whether the sensor is available."""

        key = mitras_heatsink_temperature_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL sensor."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "sensor",
        ATTR_GHL_FEATURE_TYPE: "value",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('sensor', None)

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
        sensor_type: str,
        sensor_unit: str,
    ) -> None:
        """Initialize the GHL sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource
        self._sensor_type = sensor_type
        self._sensor_unit = sensor_unit
        self._sensor_configured = str(resource.index) in entry.options.get(
            CONF_SENSOR_TYPES, {},
        )

        self._attr_unique_id = (
            f"{device_identifier(entry)}_sensor_{resource.index}_actvalue"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_name = resource.description

        else:
            self._attr_translation_key = "sensor"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

        self._configure_sensor_type()

    @property
    def native_value(self):
        """Return the cached GHL sensor value."""

        if not self._sensor_configured:
            return None

        return self.coordinator.data.get(
            self._resource.index,
        )

    @property
    def available(self) -> bool:
        """Return whether the sensor is available."""

        return (
            super().available
            and self._resource.index in self.coordinator.data
            and self.coordinator.data[self._resource.index] is not None
        )

    def _configure_sensor_type(self) -> None:
        """Configure device class, state class and unit."""

        self._attr_device_class = None
        self._attr_native_unit_of_measurement = None
        self._attr_state_class = None
        self._attr_icon = None

        if self._sensor_type == SENSOR_TYPE_UNKNOWN:
            return

        self._attr_state_class = SensorStateClass.MEASUREMENT

        if self._sensor_type in (
            SENSOR_TYPE_TEMPERATURE,
            SENSOR_TYPE_AIR_TEMPERATURE,
        ):
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            return

        if self._sensor_type == SENSOR_TYPE_PH:
            self._attr_device_class = SensorDeviceClass.PH
            return

        if self._sensor_type == SENSOR_TYPE_REDOX:
            self._attr_native_unit_of_measurement = (
                UnitOfElectricPotential.MILLIVOLT
            )
            self._attr_icon = "mdi:water-opacity"
            return

        if self._sensor_type == SENSOR_TYPE_CONDUCTIVITY_FRESHWATER:
            self._attr_native_unit_of_measurement = "µS"
            self._attr_icon = "mdi:water-sync"
            return

        if self._sensor_type == SENSOR_TYPE_CONDUCTIVITY_SEAWATER:
            self._attr_icon = "mdi:water-sync"

            if self._sensor_unit == SENSOR_UNIT_PSU:
                self._attr_native_unit_of_measurement = "PSU"
                return

            if self._sensor_unit == SENSOR_UNIT_KG_L:
                self._attr_native_unit_of_measurement = "kg/l"
                return

            self._attr_native_unit_of_measurement = "mS"
            return

        if self._sensor_type == SENSOR_TYPE_OXYGEN:
            self._attr_native_unit_of_measurement = "mg/l"
            self._attr_icon = "mdi:molecule-co2"
            return

        if self._sensor_type == SENSOR_TYPE_HUMIDITY:
            self._attr_device_class = SensorDeviceClass.HUMIDITY
            self._attr_native_unit_of_measurement = UNIT_PERCENTAGE
            return

        if self._sensor_type == SENSOR_TYPE_VOLTAGE:
            self._attr_device_class = SensorDeviceClass.VOLTAGE
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
            return




class GHLKHDirectorValueSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the GHL KH Director value."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "sensor",
        ATTR_GHL_FEATURE_TYPE: "value",
    }

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "°dKH"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the GHL KH Director value sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_khdirector_actvalue"
        )

        self._attr_device_info = device_info(entry)

        self._attr_translation_key = "khdirector_value"

    @property
    def native_value(self):
        """Return the cached KH Director value."""

        return self.coordinator.data.get(
            khdirector_actvalue_key()
        )

    @property
    def available(self) -> bool:
        """Return whether the KH Director value is available."""

        key = khdirector_actvalue_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )




class GHLIONDirectorValueSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL ION Director value."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "sensor",
        ATTR_GHL_FEATURE_TYPE: "value",
    }

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = "mg/l"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
        parameter_key: str,
    ) -> None:
        """Initialize the GHL ION Director value sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource
        self._parameter_key = parameter_key

        self._attr_unique_id = (
            f"{device_identifier(entry)}_iondirector_"
            f"{resource.index}_actvalue"
        )

        self._attr_device_info = device_info(entry)

        self._attr_translation_key = (
            f"iondirector_{parameter_key}_value"
        )

    @property
    def native_value(self):
        """Return the cached ION Director value."""

        return self.coordinator.data.get(
            iondirector_actvalue_key(
                self._resource.index
            )
        )

    @property
    def available(self) -> bool:
        """Return whether the ION Director value is available."""

        key = iondirector_actvalue_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )




class GHLSwitchChannelCurrentSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL switch channel current."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "switch_channel",
        ATTR_GHL_FEATURE_TYPE: "electric_current",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('switchchannel_current', 'switchchannel_current_named')

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:lightning-bolt"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL switch channel current sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_switchchannel_"
            f"{resource.index}_actcurrent"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_translation_key = (
                "switchchannel_current_named"
            )

            self._attr_translation_placeholders = {
                "name": resource.description,
            }

        else:
            self._attr_translation_key = (
                "switchchannel_current"
            )

            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the cached current value."""

        return self.coordinator.data.get(
            switchchannel_current_key(
                self._resource.index
            )
        )

    @property
    def available(self) -> bool:
        """Return whether the current value is available."""

        key = switchchannel_current_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLDoserFillLevelSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL dosing pump fill level."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "doser",
        ATTR_GHL_FEATURE_TYPE: "fill_level",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('doser_filllevel_default', 'doser_filllevel')

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL dosing pump fill level sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_doser_"
            f"{resource.index}_filllevel"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_translation_key = "doser_filllevel"
            self._attr_translation_placeholders = {
                "name": resource.description,
            }

        else:
            self._attr_translation_key = "doser_filllevel_default"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the cached fill level."""

        return self.coordinator.data.get(
            doser_filllevel_key(
                self._resource.index
            )
        )

    @property
    def available(self) -> bool:
        """Return whether the fill level is available."""

        key = doser_filllevel_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLDoserFillLevelPercentageSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL dosing pump fill level."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "doser",
        ATTR_GHL_FEATURE_TYPE: "fill_level_%",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('doser_filllevel_percentage_default', 'doser_filllevel_percentage')

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UNIT_PERCENTAGE
    _attr_suggested_display_precision = 0

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL dosing pump fill level sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_doser_"
            f"{resource.index}_filllevel_percentage"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_translation_key = "doser_filllevel_percentage"
            self._attr_translation_placeholders = {
                "name": resource.description,
            }

        else:
            self._attr_translation_key = "doser_filllevel_percentage_default"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the fill level as a percentage of the cached capacity."""

        filllevel = self.coordinator.data.get(
            doser_filllevel_key(self._resource.index)
        )
        capacity = self.coordinator.data.get(
            doser_capacity_key(self._resource.index)
        )
        if (
            not isinstance(filllevel, (int, float))
            or not isinstance(capacity, (int, float))
            or not math.isfinite(filllevel)
            or not math.isfinite(capacity)
            or filllevel < 0
            or capacity <= 0
        ):
            return None
        return filllevel / capacity * 100

    @property
    def available(self) -> bool:
        """Return whether both source values allow a percentage calculation."""

        return super().available and self.native_value is not None


class GHLDoserCapacitySensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL dosing pump capacity."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "doser",
        ATTR_GHL_FEATURE_TYPE: "capacity",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('doser_capacity_default', 'doser_capacity')

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.VOLUME
    _attr_native_unit_of_measurement = UnitOfVolume.MILLILITERS

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL dosing pump capacity."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_doser_"
            f"{resource.index}_capacity"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_translation_key = "doser_capacity"
            self._attr_translation_placeholders = {
                "name": resource.description,
            }

        else:
            self._attr_translation_key = "doser_capacity_default"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the cached capacity."""

        return self.coordinator.data.get(
            doser_capacity_key(
                self._resource.index
            )
        )

    @property
    def available(self) -> bool:
        """Return whether the capacity is available."""

        key = doser_capacity_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLFlowSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL flow sensor."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "flow_sensor",
        ATTR_GHL_FEATURE_TYPE: "value",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('flowsensor_flow_default', 'flowsensor_flow')

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.VOLUME_FLOW_RATE
    _attr_native_unit_of_measurement = UnitOfVolumeFlowRate.LITERS_PER_HOUR
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL flow sensor."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_flowsensor_"
            f"{resource.index}_actflow"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_translation_key = "flowsensor_flow"
            self._attr_translation_placeholders = {
                "name": resource.description,
            }

        else:
            self._attr_translation_key = "flowsensor_flow_default"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the cached flow value."""

        return self.coordinator.data.get(
            flowsensor_flow_key(
                self._resource.index
            )
        )

    @property
    def available(self) -> bool:
        """Return whether the flow value is available."""

        key = flowsensor_flow_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLIlluminationMasterBrightnessSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the GHL illumination master brightness."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "illumination",
        ATTR_GHL_FEATURE_TYPE: "master_brightness",
    }

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UNIT_PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:brightness-percent"
    _attr_translation_key = "illumination_masterbrightness"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the GHL illumination master brightness."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_illumination_masterbrightness"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the cached illumination master brightness."""

        return self.coordinator.data.get(
            illumination_masterbrightness_key()
        )

    @property
    def available(self) -> bool:
        """Return whether illumination master brightness is available."""

        key = illumination_masterbrightness_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLIlluminationBrightnessSensor(GHLIdentityMixin, 
    GHLDescriptionNameMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of a GHL illumination channel."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "illumination",
        ATTR_GHL_FEATURE_TYPE: "channel_brightness",
    }

    _description_platform = 'sensor'
    _description_name_keys = ('illumination', None)

    _attr_has_entity_name = True
    _attr_native_unit_of_measurement = UNIT_PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_icon = "mdi:brightness-5"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
        resource: GHLDiscoveredResource,
    ) -> None:
        """Initialize the GHL illumination channel."""

        super().__init__(coordinator)

        self._entry = entry
        self._resource = resource

        self._attr_unique_id = (
            f"{device_identifier(entry)}_illumination_"
            f"{resource.index}_actbrightness"
        )

        self._attr_device_info = device_info(entry)

        if resource.description is not None:
            self._attr_name = resource.description

        else:
            self._attr_translation_key = "illumination"
            self._attr_translation_placeholders = {
                "index": str(resource.index + 1),
            }

    @property
    def native_value(self):
        """Return the cached illumination brightness."""

        return self.coordinator.data.get(
            illumination_brightness_key(
                self._resource.index
            )
        )

    @property
    def extra_state_attributes(self):
        """Return the cached illumination curve."""

        return {
            **self._attr_extra_state_attributes,
            "point_count": self._resource.data.get(
                "point_count",
                0,
            ),
            "curve": self._resource.data.get(
                "curve",
                [],
            ),
        }

    @property
    def available(self) -> bool:
        """Return whether illumination brightness is available."""

        key = illumination_brightness_key(
            self._resource.index
        )

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLConnectionStatusSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the GHL connection status."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "connection_status"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["ok", "no_connection"]

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the GHL connection status sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_connection_status"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the connection status from the serial number query."""

        return self.coordinator.data.get(
            connection_status_key()
        )


class GHLSystemSerialNumberSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the GHL system serial number."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "system",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "system_serialnumber"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the GHL system serial number sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_system_serialnumber"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the cached GHL serial number."""

        return self.coordinator.data.get(
            system_serialnumber_key()
        )

    @property
    def available(self) -> bool:
        """Return whether the serial number is available."""

        key = system_serialnumber_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
        )


class GHLSystemTimeSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the GHL system time."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "system",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "system_time"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the GHL system time sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_system_unixtime"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the cached GHL system time."""

        value = self.coordinator.data.get(
            system_unixtime_key()
        )

        if value is None:
            return None

        try:
            return datetime.fromtimestamp(
                float(value),
                tz=timezone.utc,
            )

        except (TypeError, ValueError, OverflowError):
            return None

    @property
    def available(self) -> bool:
        """Return whether the system time is available."""

        key = system_unixtime_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
            and self.native_value is not None
        )


class GHLSystemTimeAbsoluteSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the absolute GHL system time."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "system",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "system_time_absolute"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the absolute GHL system time sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_system_unixtime_absolute"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the absolute GHL system time as localized text."""

        value = self.coordinator.data.get(
            system_unixtime_key()
        )

        if value is None:
            return None

        try:
            utc_value = datetime.fromtimestamp(
                float(value),
                tz=timezone.utc,
            )

        except (TypeError, ValueError, OverflowError):
            return None

        local_value = dt_util.as_local(utc_value)

        language = (
            self.coordinator.hass.config.language or ""
        ).lower()

        country = (
            self.coordinator.hass.config.country or ""
        ).upper()

        if language.startswith("de"):
            return local_value.strftime(
                "%d.%m.%Y %H:%M:%S"
            )

        if language.startswith("fr"):
            return local_value.strftime(
                "%d/%m/%Y %H:%M:%S"
            )

        if language.startswith("es"):
            return local_value.strftime(
                "%d/%m/%Y %H:%M:%S"
            )

        if language.startswith("en"):
            if country == "US":
                return local_value.strftime(
                    "%m/%d/%Y %I:%M:%S %p"
                )

            return local_value.strftime(
                "%d/%m/%Y %H:%M:%S"
            )

        return local_value.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

    @property
    def available(self) -> bool:
        """Return whether the absolute system time is available."""

        key = system_unixtime_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
            and self.native_value is not None
        )


class GHLLastUpdateSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Representation of the last successful GHL update."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "last_update"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the last successful GHL update sensor."""

        super().__init__(coordinator)

        self._entry = entry

        self._attr_unique_id = (
            f"{device_identifier(entry)}_last_update"
        )

        self._attr_device_info = device_info(entry)

    @property
    def native_value(self):
        """Return the last successful GHL update time."""

        value = self.coordinator.data.get(
            last_update_key()
        )

        if value is None:
            return None

        try:
            return datetime.fromtimestamp(
                float(value),
                tz=timezone.utc,
            )

        except (TypeError, ValueError, OverflowError):
            return None

    @property
    def available(self) -> bool:
        """Return whether the last update time is available."""

        key = last_update_key()

        return (
            super().available
            and key in self.coordinator.data
            and self.coordinator.data[key] is not None
            and self.native_value is not None
        )

class GHLDescriptionUpdatesRemainingSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Show the polling cycles remaining until the next description check."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "description_updates_remaining"
    _attr_icon = "mdi:counter"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the description polling diagnostic."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{device_identifier(entry)}_description_updates_remaining"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the current countdown without additional device queries."""
        return self.coordinator.description_updates_remaining


class GHLCurveUpdatesRemainingSensor(GHLIdentityMixin, 
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Show the polling cycles remaining until the next curve check."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "curve_updates_remaining"
    _attr_icon = "mdi:counter"

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the curve polling diagnostic."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{device_identifier(entry)}_curve_updates_remaining"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the current countdown without additional device queries."""
        return self.coordinator.curve_updates_remaining


class GHLFirmwareCheckRemainingSensor(GHLIdentityMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Show the minutes remaining until the next online firmware check."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "firmware_check_remaining"
    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the firmware check diagnostic."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{device_identifier(entry)}_firmware_check_remaining"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> int:
        """Return the current countdown without additional queries."""
        return self.coordinator.firmware_check_minutes_remaining


class GHLLastUpdateDurationSensor(GHLIdentityMixin,
    CoordinatorEntity[GHLDataUpdateCoordinator],
    SensorEntity,
):
    """Show the duration of the last completed GHL update."""

    _attr_extra_state_attributes = {
        ATTR_GHL_RESOURCE_TYPE: "diagnostic",
        ATTR_GHL_FEATURE_TYPE: "info",
    }

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_translation_key = "last_update_duration"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 3

    def __init__(
        self,
        coordinator: GHLDataUpdateCoordinator,
        entry: ConfigEntry,
    ) -> None:
        """Initialize the update duration sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{device_identifier(entry)}_last_update_duration"
        self._attr_device_info = device_info(entry)

    @property
    def native_value(self) -> float | None:
        """Return the duration of the last completed update in seconds."""
        return self.coordinator.data.get("last_update_duration")
