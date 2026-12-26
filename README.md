# Ecovacs GOAT Open API – Simple Mode

This custom integration connects a GOAT robotic lawn mower from [Ecovacs](https://www.ecovacs.com) to Home Assistant. It uses the official Ecovacs Open API (Open Platform / MCP endpoints), so you see what the mower is doing and can start it, pause it, and send it home from dashboards and automations.

This version is intentionally conservative:

- Start, resume, pause, and return-to-base controls
- Working-status polling (`GetWorkState`)
- One problem binary sensor for dashboard alerts
- No experimental commands; return-to-base uses the documented Open API command
- No external Python requirements
- Cloud polling only

## Use cases

- Start the mower when it suits you, for example only on dry days or while nobody is in the garden.
- Pause it as soon as somebody opens the garden gate.
- Get a notification when Ecovacs reports a problem.

> [!WARNING]
> The mower has blades. An automation that pauses it is no replacement for the safety functions of the mower: every command goes through the Ecovacs cloud and can be late or fail.

## Supported devices

- **Known to work**: GOAT A1600 RTK.
- **May work**: other GOAT models that the Ecovacs Open API lists for your API key. They are untested, and their device page shows the model GOAT A1600 RTK as well.
- **Not supported**: Ecovacs vacuums and window cleaners. The core integration [Ecovacs](https://www.home-assistant.io/integrations/ecovacs/) is made for these.

<!-- ha-marketplace:exclude-start -->

## Installation

Home Assistant 2026.12 or newer is required.

1. Add this repository as a custom repository of the type *Integration* in the Marketplace (HACS) and install **Ecovacs GOAT Open API**. Or copy `custom_components/ecovacs_goat_openapi` into the `custom_components` folder of your configuration.
2. Restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

## Setup

### Prerequisites

1. The mower is set up in the Ecovacs app and online.
2. You have a server AK (access key) from the Ecovacs Open Platform, <https://open.ecovacs.com>, created with the same Ecovacs account.

### Add the mower

1. Go to **Settings** > **Devices & services** and select **Add integration**.
2. Search for **Ecovacs GOAT Open API** and fill in the form:

| Field | Meaning |
| --- | --- |
| **API key / AK** | The server AK from the Ecovacs Open Platform. A pasted URL that contains it works, too. |
| **API host** | The host of the Open API. Keep `https://open.ecovacs.com` unless Ecovacs gave you another one for your region. |
| **Device** | Only shown if the account has several devices: the mower to add. Add the integration once per mower. |

There are no further options. To change the key or the host, or to enter the new name after you renamed the mower in the Ecovacs app, open the menu of the entry and select **Reconfigure**. Entities and history are kept. If Ecovacs rejects the key, Home Assistant asks for a new one.

## Entities

- `lawn_mower.<nickname>` supporting `START_MOWING`, `PAUSE`, and `DOCK`
- `binary_sensor.<nickname>_fehler` (**Error**): on when Ecovacs reports a problem
- `sensor.<nickname>_fehlergrund` (**Error reason**): the reported problem, or `OK`
- `sensor.<nickname>_mahstatus` (**Mowing state**): a German text with the raw code, such as `Mähen (s)`
- `sensor.<nickname>_ladestatus` (**Charging state**): a German text with the raw code, such as `Lädt in Station (sc)`
- diagnostic API/raw sensors: **API status** (`ok` or `api_error`) and **Raw work state**, which is disabled by default and contains the last answer as attributes

The entity IDs above are those of a German installation. With another language they are named accordingly.

States of the mower:

| State | Meaning |
| --- | --- |
| `mowing` | It mows, drives to a position, or maps. Up to 90 seconds after a confirmed start this is assumed until Ecovacs reports it. |
| `paused` | The task or the way home is paused. |
| `returning` | It is on its way to the station. |
| `docked` | It charges, or has not left the station since it last charged. |
| `idle` | The task ended outside of the station. |
| `error` | Ecovacs reports a problem, see **Error reason**. |

## Data updates

The integration polls the Ecovacs cloud every 60 seconds and right after each command. An interval you set in version 0.3.1 or older is still used, but it can no longer be changed in the UI. [Define your own polling interval](https://www.home-assistant.io/common-tasks/general/#defining-a-custom-polling-interval) if you need another one.

If the cloud or the mower cannot be reached, the last state is kept for 10 minutes. After that, all entities are unavailable until the mower answers again.

## Service

Command mapping:

- Start: `Clean` / `s`
- Resume: `Clean` / `r`
- Pause: `Clean` / `p`
- Return to base: `Charge` / `go-start`

You can use the standard Home Assistant lawn mower service:

```yaml
action: lawn_mower.start_mowing
target:
  entity_id: lawn_mower.<nickname>
```

Pause and dock use the standard `lawn_mower.pause` and `lawn_mower.dock` actions in the same way.

The integration also has actions of its own:

| Action | What it does |
| --- | --- |
| `ecovacs_goat_openapi.start_mowing` | Starts the mower or resumes a paused task |
| `ecovacs_goat_openapi.pause_mowing` | Pauses the mower |
| `ecovacs_goat_openapi.return_to_base` | Sends the mower to its station |
| `ecovacs_goat_openapi.refresh` | Reads the state now |

```yaml
action: ecovacs_goat_openapi.start_mowing
```

With a single mower they need no data. Otherwise, say which mower you mean:

| Data | Meaning |
| --- | --- |
| `target` | The mower as entity or device, or an area, floor, or label that contains it |
| `config_entry_id` | Optional: the ID of the config entry of the mower |
| `nickname` | Optional, not for `refresh`: the name of the mower in the Ecovacs app. Selects one of several entries. Without a target and with a single entry, it can also be another mower of the same account. |

All actions fail with an error if Ecovacs rejects the command, reports the mower as offline, or does not confirm the command. In the last case the mower may have received it anyway, so look at the mower.

Home Assistant skips unavailable entities in the standard `lawn_mower` actions without an error. The actions of this integration always send the command and report the result.

## Examples

Pause the mower when the garden gate opens:

```yaml
alias: Pause the mower when the garden gate opens
triggers:
  - trigger: state
    entity_id: binary_sensor.garden_gate
    to: "on"
conditions:
  - condition: state
    entity_id: lawn_mower.goat
    state: mowing
actions:
  - action: ecovacs_goat_openapi.pause_mowing
    target:
      entity_id: lawn_mower.goat
```

Send a notification when the mower has a problem:

```yaml
alias: Mower problem
triggers:
  - trigger: state
    entity_id: lawn_mower.goat
    to: error
actions:
  - action: notify.notify
    data:
      message: "{{ state_attr('lawn_mower.goat', 'error_reason') }}"
```

## Known limitations

- Everything goes through the cloud of Ecovacs. There is no local control.
- State changes are seen up to a minute late.
- The Open API has no documented field for mower errors. The problem sensor evaluates everything in the answer that looks like an error, so it can miss a problem.
- Stopping without going home, zones, schedules, cutting height, battery level, and maps are not available.
- After a restart of Home Assistant, a mower that was stopped on the lawn is shown as `docked` until it moves or charges, because Ecovacs may report a full battery in the station in the same way.
- The Open API identifies a mower only by its nickname. After you rename it, use **Reconfigure**.
- The texts of the mowing and charging state are always German, so that existing automations keep working.

## Troubleshooting

**The form shows "API key was rejected by Ecovacs."** Check that you copied the complete server AK, and that it was not deleted in the Ecovacs Open Platform.

**The form shows "No devices found for this API key."** The key belongs to an account without a mower. Create the key with the account you use in the Ecovacs app.

**All entities are unavailable.** Check in the Ecovacs app whether the mower is online. If it is, look at **Settings** > **System** > **Logs**. After you renamed the mower in the app, use **Reconfigure**.

**An action reports that the command was not confirmed.** The connection failed while the command was sent. Look at the mower or wait for the next state before you repeat it.

For an issue, add the diagnostics of the entry (menu of the entry > **Download diagnostics**). The API key and the usual fields for serial numbers and positions are removed from them, the name of the mower is not. Have a look at the file before you publish it.

## Removal

1. Go to **Settings** > **Devices & services** > **Ecovacs GOAT Open API**, open the menu of the entry, and select **Delete**.
2. Remove the integration in the Marketplace (HACS), or delete the folder `custom_components/ecovacs_goat_openapi`, and restart Home Assistant.
3. Delete the AK in the Ecovacs Open Platform if nothing else uses it.
