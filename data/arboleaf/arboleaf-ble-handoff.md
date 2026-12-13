# Arboleaf CS10E BLE protocol — handoff (2026-12-11)

## Device
- Arboleaf CS10E, 8-electrode. Advertises as `QN-Scale`, MAC `FF:07:00:15:C2:E0`.
- Manufacturer "Qing Niu Technology", firmware `V81.0`, battery 0x5F (95%).
- GATT:
  - `FFF0`: `FFF1` notify (scale -> app), `FFF2` write / write-no-response (app -> scale)
  - `AE00`: `AE01` write-no-response, `AE02` notify (never subscribed so far)
  - Standard 0x1800, 0x180A, 0x180F
- Ignore `N2WVG` (CB:31:76:63:F1:A4): a Matter device in pairing mode (service 0xFEAF), not the scale.

## Framing (QN / Yolanda, protocol type 0xFF "VA" family)
`[opcode][total length][protocolType=FF][payload...][checksum]`
checksum = sum of all prior bytes mod 256.

## Observed exchange (openScale 3.1.4 QNHandler, 11:58:49-50)
```
S->A 12 14 FF E0 C2 15 00 07 FF 22 0F 51 00 07 05 03 E0 6F EB AD   scale info, MAC reversed in [3..8], [10]=0F -> openScale uses /10
A->S 13 09 FF 01 10 00 00 00 2C                                     unit=kg, BIA on
A->S 02 09 B0 AE 32                                                 "time magic" (openScale extra)
S->A 14 0F FF 01 00 01 00 00 18 01 FD 08 01 01 44                   config ack
A->S 20 08 FF 09 B0 AE 32 C0                                        time sync (LE secs since QN epoch)
S->A 21 07 FF 01 5F 2B B2                                           ready, 5F = battery
A->S A0 0D 04 FE 00 00 00 00 00 00 00 00 AF                         ES-30M capture frame #1 (may touch user slots)
S->A A1 07 04 FE 01 07 B2                                           ack
A->S A0 0D 02 01 00 08 00 21 06 B8 04 02 9D                         hardcoded profile: id 01 00 08, male, age 33, 1720 mm, alg 04
S->A A1 07 02 01 00 00 AB                                           ack
A->S 22 06 FF 00 03 2A                                              stored-data query
(silence ~48 s: no 0x10 live weight, no 0x23 stored record, no disconnect)
```
Without any handshake (nRF Connect, subscribe only) the scale repeats the 0x12 frame every ~250 ms.

## Symptoms
- openScale and then the Arboleaf app both got stuck. The Arboleaf app had to "reconnect" before weights flowed. Reproduced twice.
- Suspect: openScale's ES-30M `A0` frames change scale user-slot state (openScale's own comment says the Renpho VA guest path exists to avoid selecting/deleting vendor-app user slots; the CS10E is routed to the non-Renpho path because its name is `QN-Scale`).

## Open questions (answer from the Arboleaf app btsnoop capture)
1. Which characteristic carries live/final weight: `FFF1` or `AE02`?
2. What `A0` frames does the official app send (user ID, profile layout)?
3. Layout of the final `0x10` frame (stable flag value, weight scaling, resistance pairs for 8 electrodes).
4. What does the app do on "reconnect" that un-sticks the scale?

## Answers (Pi probe `src/arboleaf/cs10e_probe.py`, 2026-12-11)
1. Weight and results arrive on `FFF1` (handle 0x0012). The `AE01`/`AE02` "pass" handshake is not needed.
2. The app sends `13 0A FF 01 10 00 00 02 00`, `20 09 FF [time] 98`, `A0 0D 04 FE`, `A0 0D 01 00 03 E8 ...`, `22 06 FF 00 05`, `A0 0D 02 02 03 E8 ...`, `A2 06 02 1E 69`. Replaying exactly that from the Pi gives weights and impedance.
3. `10 14 02 [00 settling / 01 stable] 11 [kg x100 BE] ...`. Impedance comes in `B1` (live) and `B4` (stored, ack with `B5 04 01`); see the channel notes in `cs10e_probe.py`.
4. openScale was not stuck: the scale sent weights, as `10 14 00 ...` (byte 2 = 00 with openScale's `13 09` config), and openScale ignored them.

## Impedance channels (confirmed)
Order in each 0.1 ohm block: LH20 LH100 RH20 RH100 LF20 LF100 RF20 RF100 T20 T100 (H hand, F foot, T torso; kHz).
- The scale measures all five segments at 20 kHz (LH, RH, LF, RF, T), then all five at 100 kHz, and zeroes everything after a contact failure.
- Left/right confirmed with a loose-grip test: loosening one hand dropped only that arm's value by 13-14 ohm (other arm within 2 ohm) and raised the torso 3-6 ohm.
- Details and data files: protocol comment in `src/arboleaf/cs10e_probe.py`.

## Reference
openScale QNHandler.kt: https://github.com/oliexdev/openScale/blob/master/android_app/app/src/main/java/com/health/openscale/core/bluetooth/scales/QNHandler.kt
