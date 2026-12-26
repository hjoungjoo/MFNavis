#!/usr/bin/env bash
# Source from the GPS/INDI installers. Serial GPS reports can arrive tens of
# milliseconds late. Chrony uses half the delay as an uncertainty allowance,
# without shifting timestamps or forcing selection over a better NTP source.
mfnavis_configure_gps_refclock() {
    local conf=$1 previous="refclock SHM 0 poll 3 refid gps1"
    local desired="$previous delay 0.2"
    MFNAVIS_REFCLOCK_CHANGED=0
    if sudo grep -Fxq "$previous" "$conf"; then
        sudo sed -i "s/^$previous$/$desired/" "$conf"
    elif sudo grep -Eq '^[[:space:]]*refclock[[:space:]]+SHM[[:space:]]+0([[:space:]]|$)' "$conf"; then
        # Preserve customized refclocks, including offsets measured by the user.
        return 0
    else
        printf '\n# Sync time from GPSD\n%s\n' "$desired" | sudo tee -a "$conf" >/dev/null
    fi
    MFNAVIS_REFCLOCK_CHANGED=1
}
