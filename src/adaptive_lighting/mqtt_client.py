"""MQTT kliens újracsatlakozással."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any

import paho.mqtt.client as mqtt
from paho.mqtt.enums import CallbackAPIVersion

from .config import MqttConfig

LOGGER = logging.getLogger(__name__)
MessageHandler = Callable[[str, bytes], None]


class MqttClient:
    def __init__(self, config: MqttConfig, client_id: str) -> None:
        self._config = config
        self._client = mqtt.Client(
            callback_api_version=CallbackAPIVersion.VERSION2,
            client_id=client_id,
            protocol=mqtt.MQTTv311,
        )
        if config.username and config.password:
            self._client.username_pw_set(config.username, config.password)
        self._client.enable_logger(LOGGER)
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._subscriptions: dict[str, tuple[int, MessageHandler]] = {}
        self._connected = threading.Event()

    def connect(self, timeout_s: float = 10.0) -> None:
        self._client.connect_async(
            self._config.host,
            self._config.port,
            keepalive=self._config.keepalive_s,
        )
        self._client.loop_start()
        if not self._connected.wait(timeout_s):
            self._client.loop_stop()
            raise TimeoutError(
                f"Nem sikerült kapcsolódni az MQTT brokerhez: "
                f"{self._config.host}:{self._config.port}"
            )

    def close(self) -> None:
        if self._connected.is_set():
            self._client.disconnect()
        self._client.loop_stop()
        self._connected.clear()

    def subscribe(self, topic: str, handler: MessageHandler, qos: int = 1) -> None:
        self._subscriptions[topic] = (qos, handler)
        if self._connected.is_set():
            result, _ = self._client.subscribe(topic, qos=qos)
            if result != mqtt.MQTT_ERR_SUCCESS:
                raise RuntimeError(f"Sikertelen MQTT-feliratkozás: {topic}, kód={result}")

    def publish_json(
        self,
        topic: str,
        payload: dict[str, Any],
        *,
        qos: int = 1,
        retain: bool = False,
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        info = self._client.publish(topic, body, qos=qos, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"Sikertelen MQTT-publikálás: {topic}, kód={info.rc}")

    def topic(self, suffix: str) -> str:
        return f"{self._config.base_topic}/{suffix.lstrip('/')}"

    def _on_connect(
        self,
        client: mqtt.Client,
        _userdata: Any,
        _flags: Any,
        reason_code: Any,
        _properties: Any,
    ) -> None:
        if reason_code.is_failure:
            LOGGER.error("Az MQTT broker elutasította a kapcsolatot: %s", reason_code)
            return
        LOGGER.info("MQTT-kapcsolat létrejött: %s:%d", self._config.host, self._config.port)
        self._connected.set()
        for topic, (qos, _handler) in self._subscriptions.items():
            client.subscribe(topic, qos=qos)

    def _on_disconnect(
        self,
        _client: mqtt.Client,
        _userdata: Any,
        _disconnect_flags: Any,
        reason_code: Any,
        _properties: Any,
    ) -> None:
        self._connected.clear()
        if reason_code.is_failure:
            LOGGER.warning("Váratlan MQTT-kapcsolatbontás: %s", reason_code)

    def _on_message(self, _client: mqtt.Client, _userdata: Any, message: mqtt.MQTTMessage) -> None:
        for pattern, (_qos, handler) in self._subscriptions.items():
            if mqtt.topic_matches_sub(pattern, message.topic):
                try:
                    handler(message.topic, bytes(message.payload))
                except Exception:
                    LOGGER.exception("Hiba az MQTT-üzenet feldolgozásakor: %s", message.topic)
                return
        LOGGER.debug("Nincs kezelő a következő topichoz: %s", message.topic)
