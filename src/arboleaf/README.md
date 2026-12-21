# Arboleaf scales on the Pi

Three systemd services on `rpi`, all deployed by `./deploy.sh` (rsync to
`~/.local/share/norcalisthenics/arboleaf`, then restart).

| Service | Script | Job |
|---|---|---|
| `pi_arboleaf_logger` | `arboreader.py` | Reads the CK10G kitchen scale over BLE (raw L2CAP/ATT, no BLE library). Records holds and desk-water sips. |
| `pi_arboleaf_dashboard` | `pi_arboleaf_dashboard.py` + `dashboard.html` | Web page on `http://rpi:8012`. Shows live weight and holds, runs water sessions, sends sips, records pantry container readings. |
| `pi_cs10e_logger` | `cs10e_probe.py` | Logs CS10E bathroom-scale weigh-ins to `cs10e-*-weights.csv`. |

## Kitchen scale data

- `/dev/shm/norcalisthenics-arboleaf-UID/state.json`: live frames, the
  current hold and battery level. Its `updated_at` is the logger heartbeat.
- `control.json` (same dir): written by the dashboard to make the logger let go
  of the scale so the phone app can connect.
- `~/.local/share/norcalisthenics/kitchen-scale/holds-YYYY-MM-DD.csv`: one row
  per hold, which is a run of stable frames. A row has `sip_ml`/`sip_id` when
  the hold ended a sip.
- `~/.local/state/norcalisthenics-arboleaf/settings.json`: the scale's
  auto-off timeout.

## Desk water (`water.py`)

Sips are only detected while a session is open. Start and stop it on the
dashboard.

On the HTTPS protein site in Chrome for Android, select **Enable NFC tags**,
scan a tag and name its container. Tap the recording container's tag
before taking it off the scale to end the session. Put the container back and
tap again. If its settled weight has changed by at least 2 g, choose a saved
weight to compare against. Start with the current weight, log the confirmed
drop and start, or keep recording off. After a re-tare, use the current
weight as the new anchor. A container's history shows its last three distinct
weights and offers an undo once a linked sip has synced.

1. Lift: the weight drops at least `LIFT_G` (30 g) below the last settled hold.
2. Return: a hold settles (`SETTLE_SECONDS` = 3) back on the scale.
3. Sip: the cup came back at least `MIN_SIP_G` (2 g) lighter than before the
   lift. The difference is logged as mL.

There's no time limit on a lift. A lifted cup is saved to `water-lifted.csv`,
so a refill survives scale power-offs and logger restarts. After a reconnect,
the empty-scale reading must be within `REZERO_G` (2 g) of what it was before;
otherwise the lift is dropped.

Files in `~/.local/state/norcalisthenics-arboleaf/`:

- `water-sessions.csv`: one row per session. The open session is the last row
  and has a blank `ended_at`.
- `water-outbox.csv`: sips not yet sent. The dashboard posts them every 5 s to
  the protein site's `POST /api/water-intake` (see the root `README.md`).
- `water-lifted.csv`: exists only while a cup is off the scale.
- `water-containers.json` and `water-weights-<tag>.json`: container names and
  recent settled weights. Tagged starts also store their confirmed anchor in
  `water-sessions.csv`.
- `water-bottles.json`: each desk-water bottle's empty weight and full amount,
  set on the protein site's Inventory tab. The Hydration tab draws the active
  bottle's water level from them and counts desk water in full bottles.

## Pantry containers (`containers.py`)

Pair a tag on the protein site (Chrome for Android) in either of two ways.

- Open a pantry item's edit panel (the ✎ beside its name) and tap the new tag.
- On the Inventory tab, select **Pair new tag** and tap the tag. Then tap
  **use for tag** on the pantry item it holds.

Add an optional note such as "IKEA jar" and an empty weight.

Weighing happens in the item's logged-amount panel (the ✎ on the right). With
**Enable NFC tags** on and no panel open, scanning a paired tag opens that
panel and weighs the container. Each later tap there
records the container's weight. A repeat tap on the same settled weight
returns the same reading. The site's Inventory tab lists every container.

A reading compares the container's settled weight with the empty scale before
it (any hold at least 5 g lighter, however brief), or, when the container never
left the scale since its last reading, with that reading. Both are differences,
so a re-tare, reset or power cycle doesn't change them. A scan before the
weight has held for 3 s gets "settling", and the site asks again each second.
If the scale read more than 2 g with the container off, the reading is kept
with a warning.

`container-readings.csv` (state dir) only grows. It holds pairings, updates,
readings and voids. The container list is rebuilt from it. Tags already used
for desk water are left to desk water.

The dashboard's KITCHEN tab lists every container under INVENTORY with its latest weight. Expand one to see its full history: each reading with its change, net weight, voided readings struck through, and the pairing. Each unvoided reading has a Void button; press it twice to void the reading. `GET /api/containers` serves it; the item name is the one the protein site sent with its last request about that container, kept in the ledger; the item key shows until one arrives.


## Debug tools

`pull_snoop.sh`, `trim_snoop.py` and `att_dump.py` pull and decode the phone's
Bluetooth HCI snoop log, to reverse-engineer what the Arboleaf app sends.
`cs10e_context.sh` tags the next 2 h of CS10E weigh-ins, for example
`post_workout`.
