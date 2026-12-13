# LinknLink Local (eRemote)

A Home Assistant integration that controls a **LinknLink eRemote / eRemote HA** IR blaster
directly over your LAN. No LinknLink cloud, no MQTT, and no vendor app after setup.

It gives you:

- **`infrared.<name>_ir_emitter`** on HA's native `infrared` platform, so
  [HAIR](https://github.com/DAB-LABS/HAIR) and anything else built on that platform can send through
  the eRemote.
- **`infrared.<name>_ir_receiver`**, a windowed *capture device* that follows HAIR's
  [receiver contract](https://github.com/DAB-LABS/HAIR/blob/main/docs/receivers.md), with
  **`switch.<name>_ir_capture`** to open and close the window. The eRemote can only hear IR while
  it is in learn mode, so HAIR opens a 30-second window when it needs to listen.
- **`remote.<name>`**, used the same way as HA's Broadlink integration: `remote.learn_command`,
  `remote.send_command` and `remote.delete_command`.

This is an independent asyncio implementation of the device's Broadlink-derived local
protocol. It does not depend on the `linknlink` PyPI package.

## Supported devices

| Model      | Device type | Tested |
| ---------- | ----------- | ------ |
| eRemote HA | `0xac90`    | yes    |
| eRemote    | `0xac99`    | no     |

Only IR is supported. RF and the BLE sensor relay are not.

## Before you start

1. Set up the eRemote on Wi-Fi with the LinknLink app.
2. In the app, turn **Lock** off for the device. **This can take up to a minute to reach the
   device**. Until it does, setup fails with "device is locked". A factory reset turns Lock
   back on.
3. Give the eRemote a fixed IP address (a DHCP reservation). The device and Home Assistant
   can be on different subnets as long as UDP port 80 is routed between them.

## Install (HACS)

1. HACS → ⋮ → **Custom repositories** → add `https://github.com/sjfehlen/linknlink-local`,
   type **Integration**.
2. Download **LinknLink Local (eRemote)** and restart Home Assistant.
3. Settings → Devices & services → **Add integration** → *LinknLink Local*, then enter the IP.

To change the IP later, use **Reconfigure** on the integration entry.

## Using it with HAIR

1. After adding the integration, open HAIR. The eRemote's emitter and receiver are picked up
   automatically.
2. **Sending:** pick the *eRemote HA IR emitter* as the emitter for a HAIR device.
3. **Learning:** on HAIR's Sniffer, press the eRemote's receiver pill to open a capture window,
   then press buttons on your remote. Each captured button shows up in the Sniffer. The window
   stays open for 30 seconds, or until you close it.

The eRemote hears one button press at a time and re-arms between presses, so press buttons
about a second apart.

## Using the remote entity

Learn a button. A notification asks you to press it, and you have 30 seconds:

```yaml
action: remote.learn_command
target:
  entity_id: remote.eremote_ha
data:
  device: tv
  command: [power, volume_up, volume_down]
```

Send it:

```yaml
action: remote.send_command
target:
  entity_id: remote.eremote_ha
data:
  device: tv
  command: volume_up
  num_repeats: 3
  delay_secs: 0.3
```

You can also send a raw Broadlink-format code with `command: b64:JgBQAAAB...`. Codes from
HA's Broadlink integration work here as well.

The learned commands are listed in the entity's `learned_commands` attribute. They are stored
in `/config/.storage/linknlink_local_codes_<mac>` and survive restarts and updates.

Turning the remote entity **off** makes it ignore `send_command`, for example while you're away.

## Troubleshooting

- **"device is locked"**: Lock is on in the app, or the change hasn't reached the device
  yet. Wait a minute and retry.
- **Learning times out**: point the remote straight at the eRemote from close range and
  press the button once. If it misses, run `learn_command` again.

## Development

```bash
pip install pytest-homeassistant-custom-component
pytest
```

The tests run the protocol, the config flow and the remote entity against a fake eRemote
(`tests/fake_device.py`) on loopback UDP.

## License

MIT. Protocol constants come from the MIT-licensed
[python-broadlink](https://github.com/mjg59/python-broadlink) and
[python-linknlink](https://github.com/xuanxuan000/python-linknlink) projects.
