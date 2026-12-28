# Desktop check, T3 Code 0.1.17

Date: 2026-12-28, before implementation step 6. The user's frontend choice and settings were not changed, and no message was sent.

## Read from the installed app (static evidence)

| Point | Result |
|---|---|
| Runtime | Electron 44.12.2, Chromium 152 |
| Page origin and policy | The origin is `<desktop scheme>://app`. `connect-src` allows `http:` |
| `Origin` header | The main window removes `Origin` and `Sec-Fetch-*` only for hosts that its policy does not preserve. Loopback hosts are in the preserved set according to the public guide |
| Local network permission of Chromium | The permission handler of the main window grants every permission except opening external applications |
| Setting | `customFrontend` is `{directory}` or `{server, publicKey}`. The app reads a missing or invalid value as "none" |

## Open (needs a running page in the user's desktop)

- [ ] Preflight and first request from `t3code://app` reach the bridge.
- [ ] A second renderer gets no credential, a replaced renderer ends the pairing, and the current one reconnects on a new port. Needs the Layer 2 helper.
- [ ] D8: a normal, a strict and a queued strict answer, submitted through the real composer in a separate test hub, pass the real reply and receiver checks.

These parts are reported to the coordinator. Static evidence and fixtures do not count as proof of them.

## Decision

All three checks are unproven and are a release condition of the Layer 2 frontend: it must not be released before each of
them has passed in the real desktop app. The coordinator decided this at the end of stage 2.
