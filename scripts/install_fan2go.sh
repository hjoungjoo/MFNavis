#!/usr/bin/env bash
# Pinned ARM64 build without NVIDIA/NVML dependencies. Preserve user settings.
set -euo pipefail
repo_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
install_user="${1:-${SUDO_USER:-${USER:-}}}"
[[ "$install_user" =~ ^[a-z_][a-z0-9_-]*\$?$ ]] || { echo 'Invalid user' >&2; exit 1; }
id "$install_user" >/dev/null
if [[ "$EUID" -ne 0 ]]; then
    exec sudo bash "$0" "$install_user"
fi
if [[ "$(uname -m)" != aarch64 ]]; then
    echo 'fan2go: ARM64 Raspberry Pi hardware required; installation skipped.'
    exit 0
fi
version=0.16.0
sha256=a6839355408d9c9fdfa900cbe00180baec9f62f79b494bb88f2d082f9dacbd1e
binary=/usr/local/bin/fan2go
staging="$(mktemp -d)"
trap 'rm -rf "$staging"' EXIT
if ! dpkg-query -W -f='${Status}' libsensors5 2>/dev/null | grep -q 'install ok installed'; then
    apt-get install -y libsensors5
fi
if ! echo "$sha256  $binary" | sha256sum --check --status 2>/dev/null; then
    if [[ -n "${MFNAVIS_FAN2GO_BINARY:-}" ]]; then
        cp "$MFNAVIS_FAN2GO_BINARY" "$staging/fan2go"
    else
        curl --fail --location --retry 3 --proto '=https' --tlsv1.2 \
            "https://github.com/markusressel/fan2go/releases/download/$version/fan2go-linux-arm64-no-nvml" \
            -o "$staging/fan2go"
    fi
    echo "$sha256  $staging/fan2go" | sha256sum --check
fi
# Validate permission policy before changing the running installation.
printf '%s ALL=(root) NOPASSWD: /usr/bin/python3 /usr/local/lib/mfnavis/fan_service.py apply\n' \
    "$install_user" > "$staging/sudoers"
visudo -cf "$staging/sudoers"
if systemctl cat mfnavis-fan.service >/dev/null 2>&1; then
    systemctl stop mfnavis-fan.service
fi
install -d -m 755 /usr/local/lib/mfnavis /etc/mfnavis /var/lib/mfnavis-fan
if [[ -f "$staging/fan2go" ]]; then
    install -o root -g root -m 755 "$staging/fan2go" "$binary"
fi
install -o root -g root -m 644 "$repo_dir/python/MFNavis/fan_control.py" /usr/local/lib/mfnavis/fan_control.py
install -o root -g root -m 644 "$repo_dir/scripts/fan_service.py" /usr/local/lib/mfnavis/fan_service.py
install -o root -g root -m 644 "$repo_dir/pi_config_files/mfnavis-fan.service" /etc/systemd/system/mfnavis-fan.service
install -o root -g root -m 440 "$staging/sudoers" /etc/sudoers.d/90-mfnavis-fan-control
/usr/bin/python3 /usr/local/lib/mfnavis/fan_service.py defaults
systemctl daemon-reload
if /usr/bin/python3 -c 'import json; import sys; sys.exit(not json.load(open("/etc/mfnavis/fan.json"))["enabled"])'; then
    systemctl enable mfnavis-fan.service
    systemctl --no-block start mfnavis-fan.service
else
    systemctl disable mfnavis-fan.service
fi
echo 'fan2go installed. Tools → Fan Control shows calibration and running status.'
