"""The modem worker: one thread owns the gammu connection.

A gammu connection cannot be shared between threads, and a USB serial modem
answers one conversation at a time anyway. So exactly one thread touches the
state machine: request threads hand it work and wait for the result, which is
what lets the API promise that 200 means "the modem accepted it", not "it is
queued somewhere".

Between jobs the same thread drains modem memory. That is not optional: the
E352b holds 20 messages and silently stops receiving once full.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime

import gammu

from . import metrics
from .errors import ModemTimeout, ModemUnavailable
from .gammu_support import delete_sms, encode_sms, retrieve_all_sms

log = logging.getLogger(__name__)

_RECONNECT_MIN = 2.0
_RECONNECT_MAX = 60.0
_REGISTERED_STATES = ("HomeNetwork", "RoamingNetwork")

#: Enough queued work to absorb a burst. Past this the modem will never catch
#: up, so refusing is more honest — and cheaper — than queueing.
_MAX_QUEUE = 32

#: How many recently handled messages to remember, so that one which refuses
#: to be deleted is not logged, archived and dispatched on every sweep.
_HANDLED_MEMORY = 256

#: /healthz is unauthenticated, so its answer is cached: otherwise anything
#: polling it hard would fill the job queue and starve sends and the sweep.
_HEALTH_TTL = 10.0


class ModemWorker(threading.Thread):
    """Serialises every modem operation onto a single thread."""

    def __init__(self, config, on_message=None):
        super().__init__(name="modem", daemon=True)
        self._config = config
        self._on_message = on_message
        self._jobs: queue.Queue = queue.Queue(maxsize=_MAX_QUEUE)
        # Not "_stop": threading.Thread used that name itself before Python 3.13.
        self._stopping = threading.Event()
        self._machine = None
        self._backoff = _RECONNECT_MIN
        self._last_error: str | None = None
        self._pin_refused = False
        self._handled: OrderedDict[str, None] = OrderedDict()
        self._health_lock = threading.Lock()
        self._health_cache: dict | None = None
        self._health_at = 0.0
        # Only when there is something to dispatch to: a gateway that merely
        # archives its incoming messages should not carry an idle thread.
        self._handlers = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="sms-handler")
            if on_message is not None
            else None
        )

    # -- called from request threads ---------------------------------------

    def send(self, numbers, text: str, timeout: float | None = None):
        """Send ``text`` to every number, returning once the modem took it."""
        timeout = timeout or self._config.send_timeout
        return self._run(lambda machine: self._send(machine, numbers, text), timeout)

    def health(self, timeout: float = 15.0, max_age: float = _HEALTH_TTL) -> dict:
        """Signal and registration, from cache when recent enough."""
        with self._health_lock:
            cached, measured_at = self._health_cache, self._health_at
        if cached is not None and time.monotonic() - measured_at < max_age:
            return cached
        return self._run(self._health, timeout)

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def connected(self) -> bool:
        return self._machine is not None

    def shutdown(self, timeout: float = 10.0) -> None:
        """Stop the thread and fail anything still waiting on it."""
        self._stopping.set()
        if self.is_alive():
            self.join(timeout=timeout)
        self._drain("the gateway is shutting down")
        if self._handlers is not None:
            # After the drain, deliberately. A handler blocked in send() is
            # waiting on a job the drain has just failed, so it is free to
            # finish; waiting for handlers before the drain would hang here
            # for as long as that send's timeout.
            self._handlers.shutdown(wait=True)

    def _run(self, work, timeout: float):
        if self._stopping.is_set() or not self.is_alive():
            raise ModemUnavailable("the modem worker is not running")
        if not self.connected:
            # Refuse now. A queued job would hold its HTTP thread until the
            # timeout, and the modem may stay away much longer than that.
            raise ModemUnavailable(
                f"the modem is not connected ({self._last_error or 'still starting'})"
            )

        future: Future = Future()
        deadline = time.monotonic() + timeout
        try:
            self._jobs.put_nowait((work, future, deadline))
        except queue.Full:
            raise ModemUnavailable(
                "too much work is already queued for the modem"
            ) from None

        metrics.queue_depth.set(self._jobs.qsize())
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            pass

        if future.cancel():
            raise ModemUnavailable(f"modem did not answer within {timeout:.0f}s")
        if future.done():
            # It finished between the timeout and the cancel.
            return future.result()
        # The job is running and cannot be stopped, so nobody knows how it
        # will end. A different error, because the caller must not treat this
        # as "nothing was sent".
        raise ModemTimeout(f"the modem is still working after {timeout:.0f}s")

    # -- the worker thread --------------------------------------------------

    def run(self) -> None:
        next_poll = 0.0
        try:
            while not self._stopping.is_set():
                if self._machine is None and not self._connect():
                    continue

                now = time.monotonic()
                if now >= next_poll:
                    # Checked on every pass, not only when the queue happens to
                    # be empty: otherwise steady request pressure would starve
                    # the sweep and let modem memory fill to its 20 messages.
                    self._poll_inbox()
                    next_poll = time.monotonic() + self._config.receive_interval
                    continue

                try:
                    work, future, deadline = self._jobs.get(timeout=next_poll - now)
                except queue.Empty:
                    continue

                metrics.queue_depth.set(self._jobs.qsize())
                if not future.set_running_or_notify_cancel():
                    continue

                if time.monotonic() >= deadline:
                    # The caller has already been told 503 and has very likely
                    # retried. Sending now would deliver the message twice.
                    future.set_exception(
                        ModemUnavailable("the job expired before the modem was free")
                    )
                    continue

                try:
                    future.set_result(work(self._machine))
                except Exception as exc:  # noqa: BLE001 - reported to the caller
                    future.set_exception(exc)
                    self._note_failure(exc)
        finally:
            metrics.modem_connected.set(0)
            self._drain("the modem worker stopped")
            self._disconnect()

    def _drain(self, reason: str) -> None:
        """Fail every queued job instead of leaving callers to time out."""
        while True:
            try:
                _work, future, _deadline = self._jobs.get_nowait()
            except queue.Empty:
                break
            if future.set_running_or_notify_cancel():
                future.set_exception(ModemUnavailable(reason))
        metrics.queue_depth.set(0)

    def _connect(self) -> bool:
        machine = gammu.StateMachine()
        try:
            machine.SetConfig(
                0,
                {"Device": self._config.device, "Connection": self._config.connection},
            )
            machine.Init()
            if machine.GetSecurityStatus() == "PIN":
                self._enter_pin(machine)
            self._enable_incoming(machine)
        except Exception as exc:  # noqa: BLE001 - every failure means "retry"
            # Closed explicitly rather than trusting the deallocator: a device
            # left open makes every later Init fail with "device busy", and
            # the gateway would never recover on its own.
            try:
                machine.Terminate()
            except Exception:  # noqa: BLE001
                log.debug("terminating the half-open connection failed", exc_info=True)

            self._last_error = f"{type(exc).__name__}: {exc}"
            metrics.modem_connected.set(0)
            log.warning(
                "modem not ready (%s); retrying in %.0fs", self._last_error, self._backoff
            )
            self._stopping.wait(self._backoff)
            self._backoff = min(self._backoff * 2, _RECONNECT_MAX)
            return False

        self._machine = machine
        self._backoff = _RECONNECT_MIN
        self._last_error = None
        metrics.modem_connected.set(1)
        log.info("modem ready on %s", self._config.device)
        return True

    def _enter_pin(self, machine) -> None:
        """Offer the configured PIN once, and never a second time.

        Three wrong PINs PUK-lock the SIM permanently, and the reconnect loop
        would spend all three inside six seconds. So one rejection disables
        PIN entry for the rest of the run: better a gateway that stays down
        and says why than a SIM that has to be replaced.
        """
        if not self._config.pin:
            raise ModemUnavailable("the SIM asks for a PIN and none is configured")
        if self._pin_refused:
            raise ModemUnavailable(
                "the configured PIN was refused once; not offering it again"
            )
        try:
            machine.EnterSecurityCode("PIN", self._config.pin)
        except Exception:
            self._pin_refused = True
            log.error(
                "the SIM refused the configured PIN. It will not be tried again in "
                "this run, so that the remaining attempts are not spent down to a "
                "PUK lock. Fix the configuration and restart."
            )
            raise

    def _enable_incoming(self, machine) -> None:
        """Let gammu set CNMI and CPMS on this connection.

        The modem forgets both over a power cycle, and the wrong CNMI loses
        messages: with ``mt=2`` an arriving message is pushed at a serial port
        and, if nobody is listening, gone. python-gammu exposes no raw AT, but
        it does not need to. Enabling incoming-SMS notification makes gammu's
        AT driver select the SMS memories (``AT+CPMS``) and then issue
        ``AT+CNMI``, preferring procedure 1 — "store message and send where it
        is stored", i.e. the ``mt=1`` we want — and explicitly refusing 0.

        Our E352b advertises ``+CNMI: (0-2),(0-3),(0,2),(0-2),(0,1)``, so gammu
        settles on ``2,1,...``, which is what the modem already reported when
        asked directly.

        The sweep stays the guarantee: ``mt=1`` means the message is in memory
        whether or not anybody reads the notification. This call only gets the
        storage routing right, so a modem that refuses it still works.

        If auto-selection ever picks badly, gammu takes an explicit override --
        ``atgen_setcnmi = m,mt,bm,ds,bfr`` in a gammu config file — which
        would mean swapping SetConfig() for a config file.
        """
        try:
            machine.SetIncomingSMS(True)
        except Exception as exc:  # noqa: BLE001 - polling covers us either way
            log.warning(
                "could not enable incoming-SMS notification (%s); the inbox "
                "sweep still works, but check AT+CNMI on the modem",
                exc,
            )

    def _disconnect(self) -> None:
        machine, self._machine = self._machine, None
        metrics.modem_connected.set(0)
        if machine is None:
            return
        try:
            machine.Terminate()
        except Exception:  # noqa: BLE001 - nothing useful left to do
            log.debug("terminating the gammu connection failed", exc_info=True)

    def _note_failure(self, exc: Exception) -> None:
        self._last_error = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, gammu.GSMError):
            log.warning("modem error, dropping the connection: %s", self._last_error)
            self._disconnect()

    # -- work run on the modem thread --------------------------------------

    def _send(self, machine, numbers, text: str) -> list:
        references: list = []
        done: list[str] = []
        for number in numbers:
            for part in encode_sms(text, number):
                try:
                    references.append(machine.SendSMS(part))
                except Exception:
                    metrics.send_failures.inc()
                    # Say what did get through: the caller is told it failed,
                    # but a retry will reach these recipients a second time.
                    log.error(
                        "sending to %s failed; %d of %d recipients already had it: %s",
                        number,
                        len(done),
                        len(numbers),
                        ", ".join(done) or "none",
                    )
                    raise
                metrics.message_parts.inc()
            done.append(number)
            self._archive("outbox", {"Number": number, "Text": text})
        return references

    def _health(self, machine) -> dict:
        signal = machine.GetSignalQuality()
        network = machine.GetNetworkInfo()

        percent = signal.get("SignalPercent")
        if percent is not None:
            metrics.signal_percent.set(percent)
        state = network.get("State", "")
        registered = state in _REGISTERED_STATES
        metrics.registered.set(1 if registered else 0)

        health = {
            "signal_percent": percent,
            "network_state": state,
            "network_code": network.get("NetworkCode"),
            "registered": registered,
        }
        with self._health_lock:
            self._health_cache = health
            self._health_at = time.monotonic()
        return health

    def _poll_inbox(self) -> None:
        if self._machine is None:
            return
        try:
            messages = retrieve_all_sms(self._machine)
        except Exception as exc:  # noqa: BLE001
            self._note_failure(exc)
            return

        for sms in messages:
            key = self._key(sms)
            if key not in self._handled:
                metrics.received.inc()
                # Logged before anything else can fail: the message is deleted
                # below, so this line and the archive are the only copies left
                # of, say, an operator's confirmation code.
                log.info(
                    "SMS from %s at %s: %s", sms["Number"], sms["Date"], sms["Text"]
                )
                self._archive("inbox", sms)

                self._dispatch(sms)
                self._remember(key)

            try:
                delete_sms(self._machine, sms)
            except gammu.GSMError as exc:
                # The link is gone; the rest of this sweep would fail too.
                self._note_failure(exc)
                return
            except Exception as exc:  # noqa: BLE001
                # Leave this one for the next sweep but keep draining the
                # others: one undeletable message must not stop the memory
                # from emptying. The _handled set keeps it from being logged,
                # archived and dispatched again every five seconds.
                log.warning(
                    "could not delete the message from %s: %s", sms["Number"], exc
                )
            else:
                # Gone from the modem, so the key has done its job. Keeping it
                # would hide a later message that happens to look the same.
                self._handled.pop(key, None)

    def _dispatch(self, sms: dict) -> None:
        """Hand an incoming message to the handler, off this thread.

        Never called inline. A handler for an SMS command will want to do slow
        things -- call openHAB over HTTP, and very likely answer by SMS -- and
        both are impossible here. Slow work inside the sweep stalls every send
        for its duration, and :meth:`send` from this thread deadlocks outright:
        it queues a job and waits for the modem thread to pick it up, which is
        the thread already sitting inside the handler.

        So handlers run on a thread of their own. One thread, not a pool, so
        two messages arriving together are still handled in the order they
        arrived -- for commands, "off" following "on" must not be able to
        overtake it.
        """
        if self._on_message is None:
            return

        def run_handler() -> None:
            try:
                self._on_message(sms)
            except Exception:  # noqa: BLE001 - a bad handler must not wedge us
                log.exception("the incoming-message handler failed")

        try:
            self._handlers.submit(run_handler)
        except RuntimeError:
            # Submitted after shutdown: the gateway is going down anyway, and
            # the message is already logged and archived.
            log.warning("dropped an incoming message: the gateway is stopping")

    @staticmethod
    def _key(sms: dict) -> str:
        return f"{sms.get('Number')}|{sms.get('Date')}|{sms.get('Text')}"

    def _remember(self, key: str) -> None:
        self._handled[key] = None
        while len(self._handled) > _HANDLED_MEMORY:
            self._handled.popitem(last=False)

    def _archive(self, direction: str, sms: dict) -> None:
        """Best-effort copy on disk; never blocks sending or receiving."""
        path = self._config.archive_path
        if not path:
            return
        try:
            folder = os.path.join(path, direction)
            os.makedirs(folder, exist_ok=True)
            now = datetime.now()
            number = re.sub(r"[^0-9A-Za-z+]", "_", str(sms.get("Number") or "unknown"))
            name = f"{now.strftime('%Y%m%d-%H%M%S-%f')}-{number}.json"
            record = {
                "direction": direction,
                "archived_at": now.isoformat(),
                "number": sms.get("Number"),
                "text": sms.get("Text"),
                "date": sms.get("Date"),
            }
            with open(os.path.join(folder, name), "w", encoding="utf-8") as handle:
                json.dump(record, handle, ensure_ascii=False, indent=2)
        except Exception as exc:  # noqa: BLE001
            log.warning("could not archive the %s message: %s", direction, exc)
