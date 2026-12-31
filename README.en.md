# GateBridge — Telegram Gate Access Management

Manage gate access for individual Telegram users from one Windows computer. The bot checks each request, then uses ADB to tap the gate button in PalGate on LDPlayer. Guests use their own Telegram accounts. Only the host needs a signed-in PalGate account authorized to operate the gate.

[Русский](README.md) · [Telegram screenshots](README.md#скриншоты-telegram-и-mini-app) · [Download demo video · 32 s · Russian captions](https://raw.githubusercontent.com/Leeekeyl/GateBridge/main/docs/pallgate2-demo.mp4)

Keep the computer online. GateBridge shows whether it can send a command.

## Real-world usage

Over **56 days**, one installation logged **519 open commands** from **at least 12 Telegram accounts**. These anonymized totals count commands sent. The bot has no sensor to confirm the physical position of the gate.

## Try it offline

Download [gate_bot.py](gate_bot.py) and run it with Python 3.12.

```console
python gate_bot.py --demo --lang en
```

The owner grants a fictional guest free access. The simulator opens the gate once, then denies the next request after the owner revokes access. All demo data stays in memory. The demo skips local settings, Telegram, ADB and the emulator.

Add `--interactive` to choose actions. Try `1`, `2`, `3`, `2` to repeat the example, then `0` to exit. Omit `--lang en` for Russian.

## Set up the Windows host

1. Install Python 3.12 and LDPlayer. Enable ADB, install PalGate in the emulator, sign in and open the screen for your gate. The default device is `emulator-5554`, LDPlayer instance 0.
2. In PowerShell, run these commands from the project folder. Copy the example only on first setup.

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   Copy-Item config.example.json config.json
   ```

3. Edit `config.json`. Set `bot_token`, the owner's numeric Telegram `owner_id`, and `"language": "en"`. This changes the bot and Mini App language for everyone after a restart. Send `/start` again to refresh the keyboard. The default is Russian. Set `adb_path` and `ldconsole_path` if the executables are outside PATH.
4. Set `gate_button_text` or `gate_button_resource_id` to identify the button. To measure its position, run the commands below and click the center of the button **on the screenshot**.

   ```powershell
   $env:ADB_PATH = (Get-Content -Raw config.json | ConvertFrom-Json).adb_path
   .\.venv\Scripts\python.exe capture_tap.py
   ```

5. Save the measured `x_tap` and `y_tap` in `config.json`. Enable `allow_coordinate_fallback` only if you want the bot to tap when it cannot verify the screen. Measure again after changing the resolution or layout.
6. Run `.\.venv\Scripts\python.exe gate_bot.py` and send `/start` to your bot in Telegram.

The optional Mini App is disabled by default. Enabling `miniapp` can start a public tunnel. Review access settings before enabling it.

## Grant and revoke access

Have each guest send `/start` from their own Telegram account. As the owner, replace `ID` with the guest's numeric Telegram ID. Send each command separately.

| Command | Effect |
| --- | --- |
| `/adduser ID` | Add the guest to the access list. |
| `/sub ID free` | Grant free access without an expiry date. |
| `/removeuser ID` | Revoke access by removing the guest from the list. |
| `/users` | Check the current list. |

Repeat the first two commands for each guest. To grant 30 days instead of permanent access, use `/sub ID +30`. Blocking overrides membership. The bot checks access again after waiting for the device. Removing a guest preserves their subscription record. To clear free access too, send `/sub ID unfree`.

## Recovery

If a data file is unreadable, the bot tries its `.bak` copy. If both user lists fail, only the owner retains access. If both subscription files fail, the bot temporarily skips subscription checks for allowed users. Blocks still apply. Restore a valid backup and restart the bot. Keep configuration, logs and backups private.

## Tests and license

Run `.\.venv\Scripts\python.exe -X utf8 -m unittest discover -s tests -v`. [GitHub Actions](https://github.com/Leeekeyl/GateBridge/actions/workflows/access.yml) runs offline tests on Windows and Linux with simulated Telegram and device calls.

[MIT License](LICENSE)
