# Metica Event Validator

Checks a game's Metica analytics events against its event-schema sheet while someone plays
on a phone connected over USB. A browser page shows each event as it arrives, a checklist
of which schema events have fired and whether they pass, and counts of errors and warnings.
When you stop, it writes an Excel report.

It works for any game whose Metica analytics code writes `[Monetization] [Metica] Log…Event`
lines to the device log (see [Log format](#log-format)). The game needs no changes, but those
lines usually exist only in a **development build** or with the game's debug logging turned on.

## Install

You need Python 3.11 or newer (or [uv](https://docs.astral.sh/uv/), which brings its own
Python), plus the log tool for each phone platform you test on. Then get this repository:
either **Code → Download ZIP** on GitHub and unzip it, or use `git clone`.

The double-click launchers set up a private environment in the repository's `.venv` folder
the first time they run, so nothing is installed system-wide. That first run needs internet
and takes about a minute. To update later, download or pull the new version and start it
again. If it stops starting after an update, delete the `.venv` folder.

### macOS

1. **Python.** Choose one:
   - `brew install uv`
   - Python 3.11+ from [python.org](https://www.python.org/downloads/macos/)
2. **Android phones:** the tool needs `adb`. If Unity with Android support is installed, it uses
   Unity's copy automatically. Otherwise run `brew install --cask android-platform-tools`.
3. **iPhones:** `brew install libimobiledevice`
4. **Start it:** double-click **`Start Metica Validator.command`**. The GUI opens in your
   browser at http://127.0.0.1:8765. Keep the Terminal window open while you use it; close
   it to quit.
   - The first time, macOS may refuse to open it ("unidentified developer"). Right-click the file →
     **Open** → **Open**.
   - If it opens as text instead, run `chmod +x "Start Metica Validator.command"` once in the folder.

### Windows

1. **Python.** Choose one:
   - `winget install astral-sh.uv`
   - Python 3.11+ from [python.org](https://www.python.org/downloads/windows/). Tick
     **"Add python.exe to PATH"** in the installer.
2. **Android phones:** the tool needs `adb`.
   - Install it with `winget install Google.PlatformTools`, or use Android Studio's SDK or a
     Unity install with Android support. The tool finds each of these automatically.
   - Some phones also need the maker's USB driver, such as the
     [Google USB Driver](https://developer.android.com/studio/run/win-usb) or Samsung's.
3. **iPhones (not tested on Windows):** install Apple's **Apple Devices** app (or iTunes) for the
   USB driver, and a Windows build of libimobiledevice with `idevicesyslog.exe` on PATH.
4. **Start it:** double-click **`Start Metica Validator.bat`**. The GUI opens in your browser
   at http://127.0.0.1:8765. Keep the console window open while you use it; close it to quit.
   - If Windows SmartScreen warns about the file, click **More info → Run anyway**.

### On the phone

- **Android:** enable **Developer options → USB debugging**, connect the cable, and accept the
  "Allow USB debugging?" prompt.
- **iPhone:** unlock the phone and tap **Trust** when asked.
- **The game itself:** use a development build, or turn on the game's debug logging.
  Otherwise the game writes no event logs.

### Command line instead of the launcher

```sh
# from the repository folder
uv venv .venv && uv pip install -e . --python .venv/bin/python     # macOS: once
uv venv .venv && uv pip install -e . --python .venv\Scripts\python.exe   # Windows: once
.venv/bin/mev gui                # macOS
.venv\Scripts\mev gui            # Windows
```

To install `mev` as a command that works from any folder, run
`uv tool install git+https://github.com/<org>/MeticaEventValidator`. Replace the URL with this
repository's.

## Using the GUI

1. **Event schema:** paste the game's Google Sheet link and press **Load**. The sheet must be
   shared as "anyone with the link can view". Or choose a downloaded `.xlsx`. The tool reloads the
   sheet every time you load it, and remembers it for next time.
2. **Rules profile (optional):**
   - **Generic** checks events against the sheet only. Use it for any game.
   - **Idle game example** adds renames, exact types and flow checks for an idle game with
     mini games and quests. Use it as a template for your own game.
   - **Custom rules .toml…** loads a rules file you wrote for another game (see below).
3. **Device:** pick the phone. **Refresh** looks for devices again. The options:
   - **Clear the device log first** empties the phone's log buffer before the capture starts.
   - **Include events already in the device log** also reads events logged before you pressed Start.
4. Press **Start capture**, then play the game. While it runs:
   - **Schema events** (left): every event on the sheet. Grey = not fired yet; green / amber /
     red = pass / warning / fail, with how many times it fired. Use the filter to show
     "Not fired yet" when you're hunting for missing events. Click an event to filter the feed.
   - **Live feed:** each event as it arrives. Click a row for its issues and full payload.
   - **Issues:** the same problem grouped together, with links to the events it occurred in.
   - **Flows:** cross-event checks, when the profile has them.
   - **Schema** and **Schema drift:** how the sheet was read, and where it disagrees with the rules.
5. Press **Stop & write report**, then **Download report (.xlsx)** or **Open session folder**.
   **Write report now** saves a report mid-capture without stopping.

**Validate a saved log…** runs an existing log file through the same checks. It accepts
`adb logcat`, `idevicesyslog`, or a plain Unity/Xcode console dump.

Each session gets a folder in `reports/` holding:
- `capture.log`: the raw device log
- `schema.xlsx`: the sheet the session was checked against
- `report.xlsx`: the report

Captures contain device and ad IDs, so `reports/` isn't committed to git.

The GUI only accepts connections from this computer.

## Command line

The GUI and these commands use the same checks:

```sh
mev capture android --schema "<sheet URL or .xlsx>" [--profile NAME | --rules my_game.toml]
mev capture ios     --schema …                       # Ctrl-C stops and writes the report
mev validate capture.log --schema … -o report.xlsx   # re-check a saved log
mev schema --schema …                                # show how the sheet is read, and the drift notes
mev devices                                          # attached devices, log tools, built-in profiles
```

Useful capture options:
- `--duration 600`: stop after 10 minutes instead of waiting for Ctrl-C.
- `--from-buffer` / `--clear`: Android only; include the log buffer, or empty it first.
- `--serial <id>` / `--udid <id>`: pick a device when several are attached.

Exit code: 0 = no errors, 1 = errors found, 2 = couldn't run.

## What it checks

Per event, against the sheet:

| severity | check |
|----------|-------|
| error    | required property missing; `null` value (Metica iOS drops events with nulls) |
| error    | wrong JSON type: int vs float vs string. The game's JSON writes `1.0` for a float and `1` for an int, so the difference is visible in the log |
| error    | type-lock: one property sent with different types during the session (Metica locks the type on first send) |
| error    | value outside a strict list (sheet properties whose examples are only yes/no, or lists from a rules file) |
| error    | event not on the sheet; an event that couldn't be read (bad JSON, NaN, cut off) |
| warning  | property not on the sheet; empty string; number out of a rules-file range |
| info     | value not among the sheet's example values (reported once per value) |

The base fields the analytics code adds to every event are also checked:
- `adid` and `appToken` are required.
- `abTest`, `abGroup` and `abTestStartDate` must be either all present or all absent.

**Coverage** lists every schema event that never fired during the session.

### How the sheet is read

The tool expects one tab with these columns:

`category | metica event name | parameter | value | other value(s) | comments`

- **A row with an event name but no parameter** starts that event.
- **Parameter rows** add properties to it.
- **Types are inferred from the example values.** A number formatted as a % or written with a
  decimal fraction is a float, other numbers are ints, and everything else is a string.
- **Every property on the sheet is required.**

## Rules profiles (per game)

A profile is a `.toml` file that adds what a sheet can't express. Built-in profiles live in
[`src/metica_validator/profiles/`](src/metica_validator/profiles/):

- `generic.toml`: the base fields only.
- `idle_game_example.toml`: a full example covering renames, types, value lists and flow checks.

To set up a new game, copy `idle_game_example.toml`, keep what applies, and load the copy with
**Custom rules .toml…** (or `--rules`). To have it appear in the profile list, put it in
`profiles/`. What a profile can set:

```toml
title = "My Game"
schema_url = "https://docs.google.com/spreadsheets/d/…"   # preloads the sheet

[event_aliases]                    # sheet name -> name the game sends
levelComplete = "levelCompleted"

[props.stagePercentage]            # every event that has this property
type = "float"                     # int | float | string | bool
min = 0.0
max = 1.0

[events.earnAsset.props.asset]     # one event's property
allowed = ["Gem", "Ticket"]        # strict list
# also: optional = true, allow_empty = true, required_when = { type = "Rewarded" }

[events.questCompleted.prop_aliases]
playTIme = "playTime"              # sheet typo -> name the game sends

[events.impression]
not_logged = ["placement"]         # sent to Metica but not printed in the log

[flows]                            # flow checks built for the example's event design
minigame_visit = true              # miniGameOpened → Started → Finished → Closed, ticketCount
quest = true                       # questStarted → Completed → Claimed, reward earnAsset
level_progress = true              # stagePercentage never goes backwards within a stage
balance = true                     # earn/spend balance = previous ± amount
balance_assets = ["Gem", "Ticket"]
```

Every rule that differs from the sheet is listed under **Schema drift**, so you can fix the sheet.

## Log format

The parser reads these lines. On device, both platforms log them through `Debug.Log`, so on Android they appear under the logcat tag `Unity`:

```
[Monetization] [Metica] LogCustomEvent: <eventName>
Properties: {"properties":{...}}
[Monetization] [Metica] LogImpressionEvent: <value>, <type>, <mediator>, <source>
Payload: {...}
[Monetization] [Metica] LogPurchaseEvent: <productId>, <currency>, <amount>, <status>
Payload: {...}
[Monetization] [Metica] LogSessionStartEvent | LogInstallEvent
Payload: {...}
```

The Unity stack-trace lines after each event are skipped. A payload that logcat splits across
entries is joined back together. If the log format changes, update `logparse.py`.

## Development

```sh
uv venv .venv && uv pip install -e '.[dev]' --python .venv/bin/python
.venv/bin/pytest
```

Code map:
- `logparse.py`: reads events out of the log
- `schema.py`: reads the sheet and the rules file
- `checks.py`: per-event checks
- `flows.py`: cross-event checks
- `engine.py`: the session, shared by the CLI and the GUI
- `report.py`: writes the .xlsx report
- `gui/`: the local web server and the page

## License

[MIT](LICENSE)
