# retrosms

An HTTP gateway for sending SMS through a GSM modem. Anything on the local
network that can POST JSON can send a message.

It is made for alerts: from Alertmanager, from a smart home, from a script.
The gateway and its clients need no internet connection, only a mobile
network for the modem.

## Features

- **A simple API.** One POST with a token and a text sends a message.
- **Alertmanager support.** An endpoint reads Alertmanager's own webhook
  payload. Each group of readers can have its own text template.
- **Groups, not numbers.** A client names a group. Phone numbers stay in the
  configuration, and a leaked token reaches only the groups it is allowed.
- **An honest answer.** `200` means the modem accepted the message, not that
  it was queued. Anything else is an error, and a client can retry.
- **Limits.** An hourly limit for each client and a daily limit for the
  gateway, so an alert loop cannot run up a bill.
- **Incoming messages are kept.** Each one is logged, and archived when an
  archive is set, so modem memory never fills up.
- **Monitoring.** A health check and Prometheus metrics for signal and
  network registration.
- **A locked-down image.** It needs no root, no capabilities and no writable
  filesystem.

## Quick start

You need Docker, a GSM modem that [gammu](https://wammu.eu/gammu/) supports,
and a SIM that does not ask for a PIN.

1. Make a token and its hash. The token is for the client, the hash is for
   the configuration.

   ```sh
   TOKEN=$(openssl rand -hex 32)
   printf '%s' "$TOKEN" | sha256sum
   ```

2. Write `config.yaml` with the modem, one group and one client:

   ```yaml
   modem:
     device: /dev/serial/by-id/usb-HUAWEI_HUAWEI_Mobile-if03-port0

   groups:
     admin:
       - '+9991234567'

   clients:
     - name: homeserver
       token_sha256: '<the hash from step 1>'
       groups: [admin]
   ```

3. Start the gateway:

   ```sh
   DEVICE=/dev/serial/by-id/usb-HUAWEI_HUAWEI_Mobile-if03-port0

   docker run -d --name retrosms \
       --device "$DEVICE" \
       --group-add "$(stat -L -c %g "$DEVICE")" \
       --read-only --cap-drop ALL \
       -v "$PWD/config.yaml:/etc/retrosms/config.yaml:ro" \
       -p 5000:5000 \
       ghcr.io/vesch/retrosms:main
   ```

4. Check that the modem is on a network, then send a message:

   ```sh
   curl -fsS http://localhost:5000/healthz

   curl -fsS -X POST http://localhost:5000/message/admin \
        -H "Authorization: Bearer $TOKEN" \
        -H 'Content-Type: application/json' \
        -d '{"text": "Hello from retrosms"}'
   ```

   The answer is `{"group":"admin","recipients":1,"status":"sent"}`.

If the gateway does not start, `docker logs retrosms` says what is wrong with
the configuration or the modem.

## API

| Endpoint | Token | Purpose |
|---|---|---|
| `POST /message/<group>` | required | Sends `{"text": "..."}` — for any client that speaks JSON |
| `POST /alertmanager/<group>` | required | Sends Alertmanager's own webhook payload as text |
| `GET /healthz` | no | Signal and registration, measured after every inbox sweep |
| `GET /metrics` | no | Prometheus exposition |

The token goes in the header `Authorization: Bearer <token>`. `<group>` is
the name of a group from the configuration; no endpoint accepts a number.

The text of `/message` can be up to 700 characters; a longer one is refused
with `413`. An Alertmanager message is cut instead, see below. The answers:

| Code | Meaning |
|---|---|
| `200` | The modem accepted the message for every number of the group |
| `400` | Bad body or empty text |
| `401` | Bad token |
| `403` | The group is not allowed for this client |
| `404` | Unknown group |
| `413` | The text is too long |
| `429` | Rate limited |
| `502` | The modem refused the message |
| `503` | No usable modem |
| `504` | The modem did not finish in time; the message may still go out |

## Alertmanager

Point a webhook receiver at the group that should get the alerts:

```yaml
receivers:
  - name: sms-admin
    webhook_configs:
      - url: https://retrosms.example/alertmanager/admin
        http_config:
          authorization:
            credentials: <token>
```

Alertmanager retries a `5xx` by itself, so an alert waits for a modem that is
down. It does not retry a `429`: an alert over the limit is lost.

The text is built from the name of each alert, its `instance` and its
`summary`:

```
[FIRING 2] Leak bath: water on the floor; HostDown web01.example
```

### A text of its own for a group

The built-in format suits the people who wrote the alerts. Other readers
should not have to know what an alert is. `alert_templates` in the
configuration gives a group its own
[Jinja](https://jinja.palletsprojects.com/templates/) template:

```yaml
alert_templates:
  home: |
    {% for alert in alerts %}
    {{ 'Over: ' if alert.status == 'resolved' }}{{ alert.annotations.summary or alert.labels.alertname }}
    {% endfor %}
```

With that, the group `home` gets one line for each alert, and `admin` keeps
the built-in format:

```
Water on the bathroom floor
Over: DoorOpen
```

The template gets the notification as Alertmanager sent it: `status`,
`alerts` with the `labels` and `annotations` of each, `commonLabels` and the
rest. The Alertmanager documentation lists every field under
[webhook_config](https://prometheus.io/docs/alerting/latest/configuration/#webhook_config).

Three rules keep a template from losing an alert:

- A label or annotation that an alert lacks renders as nothing.
- A template with a syntax error stops the gateway when it starts.
- When a template fails later or gives no text, the message goes out in the
  built-in format, and the log says why.

An Alertmanager message is never refused for its length. It is cut at 201
characters, in either format, so that an alert storm cannot become a long and
expensive message. That is three parts of non-ASCII text, or two of ASCII.

## Other clients

A shell script is enough; see the `curl` call in the quick start.

### openHAB

Needs openHAB 3 or newer; the 2.5 HTTP actions have no header support:

```java
val headers = newHashMap("Authorization" -> "Bearer " + token)
sendHttpPostRequest(url, "application/json", '{"text":"Water on the bathroom floor"}', headers, 5000)
```

In JS scripting build a real Java `HashMap`; a JS object literal may not
convert.

## Configuration

`config.example.yaml` shows every key with its default and marks the required
ones. The gateway checks the file when it starts and refuses to run with a
wrong one.

| Variable | Purpose |
|---|---|
| `RETROSMS_CONFIG` | The configuration file; `/etc/retrosms/config.yaml` by default |
| `RETROSMS_DEVICE` | The modem device; replaces `modem.device` |
| `RETROSMS_LOG_LEVEL` | `INFO` by default |

What the main sections do:

- **`groups`** — the readers. Each group is a list of numbers in
  international form.
- **`clients`** — the senders. Each has a name, the hash of its token, the
  groups it may send to and an hourly limit.
- **`limits`** — the daily limit for the whole gateway. Limits count one
  message for each recipient.
- **`alert_templates`** — the text of Alertmanager messages for a group.
- **`archive_path`** — a directory for a copy of every message, sent and
  received.

## Running the image

- **The device.** Use the `/dev/serial/by-id/` path. The numbers in
  `/dev/ttyUSB0` depend on the order devices were plugged in.
- **The group.** `--group-add` gives the container the group that owns the
  serial device.
- **The archive.** There is none by default: an incoming message is written
  to the log and deleted from the modem. To keep a copy of every message, set
  `archive_path: /var/lib/retrosms/archive` and add a volume, because the
  root filesystem is read-only: `-v retrosms-archive:/var/lib/retrosms`.
- **TLS.** The gateway speaks plain HTTP. Put a reverse proxy in front of it
  when a client is on another host, or the tokens travel in the clear.

To build the image yourself: `docker build -t retrosms .`

Every image CI pushes has a build attestation. It proves that the image was
built by this repository's CI, and from which commit:

```sh
gh attestation verify oci://ghcr.io/vesch/retrosms:main --repo vesch/retrosms
```

## Monitoring

`GET /healthz` answers `200` when the modem is registered on a network and
`503` when it is not. It needs no token.

`GET /metrics` has, among others:

| Metric | Meaning |
|---|---|
| `retrosms_modem_connected` | 1 when the connection to the modem is up |
| `retrosms_network_registered` | 1 when the modem is registered on a network |
| `retrosms_signal_percent` | Signal quality |
| `retrosms_messages_sent_total` | Messages the modem accepted, by group |
| `retrosms_rejected_total` | Requests the gateway refused, by reason |

A gateway that sends nothing looks the same whether it is healthy or broken,
so alert on the first two.

## Modems

Any modem gammu supports should work. The gateway was developed against a
Huawei E352b — a 3G stick whose board reports itself as an E303s-2 — and that
is the only one it has been run against.

- The SIM must not ask for a PIN: turn the PIN request off in a phone first.
- A modem often has several serial ports, and not all of them answer AT
  commands. On the E352b it is `if00` and `if03`.

## How it works

One thread owns the gammu connection, because it cannot be shared between
threads and a serial modem holds one conversation at a time. Request threads
hand work to it and wait for the answer. That is why `200` can mean that the
modem accepted the message.

Between jobs that same thread empties modem memory, because a modem stops
receiving when its memory is full, and some hold very little: the Huawei E352b
stores 20 messages. Every incoming message is logged, archived and then
deleted.

## Development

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

`AGENTS.md` has the rules for the code, the text and pull requests.

## Background

The gateway was written to get notifications out of a smart home and a home lab
when the internet cannot carry them: where mobile internet is shut down for
days at a time, and at a countryside house where connectivity is poor at the
best of times.

A 3G modem from the early 2010s was lying around the house doing nothing. This
project put it back to work — hence `retro`.

## Licence and credits

Apache-2.0.

Built on [gammu](https://wammu.eu/gammu/) and its Python binding python-gammu.
Parts derive from
[sms-gammu-gateway](https://github.com/pajikos/sms-gammu-gateway) and its
maintained fork [bnutzer/sms-gammu-gateway](https://github.com/bnutzer/sms-gammu-gateway);
see `NOTICE`.
