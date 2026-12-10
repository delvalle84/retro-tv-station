# Putting UHF 13 on a Raspberry Pi

About 30 minutes, most of it waiting.

## What you need

- A **Raspberry Pi 4 or 5** and its own power supply. Developed and run daily on a Pi 4 through an HDMI converter. Pi 5 and
  composite support are written but haven't been tried on real hardware yet, so reports are welcome.
- A microSD card, 16 GB or more. It will be erased.
- Your films and shows on a **USB drive** (NTFS, exFAT or ext4), or on a [Jellyfin](https://jellyfin.org) server.
- Wi-Fi or an Ethernet cable.
- A way to connect the TV:

| Your TV | What goes between | The installer calls it |
|---|---|---|
| **Old TV, with a converter box** | Micro-HDMI cable, then an HDMI-to-coax (RF) converter, or HDMI-to-composite if the TV has a yellow socket | 1, `crt` |
| **Modern TV or monitor** | Micro-HDMI cable, straight in | 2, `hdmi` |
| **Old TV, without a converter** (Pi 4) | A 3.5 mm to yellow, red and white cable **wired for the Raspberry Pi**. Camcorder cables look the same but often aren't. The TV needs a yellow socket | 3, `composite` |

1 and 2 both use the Pi's HDMI port. The difference is the picture: an old TV gets one sized and shaped for its tube, a
modern one gets widescreen HD. With 3, the Pi turns its HDMI ports off. A Pi 5 has no composite jack, so use a converter.

A TV with only an antenna socket needs an HDMI-to-coax converter. Tune the TV to the channel set on the converter,
usually **3 or 4**. The "13" in UHF 13 is only the station's name, and you can change it.

## 1. Prepare the SD card

1. Install **Raspberry Pi Imager** from [raspberrypi.com/software](https://www.raspberrypi.com/software/).
2. Choose your Pi, then **Raspberry Pi OS (other) > Raspberry Pi OS Lite (64-bit)**. "Lite" has no desktop; the station draws
   straight to the TV.
3. Choose the SD card. Check its size so you don't erase another drive.
4. In the settings it offers, fill in:
   - Hostname: `retrotv`, or a name of your own, such as your station's call sign. It becomes the Pi's address: name it
     `wkrp` and the dashboard is at `http://wkrp.local`. Then use your name wherever this guide says `retrotv`.
   - A username and password. You'll need them in step 3.
   - Your Wi-Fi name and password
   - Your time zone. The schedule runs on the clock, so this matters.
   - Enable SSH, with password
5. Write it. If Windows then offers to format a disk, choose **Cancel**.

## 2. Connect everything

1. If the USB drive was used in Windows, eject it there with **Safely Remove** first.
2. Put the SD card and USB drive in the Pi. The blue USB ports are the fast ones.
3. Connect the TV. If you use HDMI, use the port next to the power socket.
4. Plug in the power and wait 2 minutes.

## 3. Install

On your computer, open Terminal (on Windows too) and connect, with the username you chose:

```
ssh yourname@retrotv.local
```

Type `yes` the first time, then your password. Nothing shows while you type it. Then paste:

```
curl -fsSL https://raw.githubusercontent.com/delvalle84/retro-tv-station/main/install.sh | sudo bash
```

It asks how the TV is connected and which USB drives to use. After 5 to 10 minutes the Pi restarts and the station comes on.

![The installer in a terminal: it checks the Pi, asks how the TV is connected, asks whether to use the USB drive, and ends with the dashboard's address](images/setup-install.webp)

You can [read the script](../install.sh) first; its opening lines list everything it changes. USB drives are opened read-only,
so the station can't change or delete your files.

## 4. Set it up from your phone

Open **http://retrotv.local**. A short list takes you through it: your films, the station's name, the picture on your TV and, if you
like, commercials and an AI director. Only the films are needed, and everything on it is in **Settings** too.

![A new station's home page. Films are ticked off; naming the station, adjusting the picture, adding commercials and connecting an AI are left](images/setup-start.webp)

If your films weren't found, choose **Change folders** or **Choose a folder**. USB drives are under `/mnt`.

<p align="center">
  <img src="images/setup-folder.webp" width="31%" alt="Choosing a folder on a phone: the films drive is open, with a Use this folder button">
  <img src="images/setup-picture.webp" width="31%" alt="The picture settings on a phone: black and white, auto picture, how widescreen fits and black bar trimming">
  <img src="images/setup-ai.webp" width="31%" alt="Connecting an AI on a phone: pick Claude, OpenAI or another service, paste a key and pick a model">
</p>

The station goes on the air within a minute of finding its first films. Reading a large drive for the first time can take 15 minutes
or more, and the rest of your library joins the schedule when that's done.

To get real breaks, add old commercials and station IDs. Put them in folders named `commercials` and `bumpers` on your drive.

**The dashboard has no login.** Anyone on your network can use it. Don't make it reachable from the internet.

## Later

**Updates:** when there's a new version, a dot appears on Settings and an **Update now** button at the top of that page. The new
version is tried against a copy of your data first. If it still doesn't start properly, the station goes back to the old one by
itself. The station asks GitHub once a day and sends nothing about you; to stop that, add `[updates]` and `check = false`
to `/opt/retrotv/config/station.toml`.

| To… | Run on the Pi |
|---|---|
| Add a USB drive, or fix a broken install | The same `curl …` line again. Your settings, library and schedule are kept |
| Change how the TV is connected | The same line with ` -s -- --output crt` at the end (or `hdmi`, or `composite`) |
| See what the station is doing | `journalctl -u retrotv -f` (Ctrl+C to stop) |
| Restart the station | `sudo systemctl restart retrotv` |
| Shut down before unplugging | `sudo poweroff`, then wait for the green light to stop |
| Remove it | The same line with ` -s -- --uninstall` at the end. Your files stay until you delete `/opt/retrotv` |

**Backup:** **Settings > System** has **Download backup**, one small file with your blocks, collections, schedule and settings. Keep a copy off the Pi,
because SD cards do fail. On a new card, install the station again, connect the drive and use **Restore** there. It finds your library folder
even if the drive has another name now. Video files aren't included, so copy anything you put in `/opt/retrotv/media` yourself, and
paste your AI and Jellyfin keys in again. The station also keeps a copy a day for a week, for undoing a mistake.

The version before the current one is kept in `/opt/retrotv/station.previous`.

## If something's off

- **`retrotv.local` not found:** use the Pi's IP address, from your router's device list.
- **No picture on an old TV:** is it on the converter's channel (3 or 4)? Is the HDMI cable in the port next to the power
  socket? Turn the converter and TV on first, then restart the Pi.
- **No picture at all, and composite was chosen by mistake:** HDMI is now off. Connect with `ssh` and run the install line with
  ` -s -- --output crt` or ` -s -- --output hdmi` at the end.
- **Picture but no sound:** sound goes out of the same port as the picture. Check the converter's audio and the TV's volume.
  With composite, the red and white plugs carry it.
- **The edges of the picture are cut off:** normal on a tube TV. Adjust the screen edge margin in Settings.
- **PAL TV, with a converter:** the station sends 720×480 at 60 Hz when the converter accepts it. If your TV needs 50 Hz, add
  `extra_args = ["--drm-mode=720x576@50"]` under `[playout]` in `/opt/retrotv/config/station.toml` and restart the station.
- **PAL TV, with composite:** add ` vc4.tv_norm=PAL` to the end of the single line in `/boot/firmware/cmdline.txt` and restart the Pi.
- **Video plays slowly or jumps:** a Pi 4 can't play every file. Very large 4K files and some HEVC and AV1 ones are too much for
  it. H.264 up to 1080p is fine.
- **A USB drive won't open:** plug it into Windows, use **Safely Remove**, and try again.

Anything set in `extra_args` in `station.toml` wins over what the station works out for itself.
