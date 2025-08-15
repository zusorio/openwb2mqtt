"""OpenWB Switch Entity."""

from __future__ import annotations

import asyncio
import json
import logging

from homeassistant.components import mqtt
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import slugify

from .common import OpenWBBaseEntity, async_setup_switches
from .const import (
    DEVICETYPE,
    DOMAIN as INTEGRATION_DOMAIN,
    SWITCHES_PER_CHARGEPOINT,
    openwbSwitchEntityDescription,
    openwbDynamicSwitchEntityDescription,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Initialize the switch and the openWB device."""
    device_type = config_entry.data[DEVICETYPE]

    if device_type == "chargepoint":
        # Split the switches into regular and dynamic switches
        regular_switches = []
        dynamic_switches = []

        for description in SWITCHES_PER_CHARGEPOINT:
            if isinstance(description, openwbDynamicSwitchEntityDescription):
                dynamic_switches.append(description)
            else:
                regular_switches.append(description)

        # Special processing for regular chargepoint switches
        def process_chargepoint_switches(description, device_type, device_id, mqtt_root):
            # Process command topic
            if "_chargePointID_" in description.mqttTopicCommand:
                description.mqttTopicCommand = description.mqttTopicCommand.replace(
                    "_chargePointID_", str(device_id)
                )
            description.mqttTopicCommand = f"{mqtt_root}/{description.mqttTopicCommand}"

            # Process current value topic
            description.mqttTopicCurrentValue = f"{mqtt_root}/{device_type}/{device_id}/{description.mqttTopicCurrentValue}"

        # Set up regular switches
        await async_setup_switches(
            hass,
            config_entry,
            async_add_entities,
            regular_switches,
            "{mqtt_root}/{device_type}/{device_id}/{key}",  # This is a placeholder, actual topics are set in process_chargepoint_switches
            "Chargepoint",
            process_chargepoint_switches,
        )

        # Set up dynamic switches
        if dynamic_switches:
            mqtt_root = config_entry.data["mqttroot"]
            device_id = config_entry.data["DEVICEID"]
            device_friendly_name = f"Chargepoint {device_id}"

            # Create dynamic switches
            entities = []
            for description in dynamic_switches:
                entities.append(
                    openwbDynamicSwitch(
                        uniqueID=config_entry.unique_id,
                        description=description,
                        device_friendly_name=device_friendly_name,
                        mqtt_root=mqtt_root,
                        deviceID=device_id,
                    )
                )

            async_add_entities(entities)


class openwbSwitch(OpenWBBaseEntity, SwitchEntity):
    """Entity representing openWB switches."""

    entity_description: openwbSwitchEntityDescription

    def __init__(
        self,
        uniqueID: str,
        device_friendly_name: str,
        description: openwbSwitchEntityDescription,
        mqtt_root: str,
        deviceID: int | None = None,
    ) -> None:
        """Initialize the switch and the openWB device."""
        super().__init__(
            device_friendly_name=device_friendly_name,
            mqtt_root=mqtt_root,
        )
        # Initialize the switch entity
        self.entity_description = description
        self._attr_unique_id = slugify(f"{uniqueID}-{description.name}")
        self.entity_id = f"{SWITCH_DOMAIN}.{uniqueID}-{description.name}"
        self._attr_name = description.name

        self._attr_is_on = False
        self.deviceID = deviceID
        self.mqtt_root = mqtt_root

    async def async_added_to_hass(self):
        """Subscribe to MQTT events."""

        @callback
        def message_received(message):
            """Handle new MQTT messages."""
            try:
                # Convert string "true"/"false" to boolean
                if message.payload.lower() == "true":
                    self._attr_is_on = True
                elif message.payload.lower() == "false":
                    self._attr_is_on = False
                else:
                    # Try to parse as JSON boolean
                    payload = json.loads(message.payload)
                    self._attr_is_on = bool(payload)
                
                self.async_write_ha_state()
            except (json.JSONDecodeError, ValueError) as err:
                _LOGGER.error("Error parsing switch message: %s", err)

        # Subscribe to MQTT topic and connect callback message
        if self.entity_description.mqttTopicCurrentValue is not None:
            await mqtt.async_subscribe(
                self.hass,
                self.entity_description.mqttTopicCurrentValue,
                message_received,
                1,
            )
            _LOGGER.debug(
                "Subscribed to MQTT topic: %s",
                self.entity_description.mqttTopicCurrentValue,
            )

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the switch on."""
        success = self.publishToMQTT(True)
        if success:
            return
        _LOGGER.error("Error publishing MQTT message")

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the switch off."""
        success = self.publishToMQTT(False)
        if success:
            return
        _LOGGER.error("Error publishing MQTT message")

    def publishToMQTT(self, commandValueToPublish) -> bool:
        """Publish message to MQTT."""
        publish_mqtt_message = False
        topic = self.entity_description.mqttTopicCommand

        # Ensure topic has mqtt_root prefix
        if not topic.startswith(f"{self.mqtt_root}/"):
            topic = f"{self.mqtt_root}/{topic}"

        # Modify topic: Chargemode
        if "chargemode" in self.entity_description.key:
            chargeTemplateID = self.get_assigned_charge_profile(
                self.hass,
                INTEGRATION_DOMAIN,
            )
            if chargeTemplateID is not None:
                # Replace placeholders
                if "_chargeTemplateID_" in topic:
                    topic = topic.replace("_chargeTemplateID_", chargeTemplateID)

        _LOGGER.debug("MQTT topic: %s", topic)

        # Convert boolean to string for MQTT
        payload = str(commandValueToPublish).lower()
        _LOGGER.debug("MQTT payload: %s", payload)
        publish_mqtt_message = True

        if publish_mqtt_message:
            mqtt.publish(self.hass, topic, payload, 0, False)

        return publish_mqtt_message

    @callback
    def get_assigned_charge_profile(
        self, hass: HomeAssistant, domain: str
    ) -> str | None:
        """Get the charge profile that is currently assigned to this charge point."""
        # Regular lookup via entity registry
        ent_reg = er.async_get(hass)
        # sensor.openwb_openwb_chargepoint_4_lade_profil
        unique_id = slugify(f"{self.mqtt_root}_chargepoint_{self.deviceID}_lade_profil")
        charge_profile_id = ent_reg.async_get_entity_id(
            Platform.SENSOR,
            domain,
            unique_id,
        )
        if charge_profile_id is None:
            return None

        state = hass.states.get(charge_profile_id)
        if state is None:
            return None

        return state.state


class openwbDynamicSwitch(OpenWBBaseEntity, SwitchEntity):
    """Entity representing a switch with dynamic MQTT topic subscription."""

    entity_description: openwbDynamicSwitchEntityDescription

    def __init__(
        self,
        uniqueID: str,
        device_friendly_name: str,
        description: openwbDynamicSwitchEntityDescription,
        mqtt_root: str,
        deviceID: int | None = None,
    ) -> None:
        """Initialize the switch and the openWB device."""
        super().__init__(
            device_friendly_name=device_friendly_name,
            mqtt_root=mqtt_root,
        )
        # Initialize the entity
        self.entity_description = description
        self._attr_unique_id = slugify(f"{uniqueID}-{description.name}")
        self.entity_id = f"{SWITCH_DOMAIN}.{uniqueID}-{description.name}"
        self._attr_name = description.name

        self._attr_is_on = False
        self.deviceID = deviceID
        self.mqtt_root = mqtt_root
        self._charge_template_id = None
        self._unsubscribe_config = None
        self._unsubscribe_current_value = None

    async def async_added_to_hass(self):
        """Subscribe to MQTT events."""
        # First, subscribe to the connected vehicle config topic to get the charge template ID
        config_topic = (
            f"{self.mqtt_root}/chargepoint/{self.deviceID}/get/connected_vehicle/config"
        )

        @callback
        def config_message_received(message):
            """Handle new MQTT messages for the config topic."""
            try:
                payload = json.loads(message.payload)
                new_charge_template_id = payload.get("charge_template")

                if (
                    new_charge_template_id is not None
                    and new_charge_template_id != self._charge_template_id
                ):
                    _LOGGER.debug(
                        "Charge template ID changed from %s to %s",
                        self._charge_template_id,
                        new_charge_template_id,
                    )
                    self._charge_template_id = new_charge_template_id

                    # Update the subscription to the current value topic
                    asyncio.create_task(self._update_current_value_subscription())
            except (json.JSONDecodeError, ValueError) as err:
                _LOGGER.error("Error parsing config message: %s", err)

        self._unsubscribe_config = await mqtt.async_subscribe(
            self.hass,
            config_topic,
            config_message_received,
            1,
        )
        _LOGGER.debug("Subscribed to config MQTT topic: %s", config_topic)

    async def _update_current_value_subscription(self):
        """Update the subscription to the current value topic."""
        # Unsubscribe from the old topic if it exists
        if self._unsubscribe_current_value is not None:
            self._unsubscribe_current_value()
            self._unsubscribe_current_value = None

        if self._charge_template_id is None:
            _LOGGER.debug(
                "No charge template ID available, not subscribing to current value topic"
            )
            return

        # Format the current value topic with the charge template ID
        current_value_topic = (
            self.entity_description.mqttTopicCurrentValueTemplate.format(
                mqtt_root=self.mqtt_root,
                charge_template_id=self._charge_template_id,
            )
        )

        @callback
        def current_value_message_received(message):
            """Handle new MQTT messages for the current value topic."""
            try:
                # Use the value function from the entity description if available
                if self.entity_description.value_fn is not None:
                    extracted_value = self.entity_description.value_fn(message.payload)
                    if extracted_value is not None:
                        self._attr_is_on = bool(extracted_value)
                    else:
                        # Fallback to direct parsing if value_fn returns None
                        if message.payload.lower() == "true":
                            self._attr_is_on = True
                        elif message.payload.lower() == "false":
                            self._attr_is_on = False
                        else:
                            # Try to parse as JSON boolean
                            payload = json.loads(message.payload)
                            self._attr_is_on = bool(payload)
                else:
                    # Fallback to direct parsing if no value_fn is defined
                    if message.payload.lower() == "true":
                        self._attr_is_on = True
                    elif message.payload.lower() == "false":
                        self._attr_is_on = False
                    else:
                        # Try to parse as JSON boolean
                        payload = json.loads(message.payload)
                        self._attr_is_on = bool(payload)

                self.async_write_ha_state()
            except (json.JSONDecodeError, ValueError) as err:
                _LOGGER.error("Error processing current value message: %s", err)

        self._unsubscribe_current_value = await mqtt.async_subscribe(
            self.hass,
            current_value_topic,
            current_value_message_received,
            1,
        )
        _LOGGER.debug("Subscribed to current value MQTT topic: %s", current_value_topic)

    async def async_turn_on(self, **kwargs) -> None:
        """Turn the switch on."""
        success = self.publishToMQTT(True)
        if success:
            return
        _LOGGER.error("Error publishing MQTT message")

    async def async_turn_off(self, **kwargs) -> None:
        """Turn the switch off."""
        success = self.publishToMQTT(False)
        if success:
            return
        _LOGGER.error("Error publishing MQTT message")

    def publishToMQTT(self, commandValueToPublish) -> bool:
        """Publish message to MQTT."""
        if self._charge_template_id is None:
            _LOGGER.error("No charge template ID available, cannot publish command")
            return False

        # Format the command topic with the charge template ID
        topic = self.entity_description.mqttTopicCommandTemplate.format(
            mqtt_root=self.mqtt_root,
            charge_template_id=self._charge_template_id,
        )

        _LOGGER.debug("MQTT topic: %s", topic)

        # Convert boolean to string for MQTT
        payload = str(commandValueToPublish).lower()
        _LOGGER.debug("MQTT payload: %s", payload)

        mqtt.publish(self.hass, topic, payload, 0, False)
        return True

    async def async_will_remove_from_hass(self):
        """Unsubscribe from MQTT when entity is removed."""
        if self._unsubscribe_config is not None:
            self._unsubscribe_config()

        if self._unsubscribe_current_value is not None:
            self._unsubscribe_current_value()
