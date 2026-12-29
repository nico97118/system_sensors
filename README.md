# RPI System sensors

[![GitHub Release][releases-shield]][releases]
[![License][license-shield]](LICENSE.md)

![Project Maintenance][maintenance-shield]
[![GitHub Activity][commits-shield]][commits]

[![Community Forum][forum-shield]][forum]

I’ve created a simple python script that runs every 60 seconds and sends several system data over MQTT. It uses the MQTT Discovery for Home Assistant so you don’t need to configure anything in Home Assistant if you have discovery enabled for MQTT

It currently logs the following data:

- CPU usage
- CPU temperature
- CPU Clock Speed
- Fan Speed
- Disk usage
- Root filesystem and SD diagnostics (optional)
- Memory usage
- Power status of the RPI
- Last boot
- Last message received timestamp
- Swap usage
- Wifi signal strength
- Wifi connected SSID
- Amount of upgrades pending
- Disk usage of external drives
- Hostname
- Host local IP
- Host OS distro and version
- CPU Load (1min, 5min and 15min)
- Network Download & Upload throughput

# System Requirements

You need to have at least **python 3.6** installed to use System Sensors.

# Installation:

1. Clone this repo >> git clone https://github.com/Sennevds/system_sensors.git
2. `cd system_sensors`
3. `sudo apt-get install python3-dev`
4. `sudo apt-get install python3-apt`
5. `pip3 install -r requirements.txt`
6. Edit settings_example.yaml in "~/system_sensors/src" to reflect your setup and save as settings.yaml:

| Value                           | Required | Default | Description                                                                                                                                     |
| ------------------------------- | -------- | ------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| mqtt                            | true     | \       | Details of the MQTT broker                                                                                                                      |
| mqtt:hostname                   | true     | \       | Hostname of the MQTT broker                                                                                                                     |
| mqtt:port                       | false    | 1883    | Port of the MQTT broker                                                                                                                         |
| mqtt:user                       | false    | \       | The userlogin( if defined) for the MQTT broker                                                                                                  |
| mqtt:password                   | false    | \       | the password ( if defined) for the MQTT broker                                                                                                  |
| tls                             | false    | \       | Details of TLS settings broker                                                                                                  |
| tls:ca_certs                    | false    | \       | TLS settings ( if defined) for the MQTT broker                                                                                                  |
| tls:certfile                    | false    | \       | TLS settings ( if defined) for the MQTT broker                                                                                                  |
| tls:keyfile                     | false    | \       | TLS settings ( if defined) for the MQTT broker                                                                                                  |
| client_id                       | true     | \       | client id to connect to the MQTT broker                                                                                                         |
| ha_status                       | false    | hass    | Status topic for homeassistant, defaults to _hass_ if not set                                                                                      |
| timezone                        | true     | \       | Your local timezone (you can find the list of timezones here: [time zones](https://gist.github.com/heyalexej/8bf688fd67d7199be4a1682b3eec7568)) |
| power_integer_state(Deprecated) | false    | false   | Deprecated                                                                                                                                      |
| update_interval                 | false    | 60      | The update interval to send new values to the MQTT broker                                                                                       |
| sensors                         | false    | \       | Enable/disable individual sensors. Built-in sensors default to true unless noted below.                                                          |
| sensors:root_storage            | false    | false   | [Monitor the Linux root filesystem](#root-storage) and its SD controller when available.                                                         |

7. `python3 src/system_sensors.py src/settings.yaml`
8. (optional) create a service to autostart the script at boot, copy  the content of the `example_system_sensors.service` file into the editor:
   1. `sudo systemctl edit --force --full system_sensors`
   2. edit the path to your script path and settings.yaml. Also make sure you replace pi in "User=pi" with the account from which this script will be run. This is typically 'pi' on default raspbian system.
   3. `sudo systemctl daemon-reload`
   4. `sudo systemctl enable --now system_sensors.service`
   5. `sudo systemctl status system_sensors.service`
   
## Root storage

On a Linux host, add `root_storage: true` to the existing `sensors` section of
`src/settings.yaml` and restart System Sensors. The option is off by default.

```yaml
sensors:
  disk_use: true
  root_storage: true
```

The service checks the device number of `/` against the block device in
`/sys/dev/block` on each poll. If the link is missing or the numbers differ,
it skips all root metrics, including the read-only flag. This prevents a
read-only overlay from triggering a host alert. Run the collector directly on
the host. The supplied Docker image and containers identified by `/.dockerenv`
or `/run/.containerenv` skip these checks.

Home Assistant discovers each supported entity on the existing host device.
The JSON keys on `system-sensors/sensor/<devicename>/state` are:

| Key | What it measures |
| --- | --- |
| `root_read_only` | Problem sensor. `ON` when `/` is mounted read-only, `OFF` when mounted read-write. |
| `root_ext4_errors` | Errors recorded by ext4 on the root filesystem. |
| `root_ext4_last_error` | UTC timestamp of the last ext4 error. A kernel timestamp of zero means no recorded error (JSON `null`, shown as unknown). |
| `root_ext4_writes` | Cumulative KiB written to this ext4 filesystem. Track daily changes in Home Assistant. |
| `root_sd_crc_errors` | Command and data CRC errors on the SD host controller. |
| `root_sd_timeouts` | SD host command and data timeouts, including request and controller timeouts when reported. |

A read-only transition on a normally writable root deserves immediate attention.
For counters, check the initial reading and alert on increases. SD host counters
can reset on reboot. A new CRC error or timeout can indicate a communication
problem. These readings cannot estimate remaining flash life or detect every
I/O error logged by the kernel.

- ext4 readings depend on the files in `/sys/fs/ext4/<partition>/`. Other
  filesystems still report the root mount's read-only flag.
- SD readings require a directly attached SD card, a matching MMC host and
  readable `/sys/kernel/debug/mmcN/err_stats`. Many kernels restrict debugfs
  to root. Leave it restricted if the service lacks access. USB readers and
  eMMC do not expose these SD entities through this collector.
- An unreadable metric is omitted from the sample. Its Home Assistant entity
  becomes unavailable until it can be read again. Discovery messages are
  retained, so an entity discovered earlier can remain unavailable after
  disabling the option or changing hardware.
- If sampling fails, the service logs the error and retries at the next poll.
  Home Assistant marks the storage entities unavailable after three update
  intervals without a state message (180 seconds at the default interval),
  even if MQTT stays connected. Existing sensors keep their availability settings.
- If the MQTT client rejects a storage discovery message, the collector retries
  it the next time it can read that metric.

### Testing root storage

Run the tests from the repository root with the project dependencies installed:

```sh
python3 -m unittest discover -s tests -v
```

The tests use simulated kernel files and a mock MQTT client.

# Docker
## Preparations
Before running this application in a docker container you'll need to add the following to the crontab
```
@reboot <git clone location>/src/bin/ip_pipe.sh
```
This little script will create a pipe and fetch the Host OS IP address and put it in the pipe.  
The container will have the pipe mounted in\
`/tmp/system_sensor_pipe:/app/host/system_sensor_pipe:ro`\
so it can read the ip. This is required since docker container can't and *shouldn't* access the host OS.

## Start Container
Running in docker container is very symplistic:
```
docker-compose up -d
```

# Home Assistant configuration:

## Configuration:

The only config you need in Home Assistant is the following:

```yaml
mqtt:
  discovery: true
  discovery_prefix: homeassistant
```

## Lovelace UI example:

Use the following custom plugins for lovelace:

- vertical-stack-in-card
- mini-graph-card

Note that due to the fact that the `bar-card` has finally been removed from HACS with HA 2025.6.3 due to it was long time unmaintained, the config has been updated with a replacement based on the idea of [replacing former bar card config](https://community.home-assistant.io/t/home-assistant-card-replacing-former-bar-card-config/743050/11).

Config:

```yaml
type: custom:vertical-stack-in-card
title: RPi HA System Monitor
cards:
  - type: horizontal-stack
    cards:
      - type: custom:mini-graph-card
        entities:
          - sensor.rpi_ha_cpu_usage
        name: CPU
        line_color: "#2980b9"
        line_width: 2
        hours_to_show: 24
      - type: custom:mini-graph-card
        entities:
          - sensor.rpi_ha_temperature
        name: Temp
        line_color: "#783f04"
        line_width: 2
        hours_to_show: 24
  - type: entities
    entities:
      - entity: sensor.rpi_ha_disk_use
        name: HDD
        card_mod:
          style: |
            hui-generic-entity-row {
            border-radius: 10px;
            background:
              {% set perc = states(config.entity)|float(0) %}
              {% set rest = 100 - perc %}
              {% if perc >= 59 %} {% set bar = '255,0,0' %}
              {% elif perc >= 44 %} {% set bar = '128,0 0' %}
              {% elif perc >= 24 %} {% set bar = '255,165,0' %}
              {% elif perc >= 9 %} {% set bar = '0,100,0' %}
              {% else %} {% set bar = '0,128,0' %}
              {% endif %}
              /*linear-gradient(to left,ivory {{rest}}%, {{bar}} {{perc}}%);*/
              linear-gradient(to right, rgb({{bar}},0.9) 0%, rgb({{bar}},0.6) {{perc}}%,
                                        rgba({{bar}},0.3){{perc}}%, rgba({{bar}},0.1) 100%);
            }
  - type: entities
    entities:
      - entity: sensor.rpi_ha_memory_use
        name: RAM
        card_mod:
          style: |
            hui-generic-entity-row {
            border-radius: 10px;
            background:
              {% set perc = states(config.entity)|float(0) %}
              {% set rest = 100 - perc %}
              {% if perc >= 59 %} {% set bar = '255,0,0' %}
              {% elif perc >= 44 %} {% set bar = '128,0 0' %}
              {% elif perc >= 24 %} {% set bar = '255,165,0' %}
              {% elif perc >= 9 %} {% set bar = '0,100,0' %}
              {% else %} {% set bar = '0,128,0' %}
              {% endif %}
              /*linear-gradient(to left,ivory {{rest}}%, {{bar}} {{perc}}%);*/
              linear-gradient(to right, rgb({{bar}},0.9) 0%, rgb({{bar}},0.6) {{perc}}%,
                                        rgba({{bar}},0.3){{perc}}%, rgba({{bar}},0.1) 100%);
            }
  - type: entities
    entities:
      - sensor.rpi_ha_last_boot
      - binary_sensor.rpi_ha_under_voltage_2
```

Note: you need to change the friendly name for entities like last boot in the _entity settings_, the card  prints the default entity string if no friendly name was defined.

Example:

![alt text](images/example.png?raw=true "Example")

[commits-shield]: https://img.shields.io/github/commit-activity/y/Sennevds/system_sensors?style=for-the-badge
[commits]: https://github.com/sennevds/system_sensors/commits/master
[forum-shield]: https://img.shields.io/badge/community-forum-brightgreen.svg?style=for-the-badge
[forum]: https://community.home-assistant.io/t/remote-rpi-system-monitor/129274
[license-shield]: https://img.shields.io/github/license/sennevds/system_sensors.svg?style=for-the-badge
[maintenance-shield]: https://img.shields.io/maintenance/yes/2020.svg?style=for-the-badge
[releases-shield]: https://img.shields.io/github/release/sennevds/system_sensors.svg?style=for-the-badge
[releases]: https://github.com/sennevds/system_sensors/releases
