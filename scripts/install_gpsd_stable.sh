#!/usr/bin/env bash
# Install the upstream stable daemon without replacing Debian's client libraries.
set -euo pipefail

# Official release, checked 2026-12-25. Update version and digest together.
version=3.28
sha256=72f7937f36d98fb348e9fa044ad1e72955982ec5938609b18e4ee7c9e04f83f2
prefix="/opt/pifinder/gpsd-${version}"
dropin=/etc/systemd/system/gpsd.service.d/50-pifinder-stable.conf

if [[ $(id -u) -eq 0 ]]; then
    echo 'Run as the normal MFNavis user; sudo is used only for installation.' >&2
    exit 1
fi

sudo apt-get update
sudo apt-get install -y gpsd curl ca-certificates scons build-essential \
    pkg-config python3-dev bc libncurses-dev libusb-1.0-0-dev libdbus-1-dev \
    libsystemd-dev libudev-dev

# /tmp is a small RAM disk on MFNavis; build on disk instead.
work=$(mktemp -d /var/tmp/pifinder-gpsd.XXXXXX)
trap 'rm -rf "$work"' EXIT
curl --fail --location --retry 3 \
    "https://download-mirror.savannah.gnu.org/releases/gpsd/gpsd-${version}.tar.gz" \
    --output "$work/gpsd.tar.gz"
echo "$sha256  $work/gpsd.tar.gz" | sha256sum --check --status
tar -xzf "$work/gpsd.tar.gz" -C "$work"
cd "$work/gpsd-${version}"
options=(shared=no qt=no manbuild=no systemd=yes gpsd_user=gpsd
    gpsd_group=dialout target_python=python3)
scons -j2 "${options[@]}"
scons -j2 "${options[@]}" check
build="gpsd-${version}"
"$build/gpsd/gpsd" -V

# Static libgps linkage keeps the system libgps ABI and Python bindings intact.
sudo install -d -m 755 "$prefix/sbin" "$prefix/bin"
sudo install -m 755 "$build/gpsd/gpsd" "$build/clients/gpsdctl" "$prefix/sbin/"
sudo install -m 755 "$build/clients/gpspipe" "$build/clients/gpsctl" "$prefix/bin/"
sudo install -m 644 COPYING "$prefix/COPYING"

had_dropin=0
if sudo test -f "$dropin"; then
    sudo cp "$dropin" "$work/previous.conf"
    had_dropin=1
fi
cat > "$work/stable.conf" <<EOF
[Service]
Environment=OPTIONS=
ExecStart=
ExecStart=$prefix/sbin/gpsd \$GPSD_OPTIONS \$OPTIONS \$DEVICES
EOF
sudo install -d -m 755 "$(dirname "$dropin")"
sudo install -m 644 "$work/stable.conf" "$dropin"
sudo systemctl daemon-reload
start_gpsd() {
    sudo systemctl restart gpsd.service || return 1
    # The Pi 64-bit 3.27.5 daemon can leave a root-owned 38504-byte
    # segment after dropping privileges. 3.28 needs 50384 bytes. Only
    # retire the old gpsd export if no process is attached after restart.
    local old_shmid
    old_shmid=$(LC_ALL=C ipcs -m | awk '
        $1 == "0x47505344" && $3 == "root" && $5 == 38504 && $6 == 0 { print $2 }
    ') || return 1
    if [[ $old_shmid =~ ^[0-9]+$ ]]; then
        sudo ipcrm -m "$old_shmid" || return 1
        sudo systemctl restart gpsd.service || return 1
    fi
    sudo systemctl is-active --quiet gpsd.service
}
if ! start_gpsd; then
    echo 'GPSD restart failed; restoring the previous service command.' >&2
    if [[ $had_dropin -eq 1 ]]; then
        sudo install -m 644 "$work/previous.conf" "$dropin"
    else
        sudo rm -f "$dropin"
    fi
    sudo systemctl daemon-reload
    sudo systemctl restart gpsd.service
    exit 1
fi
echo "GPSD ${version} installed at ${prefix}; /etc/default/gpsd preserved."
