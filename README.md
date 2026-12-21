# retrosms

An HTTP front end for a GSM modem: anything that can POST JSON can send an SMS.
Alertmanager gets an endpoint of its own that reads its webhook payload
directly; every other client uses the generic one.

Developed against a Huawei E352b — a 3G stick whose board reports itself as an
E303s-2. Any modem gammu supports should work, but that is the only one it has
been run against.

The modem is driven through [gammu](https://wammu.eu/gammu/), a library that
speaks AT commands to phones and modems, and its Python binding python-gammu.
Alpine ships no current libGammu, so the image builds it from a release
tarball.

## How it works

One thread owns the gammu connection, because a gammu connection cannot be
shared between threads and a serial modem holds one conversation at a time.
Request threads hand work to it and wait for the answer, so **200 means the
modem accepted the message** — not that it was queued. Anything else is a 5xx,
which Alertmanager retries by itself.

Between jobs that same thread drains modem memory. This is not housekeeping:
the Huawei E352b stores 20 messages and silently stops receiving once full, so
every message is logged, archived and then deleted.

## API

All sending endpoints take `Authorization: Bearer <token>` and address a
*group*, never a number. Phone numbers live in the gateway's configuration and
clients never learn them.

| Endpoint | Purpose |
|---|---|
| `POST /message/<group>` | `{"text": "..."}` — any client that speaks JSON |
| `POST /alertmanager/<group>` | Alertmanager's own webhook payload |
| `GET /healthz` | Signal and registration, refreshed from the modem |
| `GET /metrics` | Prometheus exposition |

Responses: `200` sent, `400` empty text, `401` bad token, `403` group not
allowed for this client, `404` unknown group, `413` text too long, `429` rate
limited, `502` the modem refused it, `503` no usable modem.

Nothing beyond that is required of a client — a shell script is enough:

```sh
curl -fsS -X POST https://retrosms.example/message/admin \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"text": "water on the bathroom floor"}'
```

### Example: openHAB

Needs openHAB 3 or newer; the 2.5 HTTP actions have no header support:

```java
val headers = newHashMap("Authorization" -> "Bearer " + token)
sendHttpPostRequest(url, "application/json", '{"text":"Water on the bathroom floor"}', headers, 5000)
```

In JS scripting build a real Java `HashMap`; a JS object literal may not
convert.

## Configuration

See `config.example.yaml`. Mounted at `/etc/retrosms/config.yaml`, or point
`RETROSMS_CONFIG` elsewhere. Tokens are stored as SHA-256 hashes:

```sh
printf '%s' "$TOKEN" | sha256sum
```

The gateway refuses to start with no clients, a client allowed no groups, a
number that is not in international form, or a token that is not a hash.

## Running the tests

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

That covers everything but the two modules needing python-gammu, which is
compiled against the libGammu built in the image; they skip themselves when it
is missing. To run those as well:

```sh
docker build --target test .
```

The `test` stage runs the whole suite against the same libGammu the final
image carries, and the build fails if a test does. What it adds is
`test_e2e_dummy.py`, which drives the gateway against gammu's dummy phone — a
directory libGammu reads and writes real SMS backup files in. The worker
thread, its queue, the encoder, the inbox sweep and the archive are all the
production code there; only the radio is missing.

## Why SMS

To get notifications out of a smart home and a home lab when the internet
cannot carry them: during the mobile-internet shutdowns that have become
routine in Russia, and at a countryside house where connectivity is poor at the
best of times.

## The name

A few ten-year-old 3G modems were lying around the house doing nothing. This
project is what put them back to work — hence `retro`.

## Licence

Apache-2.0. Parts derive from
[sms-gammu-gateway](https://github.com/pajikos/sms-gammu-gateway) and its
maintained fork [bnutzer/sms-gammu-gateway](https://github.com/bnutzer/sms-gammu-gateway);
see `NOTICE`.
