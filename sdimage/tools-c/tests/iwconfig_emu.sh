#!/bin/sh
# SPDX-License-Identifier: MIT
# iwconfig_emu.sh IFACE - "iwconfig IFACE" (Wireless-Tools 29) emulated from wpa_supplicant's
# STATUS, for the tests of S99network's iwconfig fallback and for mutants.py (it lets the v0.7
# S99network, which ran iwconfig, go through the same tests as the new one). Like the driver
# reports it: "Access Point:" shows the BSSID from the 802.11 association on (wpa_state >=
# ASSOCIATED: STATUS has a bssid= line; all zeros is "Not-Associated"), and "Mode:Master" once the
# interface is in AP mode. IWCONFIG_EMU_WPA: the cctv-wpa command it asks (default: cctv-wpa from
# PATH; the tests of an image without cctv-wpa keep it out of PATH).
st=$(${IWCONFIG_EMU_WPA:-cctv-wpa} -i "${1:-wlan0}" STATUS 2>/dev/null)
bssid=$(printf '%s\n' "$st" | sed -n 's/^bssid=//p' | tr 'a-f' 'A-F')
[ "$bssid" = 00:00:00:00:00:00 ] && bssid=
mode=Managed
printf '%s\n' "$st" | grep -qx 'mode=AP' && mode=Master
echo "${1:-wlan0}     IEEE 802.11bgn  ESSID:\"test\"  Nickname:\"<WIFI@REALTEK>\""
echo "          Mode:$mode  Frequency:2.437 GHz  Access Point: ${bssid:-Not-Associated}"
