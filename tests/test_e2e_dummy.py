"""End to end against gammu's dummy phone.

The dummy phone is a directory. libGammu writes and reads real SMS backup
files there instead of driving a serial port, so everything below the HTTP
layer is the production path: the worker thread, its job queue, the real
libGammu encoder, the inbox sweep, the archive. Only the radio is missing.

Two details worth knowing before reading the fixtures. The connection is
called ``none``, not ``dummy`` -- gammu picks the dummy phone for connection
type ``GCT_NONE``. And a send leaves no trace in the phone directory, because
the dummy driver accepts a message and drops it; what proves a send happened
is the gateway's own outbox archive, written after libGammu reports success.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

gammu = pytest.importorskip("gammu")

from retrosms.api import create_app  # noqa: E402  (after importorskip)
from retrosms.config import Config, token_hash  # noqa: E402
from retrosms.limits import Limiter  # noqa: E402
from retrosms.modem import ModemWorker  # noqa: E402

TOKEN = "an-end-to-end-token"
NUMBER = "+9991234567"
SENDER = "+9997654321"


def eventually(predicate, timeout: float = 10.0, interval: float = 0.05):
    """Poll ``predicate`` until it returns something truthy, or give up.

    The sweep runs on the worker's own thread on its own schedule, so there is
    nothing to synchronise on from here. A generous timeout with a short
    interval keeps the test quick when it passes and honest when it fails.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = predicate()
        if found:
            return found
        time.sleep(interval)
    return None


def archived(folder):
    """Every record in one direction of the archive, oldest first."""
    if not folder.is_dir():
        return []
    return [json.loads(path.read_text(encoding="utf-8")) for path in sorted(folder.iterdir())]


@pytest.fixture
def phone(tmp_path):
    """A dummy phone, and a state machine for the test to act through.

    Initialising it here also creates the folder tree, so the gateway finds a
    well-formed phone the moment it connects.
    """
    directory = tmp_path / "phone"
    directory.mkdir()
    machine = gammu.StateMachine()
    machine.SetConfig(0, {"Device": str(directory), "Connection": "none"})
    machine.Init()
    try:
        yield machine, directory
    finally:
        machine.Terminate()


def build_config(directory, archive) -> Config:
    return Config.from_mapping(
        {
            "modem": {
                "device": str(directory),
                "connection": "none",
                # Fast enough that a test does not wait on it, slow enough
                # that the sweep is not the only thing the thread ever does.
                "receive_interval": 0.2,
                "send_timeout": 10.0,
            },
            "groups": {"admin": [NUMBER]},
            "clients": [
                {
                    "name": "tests",
                    "token_sha256": token_hash(TOKEN),
                    "groups": ["admin"],
                    "max_per_hour": 100,
                }
            ],
            "limits": {"max_per_hour": 1000, "max_per_day": 1000},
            "archive_path": str(archive),
        }
    )


def started(config, on_message=None) -> ModemWorker:
    """A worker connected to the dummy phone, or a failed assertion saying why."""
    worker = ModemWorker(config, on_message=on_message)
    worker.start()
    assert eventually(lambda: worker.connected), f"never connected: {worker.last_error}"
    return worker


@pytest.fixture
def gateway(phone, tmp_path):
    """The real worker thread and Flask app, pointed at the dummy phone."""
    _machine, directory = phone
    archive = tmp_path / "archive"
    config = build_config(directory, archive)
    worker = started(config)

    app = create_app(config, worker, Limiter(config))
    app.config.update(TESTING=True)
    try:
        yield app.test_client(), archive, worker
    finally:
        worker.shutdown()


def deliver(machine, text: str, number: str = SENDER) -> None:
    """Put a message in the phone's inbox, the way the network would."""
    machine.AddSMS(
        {
            "Text": text,
            "SMSC": {"Location": 1},
            "Number": number,
            "Folder": 1,
            "State": "UnRead",
            "Class": -1,
        }
    )


def auth():
    return {"Authorization": f"Bearer {TOKEN}"}


def test_a_posted_message_travels_through_libgammu(gateway):
    client, archive, _worker = gateway

    response = client.post("/message/admin", json={"text": "the pump is dry"}, headers=auth())

    assert response.status_code == 200
    assert response.get_json()["recipients"] == 1

    records = archived(archive / "outbox")
    assert [record["text"] for record in records] == ["the pump is dry"]
    assert records[0]["number"] == NUMBER


def test_cyrillic_survives_the_whole_path(gateway):
    """UCS-2 encoding happens inside libGammu, not in our code."""
    client, archive, _worker = gateway
    text = "Протечка в ванной"

    response = client.post("/message/admin", json={"text": text}, headers=auth())

    assert response.status_code == 200
    assert [record["text"] for record in archived(archive / "outbox")] == [text]


def test_an_arriving_message_is_archived_and_then_deleted(gateway, phone):
    """The sweep is the only thing keeping modem memory from filling up."""
    machine, _directory = phone
    _client, archive, _worker = gateway

    deliver(machine, "heater on")

    records = eventually(lambda: archived(archive / "inbox"))
    assert records, "the sweep never archived the message"
    assert records[0]["text"] == "heater on"
    assert records[0]["number"] == SENDER

    # Deleted from the phone, not merely read: the E352b holds 20 messages and
    # stops receiving once full, so a message that is archived but left behind
    # would be the bug this sweep exists to prevent.
    def inbox_is_empty():
        try:
            machine.GetNextSMS(Folder=0, Start=True)
        except gammu.ERR_EMPTY:
            return True
        return False

    assert eventually(inbox_is_empty), "the message was left in modem memory"


def test_an_arriving_message_is_archived_once(gateway, phone):
    """A delete that fails must not re-archive the same message every sweep."""
    machine, _directory = phone
    _client, archive, _worker = gateway

    deliver(machine, "garage door open")
    assert eventually(lambda: archived(archive / "inbox"))

    # Several sweeps' worth of waiting: a duplicate would show up as a second
    # file, since each archive record gets its own timestamped name.
    time.sleep(1.0)
    assert len(archived(archive / "inbox")) == 1


def test_healthz_reports_the_phone_as_registered(gateway):
    client, _archive, _worker = gateway

    response = client.get("/healthz")

    assert response.status_code == 200
    body = response.get_json()
    assert body["registered"] is True
    assert body["signal_percent"] == 42  # what the dummy phone always reports


# -- the incoming-message handler, which step 6 will hang commands off -------


def test_a_handler_may_answer_by_sms_without_deadlocking(phone, tmp_path):
    """The reason handlers do not run inline on the modem thread.

    An SMS command will want to reply -- "heater on" deserves an answer. Called
    inline from the sweep, ``send`` would queue a job and wait for the modem
    thread to run it, while the modem thread sat inside this handler: a
    deadlock broken only by the send timing out, once per message, forever.
    """
    machine, directory = phone
    archive = tmp_path / "archive"
    answered = threading.Event()
    seen = {}

    def handler(sms):
        seen["thread"] = threading.current_thread().name
        seen["text"] = sms["Text"]
        worker.send([NUMBER], f"ack: {sms['Text']}")
        answered.set()

    worker = started(build_config(directory, archive), on_message=handler)
    try:
        deliver(machine, "heater on")

        assert answered.wait(timeout=15), "the handler never finished; it deadlocked"
        assert seen["text"] == "heater on"
        assert seen["thread"] != "modem", "the handler ran on the modem thread"
        assert [r["text"] for r in archived(archive / "outbox")] == ["ack: heater on"]
    finally:
        worker.shutdown()


def test_a_handler_that_raises_does_not_stop_the_sweep(phone, tmp_path):
    """A broken handler is a bug in someone's automation, not in the gateway."""
    machine, directory = phone
    archive = tmp_path / "archive"
    called = threading.Event()

    def handler(_sms):
        called.set()
        raise RuntimeError("the automation is misconfigured")

    worker = started(build_config(directory, archive), on_message=handler)
    try:
        deliver(machine, "first")
        assert called.wait(timeout=15)

        # The sweep carried on: the second message is archived like the first,
        # and both are gone from modem memory.
        deliver(machine, "second")
        texts = eventually(
            lambda: sorted(r["text"] for r in archived(archive / "inbox"))
            if len(archived(archive / "inbox")) == 2
            else None
        )
        assert texts == ["first", "second"]
    finally:
        worker.shutdown()
