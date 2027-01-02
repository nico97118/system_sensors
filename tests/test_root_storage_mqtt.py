"""Test MQTT publishing with simulated samples and no broker connection."""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, call, patch

import yaml

SRC = Path(__file__).resolve().parents[1] / "src"
sys.path.insert(0, str(SRC))


# Only substitute the OS identity. psutil needs real /proc files on Linux.
def _open_for_import(file, *args, **kwargs):
    if file in ("/etc/os-release", "/app/host/os-release"):
        return io.StringIO('ID=debian\nNAME=Linux\n')
    return io.open(file, *args, **kwargs)


with patch("builtins.open", _open_for_import):
    import system_sensors as app


class StorageMQTTTest(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.client.publish.return_value.rc = app.mqtt.MQTT_ERR_SUCCESS
        self.display = app.sensors["display"]
        self.config = {"sensors": {"disk_use": True, "power_status": True}}
        # End the registry with a binary sensor to catch state topic regressions.
        sensors = {
            "disk_use": dict(app.sensors["disk_use"], function=lambda: 17.5),
            "power_status": dict(app.sensors["power_status"], function=lambda: "OFF"),
        }
        globals_patch = patch.multiple(
            app, sensors=sensors, settings=self.config, discovered_storage=set(),
            mqttClient=self.client, devicename="pi", deviceNameDisplay="Pi",
            poll_interval=60, ha_status="homeassistant",
            deviceManufacturer="Test", deviceModel="Pi 4", isDockerized=False, create=True,
        )
        self.addCleanup(globals_patch.stop)
        globals_patch.start()
        collect = patch.object(app, "read_root_storage")
        self.addCleanup(collect.stop)
        self.collect = collect.start()

    def messages(self):
        return [call.kwargs for call in self.client.publish.call_args_list if "topic" in call.kwargs]

    def discoveries(self):
        return {msg["topic"]: json.loads(msg["payload"]) for msg in self.messages()
                if msg["topic"].endswith("/config") and msg["payload"]}

    def state(self):
        msg = self.messages()[-1]
        self.assertEqual(msg["topic"], "system-sensors/sensor/pi/state")
        self.assertEqual(msg["qos"], 1)
        self.assertFalse(msg["retain"])
        return json.loads(msg["payload"])

    def test_discovery_once_per_successful_connection(self):
        app.discovered_storage.add("root_read_only")
        for code in (0, 3, 0):
            self.client.reset_mock()
            app.on_connect(self.client, None, {}, code)
            if code:
                self.client.publish.assert_not_called()
                continue
            self.assertEqual(len(self.messages()), 3)
            self.assertIn("homeassistant/binary_sensor/pi/root_read_only/config", self.discoveries())
            self.assertEqual(self.client.publish.call_args_list.count(
                call("system-sensors/sensor/pi/availability", "online", retain=True)), 1)
            self.client.subscribe.assert_any_call("homeassistant/status")

    def test_retained_status_does_not_duplicate_discovery(self):
        app.on_message(self.client, None, Mock(payload=b"online", retain=True))
        self.client.publish.assert_not_called()
        app.on_message(self.client, None, Mock(payload=b"online", retain=False))
        self.assertEqual(len(self.discoveries()), 2)

    @patch("system_sensors.time.sleep")
    def test_initial_network_retries_and_paho_backoff(self, sleep):
        self.client.connect.side_effect = [ConnectionRefusedError(), OSError(), 0]
        self.client.is_connected.side_effect = [False, True]
        self.client.loop.return_value = app.mqtt.MQTT_ERR_SUCCESS
        with self.assertLogs(level="WARNING"):
            app.connect_mqtt(self.client, "broker", 1883)
        self.client.loop.assert_called_once_with(timeout=1)
        self.client.reconnect_delay_set.assert_called_once_with(min_delay=1, max_delay=10)
        self.assertEqual(self.client.connect.call_args_list, [call("broker", 1883)] * 3)
        self.assertEqual(sleep.call_args_list, [call(10), call(10)])
        self.client.publish.assert_not_called()

    def test_example_config_and_defaults_are_opt_in(self):
        example = yaml.safe_load((SRC / "settings_example.yaml").read_text())
        self.assertIs(example["sensors"]["root_storage"], False)
        defaults = app.set_defaults({"mqtt": {}, "timezone": "UTC"})
        self.assertFalse(defaults["sensors"].get("root_storage"))
        self.assertTrue(defaults["sensors"]["disk_use"])

    def test_storage_only_and_missing_readings_still_publish_json(self):
        self.config["sensors"].update(disk_use=False, power_status=False, root_storage=True)
        self.collect.side_effect = [{"root_read_only": "ON"}, {}]
        app.update_sensors()
        self.assertEqual(self.state(), {"root_read_only": "ON"})
        self.assertEqual(list(self.discoveries()), ["homeassistant/binary_sensor/pi/root_read_only/config"])
        app.update_sensors()
        self.assertEqual(self.state(), {})

    def test_existing_configuration_and_explicit_opt_out(self):
        for option in ({}, {"root_storage": False}):
            with self.subTest(option=option):
                self.client.reset_mock()
                app.settings = app.set_defaults({"mqtt": {}, "timezone": "UTC", "sensors": option})
                app.send_config_message(self.client)
                app.update_sensors()
                self.assertEqual(self.state(), {"disk_use": "17.5", "power_status": "OFF"})
                configs = self.discoveries()
                self.assertEqual(set(configs), {
                    "homeassistant/sensor/pi/disk_use/config",
                    "homeassistant/binary_sensor/pi/power_status/config",
                })
                for config in configs.values():
                    self.assertEqual(config["state_topic"], "system-sensors/sensor/pi/state")
                    self.assertEqual(config["availability_topic"], "system-sensors/sensor/pi/availability")
                self.assertEqual(configs["homeassistant/sensor/pi/disk_use/config"]["unique_id"],
                                 "pi_sensor_disk_use")
                self.collect.assert_not_called()

    def test_discovery_uses_supported_metrics_and_preserves_types(self):
        self.config["sensors"]["root_storage"] = True
        self.collect.return_value = {
            "root_read_only": "OFF", "root_ext4_errors": 0, "root_ext4_last_error": None,
            "root_ext4_writes": 678, "root_sd_crc_errors": 2, "root_sd_timeouts": 3,
        }
        app.send_config_message(self.client)
        app.update_sensors()
        self.collect.assert_called_once_with()
        state = self.state()
        self.assertEqual(state["disk_use"], "17.5")
        self.assertEqual({k: state[k] for k in self.collect.return_value}, self.collect.return_value)
        configs = self.discoveries()
        self.assertEqual(len(configs), 8)
        for key in self.collect.return_value:
            domain = "binary_sensor" if key == "root_read_only" else "sensor"
            config = configs[f"homeassistant/{domain}/pi/{key}/config"]
            self.assertEqual(config["device"], configs["homeassistant/sensor/pi/disk_use/config"]["device"])
            self.assertEqual(config["unique_id"], f"pi_{domain}_{key}")
            self.assertEqual(config["default_entity_id"], f"{domain}.pi_{domain}_{key}")
            self.assertEqual(config["state_topic"], "system-sensors/sensor/pi/state")
            self.assertEqual(config["availability_mode"], "all")
            host, metric = config["availability"]
            self.assertEqual(host["topic"], "system-sensors/sensor/pi/availability")
            self.assertEqual(metric["topic"], config["state_topic"])
            self.assertIn(key, metric["value_template"])
        self.assertEqual(configs["homeassistant/binary_sensor/pi/root_read_only/config"]["device_class"],
                         "problem")
        self.assertEqual(configs["homeassistant/sensor/pi/root_ext4_last_error/config"]["device_class"],
                         "timestamp")
        self.assertEqual(configs["homeassistant/sensor/pi/root_ext4_writes/config"]["unit_of_measurement"],
                         "KiB")
        self.assertTrue(all(m["retain"] for m in self.messages() if m["topic"].endswith("/config")))

    def test_loss_and_recovery_of_one_counter(self):
        self.config["sensors"]["root_storage"] = True
        self.collect.side_effect = [
            {"root_read_only": "OFF"},
            {"root_read_only": "OFF", "root_ext4_errors": 1},
            {"root_read_only": "ON"},
            {"root_read_only": "ON", "root_ext4_errors": 0},
        ]
        for count in (None, 1, None, 0):
            app.update_sensors()
            state = self.state()
            if count is None:
                self.assertNotIn("root_ext4_errors", state)
            else:
                self.assertEqual(state["root_ext4_errors"], count)
            self.assertEqual(state["disk_use"], "17.5")
        self.assertEqual(self.collect.call_count, 4)
        self.assertEqual(len([m for m in self.messages() if m["retain"]]), 2)
        self.client.reset_mock()
        app.send_config_message(self.client)
        self.assertEqual(len(self.discoveries()), 4)

    def test_expiry_tracks_the_poll_interval_only_for_storage(self):
        for interval, expiry in ((60, 180), (15, 45), (2.5, 8)):
            with self.subTest(interval=interval):
                self.client.reset_mock()
                app.discovered_storage.clear()
                app.settings = app.set_defaults({
                    "mqtt": {}, "timezone": "UTC", "update_interval": interval,
                    "sensors": {"root_storage": True},
                })
                self.collect.return_value = {"root_read_only": "OFF", "root_ext4_errors": 0}
                app.send_config_message(self.client)
                app.update_sensors()
                configs = self.discoveries()
                self.assertEqual(len(configs), 4)
                for topic, config in configs.items():
                    if "/root_" in topic:
                        self.assertEqual(config["expire_after"], expiry)
                    else:
                        self.assertNotIn("expire_after", config)
                self.assertFalse(self.messages()[-1]["retain"])

    def test_shutdown_signal_during_initial_sample_is_not_retried(self):
        job = app.Job(app.dt.timedelta(seconds=60), Mock(side_effect=app.ProgramKilled))
        with self.assertRaises(app.ProgramKilled):
            job.run_once()

    def test_polling_recovers_after_a_failed_sample(self):
        self.config["sensors"]["root_storage"] = True
        self.collect.return_value = {"root_read_only": "ON"}
        reading = Mock(side_effect=[OSError("I/O error"), 18.5])
        app.sensors["disk_use"]["function"] = reading
        job = app.Job(app.dt.timedelta(seconds=60), app.update_sensors)
        # Drive two ticks synchronously, then request shutdown.
        job.stopped.wait = Mock(side_effect=[False, False, True])
        with self.assertLogs(level="ERROR"):
            job.run()
        self.assertEqual(reading.call_count, 2)
        self.collect.assert_called_once_with()
        self.assertEqual(self.state()["root_read_only"], "ON")
        self.assertEqual(self.state()["disk_use"], "18.5")
        self.assertEqual(len([m for m in self.messages() if not m["retain"]]), 1)

    def test_rejected_discovery_is_retried_without_republishing_other_entities(self):
        self.config["sensors"]["root_storage"] = True
        self.collect.return_value = {"root_read_only": "OFF", "root_ext4_errors": 0}
        rejected = "homeassistant/binary_sensor/pi/root_read_only/config"

        def publish(topic, **kwargs):
            rc = app.mqtt.MQTT_ERR_QUEUE_SIZE if topic == rejected else app.mqtt.MQTT_ERR_SUCCESS
            return Mock(rc=rc)

        self.client.publish.side_effect = publish
        with self.assertLogs(level="WARNING"):
            app.update_sensors()
        self.assertEqual(self.state()["disk_use"], "17.5")
        self.assertNotIn("root_read_only", app.discovered_storage)
        self.assertIn("root_ext4_errors", app.discovered_storage)
        self.client.publish.side_effect = None
        self.client.reset_mock()
        app.update_sensors()
        self.assertEqual(list(self.discoveries()), [rejected])
        self.assertTrue(self.messages()[0]["retain"])
        self.assertEqual(self.messages()[0]["qos"], 1)
        self.client.reset_mock()
        app.update_sensors()
        self.assertFalse(self.discoveries())

    def test_rejected_rediscovery_on_ha_birth_is_retried_next_poll(self):
        self.config["sensors"]["root_storage"] = True
        self.collect.return_value = {"root_ext4_errors": 0}
        app.update_sensors()
        self.client.publish.return_value.rc = app.mqtt.MQTT_ERR_QUEUE_SIZE
        with self.assertLogs(level="WARNING"):
            app.on_message(self.client, None, Mock(payload=b"online", retain=False))
        self.client.reset_mock()
        self.client.publish.return_value.rc = app.mqtt.MQTT_ERR_SUCCESS
        app.update_sensors()
        self.assertEqual(list(self.discoveries()), ["homeassistant/sensor/pi/root_ext4_errors/config"])

    def test_container_does_not_report_its_own_root(self):
        self.config["sensors"]["root_storage"] = True
        with patch.object(app, "isDockerized", True):
            app.update_sensors()
        self.collect.assert_not_called()
        self.assertFalse(self.discoveries())
        self.assertEqual(self.state()["disk_use"], "17.5")

    def test_disabled_display_ignores_both_commands(self):
        self.config["sensors"]["display"] = False
        with patch("subprocess.check_output") as command:
            for payload in (b"display_on", b"display_off"):
                app.on_message(self.client, None, Mock(payload=payload))
            command.assert_not_called()
        self.client.publish.assert_not_called()

    def test_display_failures_do_not_interrupt_mqtt_or_the_next_sample(self):
        self.config["sensors"]["display"] = True
        app.sensors["display"] = self.display
        errors = (PermissionError(), subprocess.CalledProcessError(255, "vcgencmd"))
        for payload, error in zip((b"display_on", b"display_off"), errors):
            with self.subTest(payload=payload), patch("subprocess.check_output", side_effect=error) as command:
                self.client.reset_mock()
                with self.assertLogs(level="WARNING"):
                    app.on_message(self.client, None, Mock(payload=payload))
                command.assert_called_once()
                self.client.publish.assert_not_called()
                with patch.dict(app.OS_DATA, ID="raspbian"), self.assertLogs(level="WARNING"):
                    app.update_sensors()
                self.assertEqual(self.state()["disk_use"], "17.5")
                self.assertEqual(self.state()["display"], "Unknown")

    def test_enabled_display_refreshes_state_after_each_command(self):
        self.config["sensors"]["display"] = True
        app.sensors["display"] = self.display
        for payload, power in ((b"display_on", "1"), (b"display_off", "0")):
            with self.subTest(payload=payload), patch.dict(app.OS_DATA, ID="raspbian"):
                self.client.reset_mock()
                reply = f"display_power={power}\n".encode()
                with patch("subprocess.check_output", side_effect=[b"", reply]) as command:
                    app.on_message(self.client, None, Mock(payload=payload))
                self.assertEqual(command.call_args_list, [
                    call([app.vcgencmd, "display_power", power]),
                    call([app.vcgencmd, "display_power"]),
                ])
                self.assertEqual(self.state()["display"], power)

    def test_external_drive_and_display_keep_their_discovery_and_state(self):
        self.config["sensors"]["display"] = True
        app.sensors["display"] = dict(self.display, function=lambda: "1")
        app.sensors["disk_use_usb"] = dict(app.sensors["disk_use"], function=lambda: 22)
        with patch.object(app, "external_drives", ["disk_use_usb"]):
            app.send_config_message(self.client)
            app.update_sensors()
        display = self.discoveries()["homeassistant/switch/pi/display/config"]
        self.assertEqual(display["command_topic"], "system-sensors/sensor/pi/command")
        self.assertEqual(display["state_on"], "1")
        self.assertEqual(self.state()["disk_use_usb"], "22")
        self.assertEqual(self.state()["display"], "1")


if __name__ == "__main__":
    unittest.main()
