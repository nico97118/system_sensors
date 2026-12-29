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

1. Clone this repository with `git clone <repository-url> system_sensors`.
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
8. (optional) [Run the collector as a dedicated systemd user](#dedicated-systemd-service).
   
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
  access to `/sys/kernel/debug/mmcN/err_stats`. On systems with restricted
  debugfs, [pass that file through systemd](#sd-counters-with-openfile).
  USB readers and eMMC do not expose these SD entities through this collector.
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

The tests use simulated kernel files, real file descriptors and a mock MQTT
client. They do not require a running systemd instance or access to debugfs.

To exercise the optional recovery units with systemd as PID 1, run
`sudo sh tests/systemd_sd_recovery.sh` **only in a disposable Debian VM**
with systemd 253+ and Python 3 installed. The script installs temporary units
under `/run`, reloads the manager, and cleans up on exit. It simulates a
restricted kernel directory and shortens the timer to three seconds. It checks
the process IDs and readings for immediate, delayed and permanently absent
files, plus an unusable descriptor after the single retry.

## Dedicated systemd service

The [example unit](example_system_sensors.service) runs the collector as
`system-sensors` with no capabilities. On a fresh Debian or Raspberry Pi OS
installation with systemd 247 or newer, run these commands from the repository
root after configuring the sensors. The example uses `/usr/bin/python3`. If
you installed the dependencies in a virtual environment, point `ExecStart=`
at its Python interpreter outside `/home` (the unit uses `ProtectHome=yes`).

```sh
sudo useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin system-sensors
sudo install -d -o root -g root -m 0755 /usr/share/system_sensors/src
sudo install -o root -g root -m 0644 src/*.py /usr/share/system_sensors/src/
sudo install -d -o root -g root -m 0700 /etc/system-sensors
sudo install -o root -g root -m 0600 src/settings.yaml /etc/system-sensors/settings.yaml
sudo install -o root -g root -m 0644 example_system_sensors.service /etc/systemd/system/system_sensors.service
```

[`LoadCredential=`](https://manpages.debian.org/trixie/systemd/systemd.exec.5.en.html#LoadCredential=)
gives the service a private copy of the YAML at `%d/settings.yaml`. For an
existing installation, point `LoadCredential=` at the current protected
settings file and keep its contents and MQTT identity. Restart the service
after editing the source YAML. Check access to any external mounts and TLS
files from the service account. Paths under home directories are hidden.

### SD counters with OpenFile

Enable `sensors.root_storage` in the YAML. The collector tries the usual
file path first. If access fails, systemd 253 or newer can pass a read-only
descriptor for that controller's statistics at startup. The account needs
neither sudo nor access to the rest of debugfs.

Find the controller backing the root filesystem:

```sh
readlink -f "/sys/dev/block/$(findmnt -rn -o MAJ:MIN --target /)"
```

For a path ending in `mmc_host/mmc2/mmc2:1234/block/mmcblk1/mmcblk1p3`, use
`mmc2` (the component after `mmc_host`). Check that the card's `type` file
under `mmc2:1234/` says `SD`. Uncomment the installed unit's `OpenFile=` line
and adjust the controller, or add a drop-in with
`sudo systemctl edit system_sensors.service`:

```ini
[Service]
OpenFile=/sys/kernel/debug/mmc2/err_stats:sdstats:read-only,graceful
```

Use exactly one descriptor named `sdstats`. The collector checks the
[activation metadata](https://man7.org/linux/man-pages/man3/sd_listen_fds.3.html),
the read-only mode and the path against the current root controller. It reads
from offset zero on every poll. A missing or mismatched descriptor leaves
the other root and ext4 readings available. With
[`graceful`](https://manpages.debian.org/trixie/systemd/systemd.service.5.en.html#OpenFile=),
the collector starts even if the file is absent. It keeps publishing the other
sensors and logs one warning per outage when both SD readings are missing.

### Late SD statistics at boot

Every poll tries to open `/sys/kernel/debug/mmcN/err_stats` first. If the file
becomes readable by the service account, the **next poll** picks it up and
publishes the counters automatically. This works without additional units.

With restricted debugfs, the account cannot traverse the directory even
after the file appears. systemd only passes `sdstats` when it starts the
process. The optional [recovery units](contrib/systemd/) let systemd retry once
per boot. Other metrics continue to update while it waits.

| At startup | What happens |
| --- | --- |
| The file is ready | The first poll reads it. The timer stays inactive. |
| The file appears later | While access is pending, systemd checks the path every 30 seconds. Once present, systemd restarts only the running collector to pass a new descriptor. MQTT reconnects briefly. |
| The file never appears | The collector keeps its PID. Checks continue without restarting it. Only SD metrics are omitted. |

When the root is on SD and both access methods fail, the collector creates
a marker in its private directory under `/run`. A [path unit](https://manpages.debian.org/trixie/systemd/systemd.path.5.en.html)
watches that marker and starts a [timer](https://manpages.debian.org/trixie/systemd/systemd.timer.5.en.html).
A successful direct read clears the request. The system manager checks the
kernel path. Only the helper can request a restart. It stays active after
its one attempt (`RemainAfterExit=yes`), preventing a loop if access still
fails. [`try-restart`](https://manpages.debian.org/trixie/systemd/systemctl.1.en.html#try-restart)
leaves a stopped collector alone.

#### Installing the optional recovery units

Configure the single `OpenFile=` above first. Use the existing service name
without the `.service` suffix for `name`. Set `host` to the **same controller**
used in `OpenFile=`. The commands below match the `mmc2` example above. Run from the repository root:

```sh
name=system_sensors
host=mmc2
for kind in path timer service; do
    sudo install -m 0644 "contrib/systemd/system_sensors@.$kind" "/etc/systemd/system/$name@.$kind"
done
sudo install -d -m 0755 "/etc/systemd/system/$name.service.d"
sudo install -m 0644 contrib/systemd/sd-recovery.conf "/etc/systemd/system/$name.service.d/sd-recovery.conf"
sudo sed -i "s/@mmc0\.path/@$host.path/" "/etc/systemd/system/$name.service.d/sd-recovery.conf"
sudo systemctl daemon-reload
sudo systemctl restart "$name.service"
```

The main service starts the watcher. The timer and the recovery service
are triggered on demand. Check them with
`systemctl status "$name@$host.path" "$name@$host.timer" "$name@$host.service"`.
An inactive timer is normal when the file was already available. If SD
readings are still missing after the single retry, check the controller,
kernel support and descriptor name in the journal. To remove the automatic
retry, remove only `sd-recovery.conf`, reload systemd and restart the main service.

### Display permissions

The collector ignores `display_on` and `display_off` when the display sensor
is disabled. If enabled, a failed `vcgencmd` command logs a warning and leaves
MQTT running. If the display status cannot be read, the collector reports
`Unknown` for the display and continues publishing the other sensors.

### Starting and checking the service

When migrating, keep the existing unit name and check its drop-ins for an
old `ExecStart=` wrapper or duplicate `OpenFile=` lines. Run only one
collector per MQTT client ID. For the example unit:

```sh
sudo systemd-analyze verify /etc/systemd/system/system_sensors.service
sudo systemctl daemon-reload
sudo systemctl enable --now system_sensors.service
sudo systemctl show system_sensors.service -p User -p Group -p OpenFile -p MainPID
sudo journalctl -u system_sensors.service -n 30
```

Restart an already active unit to apply changes. Check the MQTT state topic
for `root_read_only` and the available ext4 readings. On a supported SD card,
check for `root_sd_crc_errors` and `root_sd_timeouts` on successive polls.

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
