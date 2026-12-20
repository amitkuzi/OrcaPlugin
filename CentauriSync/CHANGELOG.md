# Changelog

Version and date come from `PLUGIN_VERSION` / `RELEASE_DATE` in
`centauri_canvas_sync/centauri_canvas_sync.py` (the PEP 723 header carries the same version; a unit
test enforces it).

## 0.3.2 prerelease – 2026-12-20

- Fix [#5](https://github.com/amitkuzi/OrcaPlugin/issues/5): *Sync filaments* on a Centauri Carbon 2 failed with "The printer rejected the access code" after a successful **Test & preview**. OrcaSlicer keeps the access code it first stored for the device and does not refresh it from the preset for this agent. CentauriSync now remembers the code that **Test & preview** / setup confirmed for that printer and tries it, then the default `123456`, when the printer rejects the code Orca passes. If all are rejected, the message says what to do.
- Fix [#6](https://github.com/amitkuzi/OrcaPlugin/issues/6): the non-Carbon **Elegoo Centauri** and **Elegoo Centauri 2** presets are accepted. They use the Centauri Carbon and Centauri Carbon 2 protocols, and the agent reports the preset's own model (`Elegoo-C`, `Elegoo-C2`), so Orca does not offer to switch the preset.
- A printer that misses the discovery probe is no longer assumed to be a Centauri Carbon. The agent and **Test & preview** try the Centauri Carbon (keeping a saved 0.2.0 MainboardID), then the Centauri Carbon 2, and report why each failed.
- The setup reminder shown on preset selection can no longer raise into OrcaSlicer's event dispatch; a failure is only logged.
- `scripts/build_release.py --target windows-arm64` builds a Windows ARM64 *validation candidate* ZIP (same plugin file, plus `WINDOWS-ARM64.md`); it is not yet validated on native ARM64.

## 0.3.1 prerelease – 2026-11-29

- Save the default CC2 access code when a previously configured custom code is cleared.
- Keep the saved MainboardID for the same Centauri Carbon when upgrading from 0.2.0 and UDP discovery is silent.
- Close the previous connection before a replacement session reuses the CC2 MQTT client ID.
- Automated regression tests cover all three fixes. Hardware checks for this build are pending.

## 0.3.0 prerelease – 2026-11-28

Prerelease adding Centauri Carbon 2 support. The original plugin filename, package ID and agent ID remain unchanged for upgrades.

- CC2 CANVAS trays are read over the printer's MQTT API (TCP 1883, user `elegoo`, access code as password, method 2005 `GetCanvasInfo`), the same API OrcaSlicer's ElegooLink device panel uses. Read-only: no other request is sent.
- The printer model is detected by UDP discovery (SDCP `M99999` on port 3000, CC2 method 7000 on port 52700) and remembered per host by setup. The agent reports `Elegoo-CC2` for a CC2, so OrcaSlicer no longer offers to switch to a Centauri Carbon preset.
- Setup accepts Centauri Carbon 2 presets, has an access-code field and writes a changed code to the preset's `printhost_apikey`. It refuses a preset of the other model when the host is known.
- Selecting a Centauri Carbon or CC2 printer preset that does not use the CANVAS agent shows a notification pointing to the setup, once per preset and session (`PresetSelected` lifecycle event). OrcaSlicer only allows preset edits from a running Script capability, so the setup is not opened automatically.
- A remembered printer identity is used only for its own host; a different host is detected afresh.
- Verified: unit tests against a mock MQTT printer, and OrcaSlicer 2.5.2 on Linux with one CC2 (firmware 02.01.01.13), where setup configured the preset and native Sync filled the four trays. Reconnects and the Centauri Carbon remain to be rechecked in OrcaSlicer.

## 0.2.0 prerelease – 2026-11-21

Prerelease. Mock-printer and upgrade fixtures passed. Real OrcaSlicer and physical printer verification are pending. Branding is now CentauriSync. The original plugin filename, package ID and agent ID remain unchanged for upgrades.

- Native Orca install and explicit settings-only backup/restore; no copied permission grants.
- Defensive WebSocket validation and bounded receive, unsupported commands fail without device writes.
- Separate optional CentauriSync Test side-loadable script uses synthetic data only.
- Author: https://amitkuzi.github.io/. License: AGPL-3.0-only, with upstream attribution in NOTICE.md. Hardware and firmware acceptance remain prerequisites for a stable release.


## 0.1.0 — 2026-11-21

First local build, for OrcaSlicer 2.5.1.

- Printer agent `elegoo-cc-canvas` ("Elegoo Centauri Carbon (CANVAS sync)"). It reads the CANVAS
  trays over SDCP v1 (`ws://<ip>:3030/websocket`, command 324) and publishes them as AMS data, so
  OrcaSlicer's own *Sync filaments* button sets each slot's type, colour and matching preset.
- Elegoo filament names map to the Elegoo presets (`OF…` filament ids). Other brands map to
  *Generic* by type. `filament_map.json` overrides a mapping.
- *Centauri CANVAS setup* window. It finds the printer (UDP 3000), tests it and previews the trays,
  then configures the current printer preset (`printer_agent` and `print_host`). It shows the
  version and date.
- Not included: printing and uploading. They stay with Elegoo's print host / upload.
