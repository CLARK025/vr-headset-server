# Protocol v1

JSON over HTTP on loopback; HTTPS for LAN. API has no cross-origin permission. Operator endpoints are always loopback-only.

## Operator (Bearer operator session token)

| Method | Path | JSON request |
|---|---|---|
| GET | /api/v1/operator/state | — |
| POST | /api/v1/operator/pair | `{"name":"Headset 01"}` |
| POST | /api/v1/operator/command | `{"devices":["device-id"],"action":"start","content":"demo"}` |
| POST | /api/v1/operator/revoke | `{"id":"device-id"}` |

Pair returns a one-time random code valid for 600 seconds. Operator passes it securely to one consenting device. Commands: start uses only known content ID `demo`; stop uses `content:null`. Entire group validated before queuing. Stop supersedes an unacknowledged start. State never returns device tokens.

## Device

`POST /api/v1/device/pair` with `{"code":"one-time code","model":"PICO 4 Ultra","simulated":true}`. Set simulated false only for actual client. Returns protocol version, ID and bearer token; retain in memory, do not log.

`POST /api/v1/device/poll` using device bearer token, roughly once per second:

```json
{"activity":"idle","battery":85,"ack":null}
```

Possible activity idle or demo; battery integer 0..100 or null. Returns server timestamp and pending command, or null. Example:

```json
{"command":{"id":"unique","group":"group-id","action":"start","content":"demo","issued_at":1700000000,"expires_at":1700000020},"server_time":1700000001}
```

Evaluate expiration relative to server_time; execute only known actions/content, and return ACK on next poll with real resulting activity:

```json
{"activity":"demo","battery":85,"ack":{"id":"unique","result":"ok"}}
```

Commands are delivered at least once until ACK, supersession, offline timeout or expiration; client must be idempotent by ID. An ACK from another device or stale ACK cannot clear a newer command. Pending expires after 20 seconds or 10 seconds offline. Local Demo fails closed when losing connectivity; behavior of unrelated applications is outside the protocol. Group queueing is not calibrated time synchronization.

HTTP 400 invalid input, 401 missing/expired authentication, 403 remote operator access or invalid code, 404 unregistered resource, 409 conflict/offline, 413 body size limit. No implicit retries of command creation; refresh state before retrying.

## Deliberate MVP limits

In-memory state, 32 registrations/invitations, 100 recent events, 8 KiB request body. No guest names needed: use inventory IDs. No user account data, no telemetry sent outside local network, no remote access. No OS-level command mechanism or generic launch intents. Restart revokes all tokens and pending commands. Operator removes orphaned registrations after clients locally opt out.
