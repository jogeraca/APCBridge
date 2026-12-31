#!/usr/bin/env python3

import jsonpickle
from APCAPI import APCAPI, Device
import logging
import argparse
import time
import socket
import threading
import paho.mqtt.client as mqtt
import json

BRIDGE_AVAILABILITY_TOPIC = "apcbridge/status"

# Home Assistant add-on log levels -> Python logging levels
LOG_LEVELS = {
    "trace": logging.DEBUG,
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "notice": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "fatal": logging.CRITICAL,
}

def get_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0)
    try:
        s.connect(('10.255.255.255', 1))
        IP = s.getsockname()[0]
    except Exception:
        logging.error("Failed to get local IP address, set it manually with --bind.")
        IP = None
    finally:
        s.close()
    return IP

class MqttBridge:
    """Connects the local APC API to Home Assistant through MQTT discovery."""

    def __init__(self, api: APCAPI, client: mqtt.Client):
        self.api = api
        self.client = client

        api.on_device_update = self.on_device_update
        api.on_device_availability = self.on_device_availability
        client.on_connect = self.on_connect
        client.on_message = self.on_message
        # The broker publishes this for us if the bridge dies.
        client.will_set(BRIDGE_AVAILABILITY_TOPIC, "offline", retain=True)

    @staticmethod
    def switch_topic(device: Device, name, suffix):
        return f"homeassistant/switch/{device.dsn}-{name}/{suffix}"

    @staticmethod
    def availability_topic(device: Device):
        return f"apcbridge/{device.dsn}/availability"

    def on_connect(self, client: mqtt.Client, userdata, flags, reason_code, properties):
        if getattr(reason_code, "is_failure", False):
            logging.error(f"Connection to MQTT server refused: {reason_code}")
            return
        logging.info(f"Connected to MQTT server with result code {reason_code}")

        client.publish(BRIDGE_AVAILABILITY_TOPIC, "online", retain=True)

        for device in self.api.devices:
            if device.online is not None:
                self.on_device_availability(device, device.online)

            for name in device.switch_property_names():
                property = device.get_property(name).property
                mqtt_config = {
                    "device": {
                        "connections": [["ip", device.lan_ip]],
                        "manufacturer": "APC",
                        "model": "SurgeArrest",
                        "serial_number": device.dsn,
                        "name": device.name,
                    },
                    "name": property["display_name"],
                    "device_class": "outlet",
                    "payload_on": "on",
                    "payload_off": "off",
                    "command_topic": self.switch_topic(device, name, "set"),
                    "state_topic": self.switch_topic(device, name, "status"),
                    "availability": [
                        {"topic": BRIDGE_AVAILABILITY_TOPIC},
                        {"topic": self.availability_topic(device)},
                    ],
                    "availability_mode": "all",
                    "unique_id": f"{device.dsn}-{name}",
                }

                client.publish(self.switch_topic(device, name, "config"), payload=json.dumps(mqtt_config), retain=True)
                client.subscribe(self.switch_topic(device, name, "set"))

    def on_message(self, client: mqtt.Client, userdata, msg):
        try:
            self.handle_command(msg.topic, msg.payload)
        except Exception:
            logging.exception(f"Failed to handle MQTT message on {msg.topic}")

    def handle_command(self, topic, payload):
        parts = topic.split('/')
        if len(parts) != 4 or parts[3] != "set":
            logging.warning(f"MQTT: ignoring message on unexpected topic {topic}")
            return

        dsn, _, name = parts[2].partition('-')
        device = self.api.get_device_by_sn(dsn)
        if device is None:
            logging.warning(f"MQTT: ignoring command for unknown device {dsn}")
            return
        if name not in device.switch_property_names():
            logging.warning(f"MQTT: ignoring command for unknown property {name} of {dsn}")
            return

        state = payload.decode('utf-8', errors='replace').strip().lower()
        if state not in ("on", "off"):
            logging.warning(f"MQTT: ignoring invalid payload {payload!r} on {topic}")
            return

        # Only queues the command, so the status below reaches Home Assistant without waiting for the device.
        device.set_property(name, 1 if state == "on" else 0)
        self.client.publish(self.switch_topic(device, name, "status"), state, retain=True)
        logging.info(f"MQTT: {dsn} {name} -> {state}")

    def on_device_update(self, device: Device, update: dict):
        """The device reported a value, by itself or because we asked for its state."""
        data = update.get("data") if isinstance(update, dict) else None
        if not isinstance(data, dict) or "value" not in data:
            logging.debug(f"Ignoring device update without a value: {update}")
            return
        name = data.get("name")
        if name not in device.switch_property_names():
            logging.debug(f"Ignoring device update for {name}")
            return

        state = 'on' if data["value"] in (1, True, "1") else 'off'
        self.client.publish(self.switch_topic(device, name, "status"), payload=state, retain=True)
        logging.info(f"Device {device.dsn} reports {name} is {state}")

    def on_device_availability(self, device: Device, online: bool):
        self.client.publish(self.availability_topic(device), "online" if online else "offline", retain=True)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    IP = get_ip()

    try:
        with open("config.json", "r") as f:
            config = json.load(f)
    except FileNotFoundError:
        raise Exception("Config file not found! Run login.py first.")

    parser = argparse.ArgumentParser()

    if IP is None:
        parser.add_argument("--bind", dest='bind', help="IP to run the API server on", type=str, required=True)
    else:
        parser.add_argument("--bind", dest='bind', help="IP to run the API server on", type=str, default=IP)

    parser.add_argument("--port", dest='port', help="Port to run the API server on", type=int, default=10275, required=False)

    mqtt_required = True if "mqtt" not in config else False
    parser.add_argument("--mqtt-ip", dest='mqtt_ip', help="IP of the MQTT server to connect to.", type=str, default=config.get('mqtt', {}).get('ip'), required=mqtt_required)
    parser.add_argument("--mqtt-port", dest='mqtt_port', help="Port of the MQTT server to connect to.", type=int, default=config.get('mqtt', {}).get('port', 1883), required=False)
    parser.add_argument("--mqtt-user", dest='mqtt_user', help="Username for MQTT server authentication.", type=str, default=config.get('mqtt', {}).get('user'), required=False)
    parser.add_argument("--mqtt-pass", dest='mqtt_pass', help="Password for MQTT server authentication.", type=str, default=config.get('mqtt', {}).get('pass'), required=False)
    parser.add_argument("--log-level", dest='log_level', help="Log verbosity.", type=str, choices=list(LOG_LEVELS), default="info", required=False)
    parser.add_argument("--no-state-sync", dest='sync_state', help="Do not ask the device for its real state.", action='store_false')

    args = parser.parse_args()

    logging.getLogger().setLevel(LOG_LEVELS[args.log_level])

    if mqtt_required:
        config["mqtt"] = {
            'ip': args.mqtt_ip,
            'port': args.mqtt_port,
            'user': args.mqtt_user,
            'pass': args.mqtt_pass,
        }
        with open("config.json", "w") as f:
            f.write(jsonpickle.encode(config, indent=4, unpicklable=False))

    api = APCAPI(args.bind, args.port, sync_state=args.sync_state)

    while api.server is None:
        time.sleep(0.25)

    mqttc = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    bridge = MqttBridge(api, mqttc)

    if args.mqtt_user and args.mqtt_pass:
        mqttc.username_pw_set(args.mqtt_user, args.mqtt_pass)

    for device in api.devices:
        threading.Thread(target=device.ping_forever).start()

    # connect_async + retry_first_connection keep retrying if the broker is not up yet,
    # and reconnect by themselves if it goes away later.
    mqttc.reconnect_delay_set(min_delay=1, max_delay=60)
    mqttc.connect_async(args.mqtt_ip, args.mqtt_port)
    logging.info(f"Connecting to MQTT server at {args.mqtt_ip}:{args.mqtt_port}")
    mqttc.loop_forever(retry_first_connection=True)
