#!/bin/bash
# UHF 13 installer for a Raspberry Pi 4 or 5 with Raspberry Pi OS Lite (64-bit). A Zero 2 W works too, as an experiment.
#
#   curl -fsSL https://raw.githubusercontent.com/delvalle84/retro-tv-station/main/install.sh | sudo bash
#
# It asks what the Pi is plugged into and which USB drives hold your films, then does the rest. Safe to run again:
# that updates the program and keeps your settings, library and schedule. Also run it again to add a drive or
# change the kind of TV.
#
# Options, after "sudo bash -s --" when piped:
#   --output crt|hdmi|composite   how the TV is connected, instead of asking:
#                                   crt        old TV, through an HDMI converter box
#                                   hdmi       modern TV or monitor, straight from HDMI
#                                   composite  old TV, from the Pi 4's own 3.5 mm jack (a Zero 2: its TV pads)
#   --drives all|none             use every USB drive, or none, instead of asking
#   --yes                         accept the usual answer to everything else
#   --version NAME                a particular release or branch
#   --from FILE                   install from a downloaded .tar.gz instead of GitHub
#   --no-reboot                   don't restart at the end
#   --uninstall                   stop the station and take it out of startup; your files are left alone
#
# What it touches outside /opt/retrotv: packages (mpv, ffmpeg, python3-venv, avahi-daemon, ntfs-3g), one systemd
# service, /etc/retrotv.env, lines marked "retrotv" in /etc/fstab for the drives you choose, and boot options that hide
# the text cursor. Files it edits are copied first, as *.before-retrotv. (Stations installed while it was called
# uhf13 keep that name for all of these.)

set -euo pipefail

REPO=delvalle84/retro-tv-station
ROOT="${RETROTV_ROOT:-}"                     # tests install into a folder instead of the real system
APPNAME=retrotv
# A station installed under its earlier name keeps it: its folder, service, key file and drive lines.
[ -d "$ROOT/opt/retrotv" ] || [ ! -d "$ROOT/opt/uhf13" ] || APPNAME=uhf13
APP=$ROOT/opt/$APPNAME
UNIT=$ROOT/etc/systemd/system/$APPNAME.service
FSTAB=$ROOT/etc/fstab
BOOT=$ROOT/boot/firmware
[ -d "$BOOT" ] || BOOT=$ROOT/boot

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
note() { printf '   %s\n' "$*"; }
die() { printf '\n!! %s\n' "$*" >&2; exit 1; }

# Piped from curl, standard input is this script, so questions go to the terminal itself.
ask() { # ask "question" default -> REPLY
    REPLY=$2
    if [ -z "$YES" ] && [ -n "$TTY" ]; then
        printf '%s ' "$1" > /dev/tty
        IFS= read -r REPLY < /dev/tty || REPLY=$2
        [ -n "$REPLY" ] || REPLY=$2
    fi
}
yes_to() { ask "$1 [Y/n]" y; case "$REPLY" in [Nn]*) return 1 ;; esac; }

backup() { [ ! -f "$1" ] || [ -f "$1.before-$APPNAME" ] || cp -p "$1" "$1.before-$APPNAME"; }

as_owner() { if [ "$(id -un)" = "$OWNER" ]; then "$@"; else sudo -u "$OWNER" -H "$@"; fi; }

setup_py() { PYTHONPATH="$1" python3 -m station.pi_setup "${@:2}"; }

check_machine() {
    [ -n "$ROOT" ] || [ "$(id -u)" -eq 0 ] || die "Run this with sudo."
    OWNER=${SUDO_USER:-$(id -un)}
    [ "$OWNER" != root ] || die "Run it as your normal user with sudo, not as root: the station runs as that user."
    local model
    ZERO2=
    model=$(tr -d '\0' < "$ROOT/proc/device-tree/model" 2>/dev/null || true)
    case "$model" in
        "Raspberry Pi 4"* | "Raspberry Pi 5"* | "Raspberry Pi Compute Module 4"* | "Raspberry Pi Compute Module 5"*) ;;
        "Raspberry Pi Zero 2"*) ZERO2=1 ;;
        "Raspberry Pi"*) die "This is a $model. The station needs a Raspberry Pi 4 or 5, or a Zero 2 W as an experiment." ;;
        *) die "This doesn't look like a Raspberry Pi. On a PC, see the README for running it there." ;;
    esac
    PI5=
    case "$model" in *"Pi 5"* | *"Module 5"*) PI5=1 ;; esac
    [ "$(dpkg --print-architecture)" = arm64 ] || die "This is the 32-bit Raspberry Pi OS. The station needs the 64-bit one."
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null ||
        die "This Raspberry Pi OS is too old. It needs the version from 2023 (Bookworm) or newer."
    if [ -n "$ZERO2" ]; then
        note "The Zero 2 W is experimental. Use H.264 files, 480p if you can: most HEVC, AV1 and 4K is too much for it."
    fi
    note "$model, $(. "$ROOT/etc/os-release" && echo "$PRETTY_NAME")"
    if [ "$(systemctl get-default 2>/dev/null)" = graphical.target ]; then
        note "This Pi starts to a desktop, and the station needs the screen to itself."
        yes_to "Start without the desktop from now on?" || die "Nothing was changed. Raspberry Pi OS Lite, which has no desktop, is the best fit."
        NO_DESKTOP=1
    fi
}

choose_output() {
    if [ -n "$OUTPUT" ]; then
        case "$OUTPUT" in hdmi | crt | composite) ;; *) die "--output must be hdmi, crt or composite" ;; esac
    elif [ -f "$APP/config/station.toml" ]; then
        return 0                             # already set up: keep what it has
    else
        echo
        echo "How is the TV connected?"
        echo "  1  Old TV, with a converter box:   Pi's HDMI port > converter > coax or yellow cable > TV"
        echo "  2  Modern TV or monitor:           Pi's HDMI port > TV"
        if [ -n "$ZERO2" ]; then
            echo "  3  Old TV, without a converter:    wires soldered to the Pi's TV pads (sound needs a USB adapter)"
        else
            [ -n "$PI5" ] || echo "  3  Old TV, without a converter:    Pi's 3.5 mm jack > yellow, red and white cable > TV (turns HDMI off)"
        fi
        while :; do
            ask "1, 2$([ -n "$PI5" ] || echo " or 3")? [1]" 1
            case "$REPLY" in
                1) OUTPUT=crt ;;
                2) OUTPUT=hdmi ;;
                3) [ -n "$PI5" ] || OUTPUT=composite ;;
            esac
            [ -z "$OUTPUT" ] || break
            [ -z "$YES" ] && [ -n "$TTY" ] || die "Not one of the choices: $REPLY"
        done
    fi
    [ "$OUTPUT" != composite ] || [ -z "$PI5" ] || note "A Pi 5 has composite only on solder pads (J7), and no sound with it."
}

install_packages() {
    step "Installing the video player and Python (a few minutes)"
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mpv ffmpeg python3-venv avahi-daemon ntfs-3g curl ca-certificates > /dev/null
}

fetch() {
    step "Getting the station"
    NEW=$(mktemp -d)
    trap 'rm -rf "$NEW"' EXIT
    if [ -n "$FROM" ]; then
        cp "$FROM" "$NEW/station.tar.gz"
    else
        # This comes before install_packages, which is where curl would otherwise come from.
        command -v curl > /dev/null || { apt-get update -qq; apt-get install -y -qq curl ca-certificates > /dev/null; }
        if [ -z "$VERSION" ]; then           # the latest release, or the main branch while there are none
            VERSION=$(curl -fsSL "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null |
                python3 -c 'import json, sys; print(json.load(sys.stdin)["tag_name"])' 2>/dev/null || echo main)
        fi
        case "$VERSION" in *[!A-Za-z0-9._/-]* | "" | -*) die "Not a version name: $VERSION" ;; esac
        note "Version: $VERSION"
        curl -fsSL -o "$NEW/station.tar.gz" "https://codeload.github.com/$REPO/tar.gz/$VERSION" ||
            die "Couldn't download it. Is the Pi online?"
    fi
    mkdir "$NEW/src"
    # GitHub puts everything in one folder named after the version; a plain archive has none.
    tar -xzf "$NEW/station.tar.gz" -C "$NEW/src" || die "The download is damaged. Try again."
    SRC=$NEW/src
    [ -d "$SRC/station" ] || SRC=$(dirname "$(find "$SRC" -maxdepth 2 -type d -name station | head -1)")
    [ -f "$SRC/station/cli.py" ] && [ -f "$SRC/requirements.txt" ] || die "That isn't the station."
    # Releases from before the Zero 2 support treat it as an unknown Pi: full picture, software decoding, big buffers.
    [ -z "$ZERO2" ] || grep -q "def is_light" "$SRC/station/playout/screen.py" 2>/dev/null ||
        die "This version of the station doesn't support the Zero 2 W yet. Try a newer one, or the main branch: ... | sudo bash -s -- --version main"
}

choose_drives() {
    FOLDERS=()
    [ "$DRIVES" != none ] || return 0
    step "Looking for USB drives"
    local found=0 uuid fstype mount mounted about line
    while IFS=$'\t' read -r uuid fstype mount mounted about <&3; do
        found=1
        mount=${mount//\\040/ }
        if [ "$mounted" = 1 ] || grep -q "^UUID=$uuid " "$FSTAB"; then
            note "$about: already set up"
            [ "$mounted" = 1 ] || mount=$(awk -v u="UUID=$uuid" '$1 == u { print $2 }' "$FSTAB")
            FOLDERS+=("$mount")
            continue
        fi
        if [ "$DRIVES" = all ] || yes_to "Use $about for your films and shows?"; then
            line=$(setup_py "$SRC" fstab "$uuid" "$fstype" "$mount" "$(id -u "$OWNER")" "$(id -g "$OWNER")")
            backup "$FSTAB"
            mkdir -p "$ROOT$mount"
            printf '# %s: %s\n%s\n' "$APPNAME" "$about" "$line" >> "$FSTAB"
            systemctl daemon-reload
            if mount "$ROOT$mount"; then
                note "Ready at $mount (read-only: the station never changes your files)"
                [ ! -f "$APP/config/station.toml" ] || note "Now add it on the dashboard: Settings, Media library."
            else
                note "It wouldn't open just now; it will be tried again at every start. If it came from Windows, use Safely Remove there first."
            fi
            FOLDERS+=("$mount")
        fi
    done 3< <(lsblk -J -b -o NAME,FSTYPE,LABEL,UUID,SIZE,MOUNTPOINTS | setup_py "$SRC" drives)
    [ "$found" = 1 ] || note "None plugged in. Plug one in and run this again, or connect Jellyfin on the dashboard."
}

place_files() {
    step "Installing into /opt/$APPNAME"
    mkdir -p "$APP/config" "$APP/data" "$APP/media/commercials" "$APP/media/bumpers" "$APP/media/shorts"
    rm -rf "$APP/station.new"
    cp -r "$SRC/station" "$APP/station.new"
    if [ -d "$APP/station" ]; then           # the version before this one, in case it's needed
        rm -rf "$APP/station.previous"
        mv "$APP/station" "$APP/station.previous"
    fi
    mv "$APP/station.new" "$APP/station"
    rm -f "$APP/.update.json"                # an update from the dashboard that was still on trial
    for f in requirements.txt README.md LICENSE docs tools; do
        [ ! -e "$SRC/$f" ] || { mkdir -p "$APP/$(dirname "$f")"; cp -r "$SRC/$f" "$APP/"; }
    done
    cp "$SRC/config/station.example.toml" "$APP/config/"
    PORT=80
    local toml=$APP/config/station.toml
    if [ ! -f "$toml" ]; then
        if ss -Hltn "sport = :80" 2>/dev/null | grep -q .; then
            PORT=8080
            note "Something else on this Pi uses port 80, so the dashboard will be on 8080."
        fi
        setup_py "$APP" config "$OUTPUT" "$PORT" "${FOLDERS[@]}" > "$toml"
    else
        note "Your settings, library and schedule are kept."
        PORT=$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb")).get("web", {}).get("port", 8080))' "$toml")
        if [ -n "$OUTPUT" ]; then
            if grep -qE '^output = ' "$toml"; then
                backup "$toml"
                sed -i -E "s/^output = .*/output = \"$OUTPUT\"/" "$toml"
            else
                note "config/station.toml sets the TV options by hand, so --output was left out."
                OUTPUT=
            fi
        fi
    fi
    chown -R "$OWNER:" "$APP"
}

python_packages() {
    step "Setting up Python packages"
    [ -x "$APP/.venv/bin/python" ] || as_owner python3 -m venv "$APP/.venv"
    as_owner "$APP/.venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$APP/requirements.txt"
    (cd "$APP" && as_owner .venv/bin/python -c 'from station.config import load_config; import station.api.app; load_config()') ||
        die "The station doesn't start. Please report this, with the lines above, at https://github.com/$REPO/issues"
}

start_at_power_on() {
    step "Starting the station at power-on"
    local env=$ROOT/etc/$APPNAME.env
    if [ ! -f "$env" ]; then
        printf '# Optional: a Claude API key. Connecting an AI on the dashboard is easier.\nANTHROPIC_API_KEY=\n' > "$env"
    fi
    chmod 600 "$env"
    # A drive that may be missing doesn't hold up startup, so the station has to be told to wait for it.
    local mounts='' m
    for m in $(awk '$1 !~ /^#/ && $2 ~ "^/(mnt|media)/" { print $2 }' "$FSTAB"); do
        mounts="$mounts $(systemd-escape --path --suffix=mount "$(printf '%b' "$m")")"
    done
    mkdir -p "$(dirname "$UNIT")"
    cat > "$UNIT" <<EOF
[Unit]
Description=UHF 13 television station
After=network-online.target local-fs.target remote-fs.target$mounts
Wants=network-online.target

[Service]
User=$OWNER
SupplementaryGroups=video render audio
WorkingDirectory=/opt/$APPNAME
EnvironmentFile=-/etc/$APPNAME.env
ExecStart=/opt/$APPNAME/.venv/bin/python -m station run
Restart=always
RestartSec=5
# Lets the dashboard use port 80 without running as root.
AmbientCapabilities=CAP_NET_BIND_SERVICE

[Install]
WantedBy=multi-user.target
EOF
    systemctl daemon-reload
    systemctl enable --quiet "$APPNAME"
    [ -z "$NO_DESKTOP" ] || systemctl set-default --quiet multi-user.target
}

boot_options() {
    local cmd=$BOOT/cmdline.txt p
    if [ -f "$cmd" ]; then                   # no blinking cursor, screen blanking or logo on the TV
        for p in consoleblank=0 vt.global_cursor_default=0 logo.nologo; do
            grep -qw -- "$p" "$cmd" || { backup "$cmd"; sed -i "1 s/\$/ $p/" "$cmd"; NEED_REBOOT=1; }
        done
    fi
    [ -n "$OUTPUT" ] || return 0
    backup "$BOOT/config.txt"
    # Raspberry Pi's own tool knows how each model switches composite on and off.
    if [ "$OUTPUT" = composite ]; then
        raspi-config nonint do_composite 0 || die "Couldn't switch composite on."
        NEED_REBOOT=1
    elif grep -qE '^dtoverlay=vc4-kms-v3d,composite' "$BOOT/config.txt" 2>/dev/null; then
        raspi-config nonint do_composite 1 || true
        NEED_REBOOT=1
    fi
}

finish() {
    local where
    where="http://$(hostname).local"
    [ "$PORT" = 80 ] || where="$where:$PORT"
    step "Done"
    note "Dashboard: $where   (or http://$(hostname -I 2>/dev/null | awk '{print $1}')$([ "$PORT" = 80 ] || echo ":$PORT"))"
    note "Open it on your phone: Settings has your folders, Jellyfin and the picture controls."
    note "The dashboard has no login. Keep it on your home network."
    if [ -n "$NEED_REBOOT$NO_DESKTOP" ] && [ -z "$NO_REBOOT" ]; then
        note "Restarting the Pi in 10 seconds (Ctrl+C to do it yourself later)."
        sleep 10
        reboot
    elif [ -n "$NEED_REBOOT$NO_DESKTOP" ]; then
        note "Restart the Pi to finish:  sudo reboot"
    else
        systemctl restart "$APPNAME"
        note "The station is running."
    fi
}

uninstall() {
    [ -n "$ROOT" ] || [ "$(id -u)" -eq 0 ] || die "Run this with sudo."
    yes_to "Stop the station and take it out of startup?" || exit 0
    systemctl disable --now --quiet "$APPNAME" 2>/dev/null || true
    rm -f "$UNIT"
    systemctl daemon-reload
    if [ -f "$FSTAB" ] && grep -q "^# $APPNAME: " "$FSTAB"; then
        sed -i "/^# $APPNAME: /,+1d" "$FSTAB"
        note "Its drives won't be opened at startup any more."
    fi
    for f in cmdline.txt; do
        [ ! -f "$BOOT/$f" ] || sed -i -E '1 s/ (consoleblank=0|vt\.global_cursor_default=0|logo\.nologo)//g' "$BOOT/$f"
    done
    note "Done. Your settings, library notes and schedule are still in /opt/$APPNAME, and the AI key file is /etc/$APPNAME.env."
    note "To remove those too:  sudo rm -r /opt/$APPNAME /etc/$APPNAME.env"
}

main() {
    OUTPUT='' DRIVES='' YES='' VERSION='' FROM='' NO_REBOOT='' NO_DESKTOP='' NEED_REBOOT='' UNINSTALL=''
    while [ $# -gt 0 ]; do
        case "$1" in
            --output) OUTPUT=${2:?--output needs a value}; shift ;;
            --drives) DRIVES=${2:?--drives needs all or none}; shift ;;
            --version) VERSION=${2:?--version needs a value}; shift ;;
            --from) FROM=${2:?--from needs a file}; shift ;;
            --yes | -y) YES=1 ;;
            --no-reboot) NO_REBOOT=1 ;;
            --uninstall) UNINSTALL=1 ;;
            *) die "Unknown option: $1" ;;
        esac
        shift
    done
    case "$DRIVES" in '' | all | none) ;; *) die "--drives must be all or none" ;; esac
    TTY=
    if (: < /dev/tty) 2> /dev/null; then TTY=1; fi
    [ -z "$UNINSTALL" ] || { uninstall; exit 0; }

    echo "UHF 13: a retro TV station for your Raspberry Pi"
    step "Checking this Pi"
    check_machine
    choose_output
    fetch                                # first, so a version that won't do is turned down before anything changes
    install_packages
    choose_drives
    place_files
    python_packages
    start_at_power_on
    boot_options
    finish
}

# Everything is in functions and started here, on the last line, so a download cut off halfway does nothing.
main "$@"
