# Changes

## 1.7.1 — 2027-01-01

- Added bestin.refresh_lights for explicit Smart Home 2.0 reads. Pass a list of light entity IDs in lights. Groups are resolved through the loaded hub and each room is read once. Missing units, failed reads and unsupported devices fail the action.
- Adapted upstream zero-count recovery (dlxmax/ha-bestin-fork d171e0f) to recheck previously registered lighting groups during scheduled polls. Healthy groups retain their configuration.
- Concurrent reads and repeated manual requests within 10 seconds fail explicitly to avoid duplicate cloud traffic.

## 1.7.0 — 2026-12-18

- Set parent links at DeviceInfo construction and keep legacy compatibility.
- Guard elevator and lobby actions, report cloud health, and add optional MQTT refresh.
- Support advertised dimming groups and verified room lights off.
- Package the MIT-licensed ACOPS1206 Bestin Cloud companion separately for Smart Home 3.0.

## 1.6.0 — 2026-12-18

- Add optional Smart Home 2.0 account sign-in and password renewal.
- Use the reported ventilation unit, support per-room thermostats and surface rejected commands.
- Share 401 recovery for status reads, including the initial feature list. Never replay writes.
- Keep scheduled reads when dashboard refresh overlaps. Exclude elevator and lobby actions.
- Add monthly energy readings, away arming and opt-in vehicle events with a persistent checkpoint.
- Include a standalone BESTIN 3.0 diagnostic script outside the integration.
- Adapt selected upstream changes from dlxmax/ha-bestin-fork through c9e3dd2.

- Discover cloud 2.0 onepass lobby doors and add one open button per door.
- Reuse current session tokens and aliases; isolate discovery failures from other devices.
- Validate door responses, encode door IDs and never retry opening requests automatically.
- Add Korean/English labels, usage instructions and offline protocol/platform/runtime tests.
- Live door listing and opening have not been tested; no running HA was modified.

## 1.5.1 — 2026-11-19

- Fix the Smart Home 2.0 wallpad registration menu in Home Assistant.
- Complete registration when the verification response is not a JSON object, after validating the resulting login session.
- Use the upstream User-Agent for cloud device requests, elevator capability checks, and elevator calls.
- Verified in one household: wallpad registration, light state retrieval, and a down elevator call without a wallpad IP.

## 1.5.0 — 2026-11-17

- Register cloud 2.0 devices entirely in HA using wallpad verification.
- Add up/down elevator call buttons without a wallpad IP.
- Discover elevator support; unknown support defaults to disabled buttons.
- Preserve manual UUID setup, cloud device entities and legacy SSE sensors.
- Validate cloud responses, bound requests, refuse auth redirects and sanitize errors.
- Preserve HA startup retry/re-auth exceptions and close failed sessions.
- Add offline protocol, config-flow, runtime and button tests.

Household registration, device control and elevator operation have not been tested live. The official complex directory was verified read-only. See README for installation and limitations.
