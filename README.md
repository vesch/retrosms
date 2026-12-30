# retrosms

An HTTP front end for a GSM modem: anything that can POST JSON can send an SMS.
Alertmanager gets an endpoint of its own that reads its webhook payload
directly; every other client uses the generic one.

Developed against a Huawei E352b — a 3G stick whose board reports itself as an
E303s-2. Any modem gammu supports should work, but that is the only one it has
been run against.

The SIM must not ask for a PIN: turn the PIN request off in a phone first.

Built on [gammu](https://wammu.eu/gammu/) and its Python binding python-gammu.

## How it works

One thread owns the gammu connection, because it cannot be shared between
threads and a serial modem holds one conversation at a time. Request threads
hand work to it and wait for the answer, so **200 means the modem accepted the
message** — not that it was queued. Anything else is a 5xx, which Alertmanager
retries by itself.

Between jobs that same thread empties modem memory, because a modem stops
receiving when its memory is full, and some hold very little: the Huawei E352b
stores 20 messages. Every incoming message is logged, archived and then
deleted.

## API

All sending endpoints take `Authorization: Bearer <token>` and address a
*group*, never a number. Phone numbers live in the gateway's configuration and
clients never learn them. There is no endpoint that accepts a number, so a
stolen token reaches the groups that token is allowed and nowhere else.

| Endpoint | Purpose |
|---|---|
| `POST /message/<group>` | `{"text": "..."}` — any client that speaks JSON |
| `POST /alertmanager/<group>` | Alertmanager's own webhook payload |
| `GET /healthz` | Signal and registration, measured after every inbox sweep |
| `GET /metrics` | Prometheus exposition |

Responses: `200` sent, `400` bad body or empty text, `401` bad token, `403`
group not allowed for this client, `404` unknown group, `413` text too long,
`429` rate limited, `502` the modem refused it, `503` no usable modem, `504`
the modem did not finish in time and the message may still go out.

The text of an Alertmanager message is built from the name of each alert, its
`instance` and its `summary`: `[FIRING 1] Leak bath: water on the floor`. A
group can have a text of its own, for readers who should not have to know what
an alert is. `alert_templates` in the configuration gives a
[Jinja](https://jinja.palletsprojects.com/templates/) template for a group.
The template gets the notification as Alertmanager sent it:

```yaml
alert_templates:
  home: |
    {% for alert in alerts %}
    {{ 'Over: ' if alert.status == 'resolved' }}{{ alert.annotations.summary or alert.labels.alertname }}
    {% endfor %}
```

A message is cut at 210 characters. Non-ASCII text goes out at 70 characters
a part, so that is three parts. When a template fails or gives no text, the
message goes out in the built-in format.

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

## Running

```sh
DEVICE=/dev/serial/by-id/usb-HUAWEI_HUAWEI_Mobile-if03-port0

docker run -d --name retrosms \
    --device "$DEVICE" \
    --group-add "$(stat -L -c %g "$DEVICE")" \
    --read-only --cap-drop ALL \
    -v "$PWD/config.yaml:/etc/retrosms/config.yaml:ro" \
    -v retrosms-archive:/var/lib/retrosms \
    -p 5000:5000 \
    ghcr.io/vesch/retrosms:main
```

`--group-add` gives the container the group that owns the serial device. To
build the image yourself: `docker build -t retrosms .`

## Configuration

See `config.example.yaml`. The gateway reads `/etc/retrosms/config.yaml`, or
the file named by `RETROSMS_CONFIG`. Tokens are stored as SHA-256 hashes. To
make a token and its hash:

```sh
TOKEN=$(openssl rand -hex 32)
printf '%s' "$TOKEN" | sha256sum
```

The gateway checks the configuration when it starts and refuses to run with a
wrong one. `config.example.yaml` marks the required keys.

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

## Background

The gateway was written to get notifications out of a smart home and a home lab
when the internet cannot carry them: during the mobile-internet shutdowns that
have become routine in Russia, and at a countryside house where connectivity is
poor at the best of times.

A 3G modem from the early 2010s was lying around the house doing nothing. This
project put it back to work — hence `retro`.

## Licence

Apache-2.0. Parts derive from
[sms-gammu-gateway](https://github.com/pajikos/sms-gammu-gateway) and its
maintained fork [bnutzer/sms-gammu-gateway](https://github.com/bnutzer/sms-gammu-gateway);
see `NOTICE`.
