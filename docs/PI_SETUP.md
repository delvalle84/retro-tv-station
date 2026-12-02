# Putting UHF 13 on the Raspberry Pi

About 30 minutes, most of it waiting. You need the Pi 4 and its power supply, the SD card, the RETRO_TV
library drive, a micro-HDMI cable (to a monitor, or to an HDMI-to-coax converter for the CRT), and Wi‑Fi
(or an Ethernet cable).

## 1. Flash the SD card (on the PC)

1. Install **Raspberry Pi Imager** from raspberrypi.com/software.
2. Open it and choose:
   - **Device:** Raspberry Pi 4
   - **Operating system:** Raspberry Pi OS (other) → **Raspberry Pi OS Lite (64-bit)**.
     "Lite" has no desktop. The station draws straight to the TV, and it boots faster.
   - **Storage:** the **~59 GB** card. Check the size: don't pick the 953 GB RETRO_TV drive.
3. When it asks about customisation, choose **Edit settings** and fill in:
   - Hostname: `uhf13`
   - Username and password: your choice. You'll type them when you connect, so write them down.
   - Wi‑Fi name, password and country (US)
   - Time zone. The schedule runs on the clock, so this matters.
   - Services: **Enable SSH**, using your password
4. Write. It erases the card, which is empty anyway.
5. Afterwards, if Windows pops up **"You need to format the disk"**, click **Cancel**. That's the Linux
   part of the card, and Windows can't read it.

Then put the card back in the PC and tell Claude. It copies `uhf13-install.sh` onto the card and
rebuilds the bundle on the drive so it has your latest changes.

## 2. Move the hardware

1. On the PC, **Safely Remove** the RETRO_TV drive (the eject icon in the taskbar), then unplug it.
2. On the Pi:
   - SD card in the slot underneath.
   - RETRO_TV drive in a **blue** USB 3 port.
   - HDMI into the port **next to the power socket** (HDMI 0). Sound goes out of that port too.
3. Plug in the power. Give it 2 minutes on the first boot.

## 3. Install (from the PC)

Open **Terminal** on the PC and connect, using the username you chose:

```
ssh yourname@uhf13.local
```

Type `yes` the first time, then your password. Nothing shows while you type it; that's normal. Then run:

```
sudo bash /boot/firmware/uhf13-install.sh
```

What it does (5–10 minutes):

- Installs the video player and Python.
- Mounts the library drive at `/mnt/retro`.
- Unpacks the station into `/opt/uhf13`, along with your database: hidden items, tags, collections and blocks.
- Sets the station to start at power-on.
- Sets a quiet boot: no blinking cursor or screen blanking.
- Restarts the Pi.

The picture goes out over HDMI at 1280×720. The Pi 4 can't play video smoothly at a 4K monitor's own
resolution, so the station uses a lighter mode and the screen scales it up.

The TV should then show UHF 13. The dashboard is at **http://uhf13.local**.

## 4. Turn on the AI director (optional)

On the dashboard, open **Director**, choose Claude, OpenAI or another service, and paste your API key. No restart needed.

If you'd rather keep a Claude key out of the dashboard, put it after `ANTHROPIC_API_KEY=` in `/etc/uhf13.env`
(`sudo nano /etc/uhf13.env`) and run `sudo systemctl restart uhf13`.

## Handy commands

| To… | Run |
|---|---|
| See what the station is doing | `journalctl -u uhf13 -f` (Ctrl+C to stop) |
| Restart it | `sudo systemctl restart uhf13` |
| Shut the Pi down safely | `sudo poweroff` (wait for the green light to stop, then unplug) |

## If something's off

- **`uhf13.local` not found:** use the Pi's IP address from your router's device list. Reserving that
  address in the router keeps it the same.
- **No picture:** check the HDMI cable is in the port next to the power socket, and the screen is on
  that input.
- **Video plays slowly or jumps:** the output mode is too heavy. In `/opt/uhf13/config/station.toml`,
  lower `--drm-mode=` (for example to `720x480@60`), then restart the station.
- **HDMI-to-coax converter for the CRT:** set `--drm-mode=720x480@60`, which is the CRT's own
  resolution, and restart.
- **Picture but no sound:** sound follows the HDMI port. If you're using the second port, change
  `vc4hdmi0` to `vc4hdmi1` in `--audio-device=…`, then restart.
- **Undo the boot changes:** the installer saved `cmdline.txt.before-uhf13` in `/boot/firmware`.
- **Never turn on composite** (`enable_tvout`) on a Pi 4 that uses HDMI: it switches HDMI off.
