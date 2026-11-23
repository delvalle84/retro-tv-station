#!/bin/bash
# UHF 13 installer for Raspberry Pi OS Lite (64-bit) on a Raspberry Pi 4.
#
# Needs: the RETRO_TV library drive plugged into the Pi, with "UHF13 Setup/uhf13-bundle.tar.gz" on it
# (made on the PC by tools/make_pi_bundle.py), and an internet connection for the packages.
#
# Run once, from an SSH session, as your normal user:
#     sudo bash "/mnt/retro/UHF13 Setup/uhf13-install.sh"      (if the drive is already mounted)
#     sudo bash /boot/firmware/uhf13-install.sh                 (copy on the SD card)
#
# Safe to run again: it updates the program but keeps the station's database if one exists.
# It backs up config.txt and cmdline.txt before touching them (*.before-uhf13).

set -euo pipefail

APP=/opt/uhf13
LIB=/mnt/retro
LABEL=RETRO_TV
BOOT=/boot/firmware
[ -d "$BOOT" ] || BOOT=/boot

step() { printf '\n== %s\n' "$*"; }
die() { printf '\n!! %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "Run this with sudo:  sudo bash $0"
OWNER="${SUDO_USER:-}"
[ -n "$OWNER" ] && [ "$OWNER" != root ] || die "Run it as your normal user with sudo, not as root."

step "Installing mpv, ffmpeg, Python and NTFS support (a few minutes)"
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y mpv ffmpeg python3-venv ntfs-3g

step "Mounting the library drive ($LABEL) at $LIB"
DEV=$(blkid -L "$LABEL" || true)
[ -n "$DEV" ] || die "No drive labelled $LABEL found. Plug the library drive into a blue USB 3 port and run this again."
FSTYPE=ntfs3
modprobe ntfs3 2>/dev/null || FSTYPE=ntfs-3g
mkdir -p "$LIB"
if ! grep -q "^LABEL=$LABEL " /etc/fstab; then
    echo "LABEL=$LABEL $LIB $FSTYPE defaults,nofail,uid=$(id -u "$OWNER"),gid=$(id -g "$OWNER"),x-systemd.device-timeout=20s 0 0" >> /etc/fstab
fi
systemctl daemon-reload
if ! mountpoint -q "$LIB"; then
    mount "$LIB" || die "The drive wouldn't mount. Plug it into Windows, use 'Safely Remove', then try again."
fi
echo "Library drive mounted ($FSTYPE): $(ls "$LIB" | wc -l) items at the top level"

step "Unpacking the station into $APP"
BUNDLE="$LIB/UHF13 Setup/uhf13-bundle.tar.gz"
[ -f "$BUNDLE" ] || die "Can't find $BUNDLE. On the PC, run: python tools/make_pi_bundle.py E:/"
TMP=$(mktemp -d)
tar -xzf "$BUNDLE" -C "$TMP"
if [ -f "$APP/data/station.db" ]; then
    echo "An installed station already exists: keeping its database and config."
    rm -rf "$TMP/uhf13/data" "$TMP/uhf13/config/station.toml"
fi
mkdir -p "$APP"
cp -a "$TMP/uhf13/." "$APP/"
rm -rf "$TMP"
chown -R "$OWNER:" "$APP"

step "Setting up Python packages"
sudo -u "$OWNER" python3 -m venv "$APP/.venv"
sudo -u "$OWNER" "$APP/.venv/bin/pip" install --quiet --upgrade pip
sudo -u "$OWNER" "$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.txt"

step "Key file for the AI director"
if [ ! -f /etc/uhf13.env ]; then
    printf '# Paste your Anthropic API key after the = sign to turn on the AI director.\nANTHROPIC_API_KEY=\n' > /etc/uhf13.env
fi
chmod 600 /etc/uhf13.env
echo "Edit it later with:  sudo nano /etc/uhf13.env   (then: sudo systemctl restart uhf13)"

step "Starting the station automatically at power-on"
cat > /etc/systemd/system/uhf13.service <<EOF
[Unit]
Description=UHF 13 television station
After=network-online.target mnt-retro.mount
Wants=network-online.target

[Service]
User=$OWNER
Group=$OWNER
SupplementaryGroups=video render audio
WorkingDirectory=$APP
EnvironmentFile=-/etc/uhf13.env
ExecStart=$APP/.venv/bin/python -m station run
Restart=always
RestartSec=5
# Lets the dashboard use port 80 (http://uhf13.local) without running as root.
AmbientCapabilities=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable uhf13

step "Quiet boot for the TV"
# The picture goes out over HDMI (to a monitor, or an HDMI-to-coax modulator for the CRT).
# Composite is deliberately NOT enabled: on a Pi 4, turning on the 3.5 mm composite output
# switches HDMI off. Here: no blinking cursor, no screen blanking, no boot logo.
CMD="$BOOT/cmdline.txt"
[ -f "$CMD.before-uhf13" ] || cp "$CMD" "$CMD.before-uhf13"
for p in consoleblank=0 vt.global_cursor_default=0 logo.nologo; do
    grep -qw -- "$p" "$CMD" || sed -i "1 s/\$/ $p/" "$CMD"
done

IP=$(hostname -I | awk '{print $1}')
step "Done"
echo "After the restart, the dashboard is at:  http://$(hostname).local   (or http://$IP)"
echo "The picture comes out of the Pi's HDMI port."
echo "Restarting in 10 seconds... (Ctrl+C to stay)"
sleep 10
reboot
