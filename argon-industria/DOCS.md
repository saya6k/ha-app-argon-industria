# Argon Industria

Support for the Argon ONE V5 case on a Raspberry Pi 5 running Home Assistant OS:

- **OLED**: clock, CPU/RAM/temperature, storage, and network pages.
- **Industria Zigbee module** (CC2652P): back up and flash Zigbee, Thread or
  Bluetooth LE firmware.

This app is experimental and is not affiliated with Argon40.

## Host setup

Both features need lines in `config.txt` on the boot partition, which an app
cannot change. With a screen and keyboard attached, type `login` at the `ha >`
prompt and edit `/mnt/boot/config.txt`. Add these lines at the end, under `[all]`:

```ini
# OLED
dtparam=i2c_arm=on
# Internal USB hub, for the Zigbee module
dtoverlay=dwc2,dr_mode=host
```

The OLED also needs the `i2c-dev` kernel module at every start:

```sh
echo i2c-dev > /etc/modules-load.d/i2c.conf
```

Then shut down, disconnect power completely, and start again. A reboot is enough
for the OLED, but not for the USB hub.

## Options

| Option | Default | Description |
| --- | --- | --- |
| `oled` | `true` | Use the OLED |
| `oled_pages` | all | `clock`, `system`, `storage`, `network`, in order |
| `oled_page_seconds` | `10` | Seconds per page |
| `oled_off_seconds` | `120` | Turn the OLED off after this time, `0` to keep it on |
| `oled_contrast` | `128` | Brightness, 0 to 255 |

The web UI shows a live preview of the OLED.

## Case button

A short press of the case's power button shows the next page, or turns the OLED
on again after it went off. Do not hold it: Home Assistant OS shuts down on a
long press.

The button may not work when the Raspberry Pi is powered by a PoE HAT: on the
Argon Industria PoE+ HAT, presses did not reach the Raspberry Pi.

## Flashing the Zigbee module

Open the app's web UI.

1. Stop everything that uses the module: ZHA, Zigbee2MQTT, or the OpenThread
   Border Router app.
2. Press **Check chip**. It restarts the module and changes nothing on it. If it
   fails, flashing will not work either.
3. Choose the firmware, keep the backup option on, and press **Flash**.

Only CP210x serial ports are listed, so that another radio is not erased by
mistake. If you have another CP210x device, check the serial number first.

Backups appear in the firmware list, so flashing one restores it. They are part
of this app's Home Assistant backup.

### Firmware

| Firmware | Source |
| --- | --- |
| Zigbee coordinator | [Koenkk/Z-Stack-firmware](https://github.com/Koenkk/Z-Stack-firmware), 20250321 |
| Thread RCP, 460800 baud | [jayofelony/ti-ot-rcp-cc2652p](https://github.com/jayofelony/ti-ot-rcp-cc2652p), a community build of TI's OpenThread source |
| Bluetooth LE controller (HCI) | [TI `host_test`](https://github.com/TexasInstruments/simplelink-ble5stack-examples), TI's prebuilt file |

All are builds for TI's `launchpad` board. **None is confirmed on the Argon
module**: with the wrong board variant, the module may start but have poor or no
radio range. You can upload another `.hex` file, or a full 360448-byte `.bin`.

Images that disable the serial bootloader are refused, because the module could
then no longer be flashed over USB.

### After flashing Thread firmware

In the OpenThread Border Router app, select the module's port, set the baud rate
to `460800`, and turn hardware flow control off.

### After flashing Bluetooth LE firmware

Home Assistant does not find the module by itself: the serial port must first be
attached to the host's Bluetooth stack, which this app does not do yet.

## Troubleshooting

- **"I2C is not enabled on the host"**: `/dev/i2c-1` does not exist. See
  [Host setup](#host-setup).
- **No module found**: the internal USB hub is off or the module is not seated.
- **The module did not enter its bootloader**: the reset wiring is not one the
  app knows. The firmware was not changed.
- **Writing failed**: the module stays in its bootloader. Flash again.
