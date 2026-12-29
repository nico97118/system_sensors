#!/bin/sh
# Run as root only in a disposable Debian VM with systemd as PID 1.
set -eu
umask 022
cd "$(dirname "$0")/.."
test "$(id -u)" = 0
test "$(cat /proc/1/comm)" = systemd
work=$(mktemp -d /run/sdtest.XXXXXXXX)
prefix=sdtest_$$
units=/run/systemd/system
cases="early late absent"

cleanup() {
    for case in $cases; do
        systemctl stop "${prefix}_$case.service" || true
        rm -f "$units/${prefix}_$case.service"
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
assert os.geteuid() != 0 and not os.access(tree / "kernel/debug/mmc0/err_stats", os.R_OK)
readings = _read_sd(tree, tree / "mmc_host/mmc0/mmc0:1234/block/mmcblk0")
sample = Path(os.environ["RUNTIME_DIRECTORY"]) / "sample"
sample.write_text(str(readings.get("root_sd_crc_errors", "missing")))
time.sleep(60)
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
    # Keep the actual wait, timeout and OpenFile options. Only swap the hardware
    # path, collector and account for isolated fixtures.
    sed -e "s|/sys/kernel/debug/|$tree/kernel/debug/|" -e 's/^#ExecStartPre=/ExecStartPre=/; s/^#OpenFile=/OpenFile=/' \
        -e 's/^User=.*/User=nobody/' -e 's/^Group=.*/Group=nogroup/' \
        -e "s|^LoadCredential=.*|RuntimeDirectory=$name|" -e "s|^ExecStart=.*|ExecStart=/usr/bin/python3 -B $work/probe.py $tree|" \
        example_system_sensors.service >"$units/$name.service"
done
stats early
systemctl daemon-reload

check() {
    unit=${prefix}_$1.service
    systemctl is-active --quiet "$unit"
    start=$(systemctl show "$unit" -p InactiveExitTimestampMonotonic --value)
    main=$(systemctl show "$unit" -p ExecMainStartTimestampMonotonic --value)
    elapsed=$(( (main - start) / 1000 ))
    echo "$1: ${elapsed}ms before ExecStart, expected CRC=$2"
    test "$elapsed" -ge "$3" && test "$elapsed" -le "$4" || exit 1
    test "$(systemctl show "$unit" -p NRestarts --value)" = 0
    test "$(cat "/run/${prefix}_$1/sample")" = "$2"
}

systemctl start "${prefix}_early.service"
systemctl start --no-block "${prefix}_late.service" "${prefix}_absent.service"
sleep 2
test "$(systemctl show "${prefix}_late.service" -p SubState --value)" = start-pre
stats late
systemctl start "${prefix}_absent.service"
sleep 2
# Include systemd's process setup and VM scheduling in the timing tolerance.
check early 7 0 4000
check late 7 1000 9000
check absent missing 9900 12500
echo "SD startup integration checks passed"
