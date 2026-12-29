#!/bin/sh
# Run explicitly as root in a disposable Debian VM with systemd as PID 1.
# Only temporary test units and a synthetic, restricted debugfs tree are used.
set -eu
umask 022
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
test "$(cat /proc/1/comm)" = systemd
work=$(mktemp -d /run/sdtest.XXXXXXXX)
prefix=sdtest_$$
units=/run/systemd/system
cases="early late absent rejected"

cleanup() {
    for case in $cases; do
        name=${prefix}_$case
        systemctl stop "$name.service" "$name@mmc0.path" "$name@mmc0.timer" "$name@mmc0.service" || true
        rm -f "$units/$name.service" "$units/$name@.path" "$units/$name@.timer" "$units/$name@.service"
    done
    systemctl daemon-reload
    rm -rf "$work"
}
trap cleanup EXIT
chmod 0755 "$work"
cp src/root_storage.py "$work/"
cat >"$work/probe.py" <<'PY'
import os
import sys
import time
from pathlib import Path
from root_storage import _read_sd

tree = Path(sys.argv[1])
sample = Path(os.environ["RUNTIME_DIRECTORY"]) / "sample"
while True:
    readings = _read_sd(tree, tree / "mmc_host/mmc0/mmc0:1234/block/mmcblk0")
    value = str(readings.get("root_sd_crc_errors", "missing"))
    if not sample.exists() or sample.read_text() != value:
        sample.write_text(value)
    time.sleep(0.5)
PY

stats() {
    printf '# Command CRC Errors Occurred: 2\n# Data CRC Errors Occurred: 5\n' >"$work/$1/kernel/debug/mmc0/err_stats"
}

for case in $cases; do
    name=${prefix}_$case
    tree=$work/$case
    mkdir -p "$tree/mmc_host/mmc0/mmc0:1234/block/mmcblk0" "$tree/kernel/debug/mmc0"
    chmod 0700 "$tree/kernel/debug"
    echo SD >"$tree/mmc_host/mmc0/mmc0:1234/type"
    # Use the actual templates, substituting only the test tree and a faster timer.
    for suffix in path timer service; do
        sed "s|/sys/kernel/debug/|$tree/kernel/debug/|g; s/30s/3s/; s/AccuracySec=1s/AccuracySec=100ms/" \
            contrib/systemd/system_sensors@."$suffix" >"$units/$name@.$suffix"
    done
    sed -e "s|/sys/kernel/debug/|$tree/kernel/debug/|" -e 's/^#OpenFile=/OpenFile=/' \
        -e 's/^User=.*/User=nobody/' -e 's/^Group=.*/Group=nogroup/' \
        -e '/^LoadCredential=/d' -e "s|^ExecStart=.*|ExecStart=/usr/bin/python3 -B $work/probe.py $tree|" \
        example_system_sensors.service >"$units/$name.service"
    cat contrib/systemd/sd-recovery.conf >>"$units/$name.service"
done
# Simulate a bad activation name even after the one allowed recovery.
sed -i 's/:sdstats:/:wrong:/' "$units/${prefix}_rejected.service"
stats early
systemctl daemon-reload
for case in $cases; do
    systemctl start "${prefix}_$case.service"
done

pid() {
    systemctl show "${prefix}_$1.service" -p MainPID --value
}
check() {
    echo "$1: pid=$(pid "$1") expected=$2"
    test "$(pid "$1")" -gt 0
    test "$(cat "/run/${prefix}_$1/sample")" = "$2"
}
sleep 7
check early 7
check late missing
check absent missing
check rejected missing
systemctl is-active --quiet "${prefix}_absent@mmc0.timer"
if systemctl is-active --quiet "${prefix}_early@mmc0.timer"; then
    echo "Unexpected timer for a controller ready at startup" >&2
    exit 1
fi
early=$(pid early)
late=$(pid late)
absent=$(pid absent)
rejected=$(pid rejected)
stats late
stats rejected
sleep 7
check late 7
test ! -e "/run/${prefix}_late/sdstats-waiting-mmc0"
systemctl is-active --quiet "${prefix}_rejected@mmc0.service"
test "$(pid late)" != "$late"
test "$(pid rejected)" != "$rejected"
recovered=$(pid late)
failed=$(pid rejected)
sleep 7
check early 7
check late 7
check absent missing
check rejected missing
test "$(pid early)" = "$early"
test "$(pid absent)" = "$absent"
test "$(pid late)" = "$recovered"
test "$(pid rejected)" = "$failed"
echo "SD recovery integration checks passed"
