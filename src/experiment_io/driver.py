"""Hardware-driven session loop.

:func:`drive` polls a list of HAL :class:`~experiment_io.hw.Operandum`
inputs, routes responses into a structurally-typed
:class:`SessionDriverLike` (typically a
``session_runner.SessionRunner``), and pulses
:class:`~experiment_io.hw.Reinforcer` outputs whenever the driver
enters its reinforcing state.

The loop is HAL-backend-agnostic: virtual, serial, and HIL backends
all satisfy the :class:`~experiment_io.hw.Operandum` /
:class:`~experiment_io.hw.Reinforcer` Protocols and therefore plug
in interchangeably.

Why this lives in ``experiment-io`` and not ``session-runner``: the
loop's substantive content is "how to use HAL devices to drive
something". The driver itself is structurally typed
(:class:`SessionDriverLike`) so this module can stay free of any
import dependency on ``session-runner``.
"""

from __future__ import annotations

import contextlib
import inspect
import time
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Protocol, runtime_checkable

from .connection import ConnectionEvent, Connections, close_quietly
from .errors import DeviceDisconnected
from .hw import Operandum, Reinforcer, ResponseSample


@runtime_checkable
class SessionDriverLike(Protocol):
    """Structural type satisfied by ``session_runner.SessionRunner``.

    Any object exposing this minimal surface can be driven by
    :func:`drive`. Defining it here avoids a circular import with
    ``session-runner``.
    """

    def handle_response_on(self, operandum: int, timestamp: float) -> None: ...
    def handle_response(self, timestamp: float) -> None: ...
    def handle_tick(self, timestamp: float) -> None: ...
    def end_reinforcement(self, timestamp: float) -> None: ...

    @property
    def is_finished(self) -> bool: ...
    @property
    def is_reinforcing(self) -> bool: ...


def drive(
    driver: SessionDriverLike,
    operanda: Sequence[Operandum],
    reinforcers: Sequence[Reinforcer],
    clock: Callable[[], float],
    *,
    is_concurrent: bool | None = None,
    last_reinforced_operandum: Callable[[], int | None] | None = None,
    reinforcer_duration: float = 0.5,
    max_duration: float | None = None,
    max_steps: int = 5_000,
    poll_interval: float = 0.001,
    on_response: Callable[[ResponseSample, float], None] | None = None,
    on_connection: Callable[[ConnectionEvent], None] | None = None,
    reconnect_interval: float = 0.5,
) -> None:
    """Drive ``driver`` from HAL devices until the session finishes.

    Each iteration:

    1. If ``driver.is_reinforcing``, deliver the reinforcer matching the
       triggering operandum and wait ``reinforcer_duration`` (advancing a
       virtual clock deterministically, or :func:`time.sleep` for real
       wall-clocks). Samples that were read together with the triggering
       response but come after it are handed over first, so the record keeps
       the order of arrival. Device operanda are polled every ``poll_interval``
       during access and once more at its end; each sample is handed to
       the driver at ``clock()`` (a reinforcing session records it without
       counting it toward the schedule). With virtual subjects the clock
       is advanced in one step and their ``freeze_for_reinforcer`` hooks
       are called instead, since they do not respond during access. Then
       call :meth:`driver.end_reinforcement`.
    2. Otherwise route any samples left over from the previous poll, or
       poll the operanda in order (those split from one
       :class:`~experiment_io.hw.backends.serial.MultiSerialOperandum`
       together, in the order of arrival). Each
       :class:`~experiment_io.hw.ResponseSample` is routed through
       :meth:`driver.handle_response_on` (concurrent) or
       :meth:`driver.handle_response` (single-component). Concurrent
       routing is selected by ``is_concurrent`` (auto-detected when
       ``None`` from ``driver.session._is_concurrent`` if available,
       else inferred from operandum count > 1). When a sample starts a
       reinforcer, the samples after it are kept and handed over at the
       start of access (step 1); with virtual subjects they are routed
       after access.
    3. If no sample arrived and the session is still running, advance
       the clock by ``poll_interval`` (or sleep) and call
       :meth:`driver.handle_tick`.

    Session time comes from ``clock`` alone. A response is handed to the
    driver with ``clock()`` read at that moment, not with
    ``sample.timestamp``: a device stamps responses with its own clock,
    and its lines arrive after the tick that ``drive`` already stamped
    with the host clock, so the device time would move session time
    backwards. The device time stays in ``sample.timestamp`` as a record;
    pass ``on_response`` to receive each sample together with the session
    time it was given. If the driver's response method accepts a
    ``device_time`` keyword (``session_runner.SessionRunner`` does), the
    device time is also passed as ``device_time=sample.timestamp`` so it
    lands in the session record; drivers with the two-argument methods of
    :class:`SessionDriverLike` are called as before. Virtual operanda
    advance ``clock`` themselves, so for them the two times are equal.

    When the port to a device fails and the device was given a ``reopen``
    function (:class:`~experiment_io.hw.backends.serial.SerialOperandum`,
    :class:`~experiment_io.hw.backends.serial.MultiSerialOperandum` and
    :class:`~experiment_io.hw.backends.serial.SerialReinforcer` take one),
    the session goes on: ``clock``, :meth:`driver.handle_tick`, the
    end conditions and the devices on other ports are not affected. The
    port is closed and ``reopen`` is called in a thread, every
    ``reconnect_interval`` seconds and without a limit, until it returns a
    new stream; an exception from it means "not yet". A reinforcer command
    that could not be sent is not sent later, and the driver goes through
    that reinforcement as usual. ``on_connection`` is told of each of these.
    Responses that arrived before the failure are handed to the driver.

    Without ``reopen``, the
    :class:`~experiment_io.errors.DeviceDisconnected` raised by the backend
    ends the loop; the devices are closed as on any other exit, and an
    ``OSError`` from closing them does not replace it.

    Parameters
    ----------
    driver:
        Anything satisfying :class:`SessionDriverLike` (typically
        ``session_runner.SessionRunner``).
    operanda:
        Input devices. Length must match ``reinforcers``.
    reinforcers:
        Output devices; ``reinforcers[i]`` pairs with ``operanda[i]``.
    clock:
        Monotonic time source. Virtual backends with
        ``advance(seconds)`` are detected and used for deterministic
        time stepping; real wall-clocks fall back to :func:`time.sleep`.
    is_concurrent:
        Force the routing decision; ``None`` (default) auto-detects.
    last_reinforced_operandum:
        Optional callable returning the operandum index that triggered
        the current reinforcement (used to select the matching
        reinforcer). Default introspects ``driver.session._last_reinforced_operandum``
        if present, else returns ``0``.
    reinforcer_duration, max_duration, max_steps, poll_interval:
        Loop parameters; see method body for details.
    on_response:
        Optional callable receiving each routed sample and the session
        time it was handed over with (for recording the device's time).
    on_connection:
        Optional callable receiving a
        :class:`~experiment_io.connection.PortDisconnected`,
        :class:`~experiment_io.connection.PortReconnected` or
        :class:`~experiment_io.connection.ReinforcerUndelivered` when it
        happens, in the thread that runs ``drive``.
    reconnect_interval:
        Least time in seconds of ``clock`` between two calls of ``reopen``
        for one port.
    """
    if not operanda:
        raise ValueError("drive requires at least one operandum")
    if len(reinforcers) != len(operanda):
        raise ValueError(
            f"operanda and reinforcers must have the same length "
            f"(got {len(operanda)} vs {len(reinforcers)})"
        )

    is_concurrent_resolved = _resolve_concurrent(driver, operanda, is_concurrent)
    get_last_op = _resolve_last_op_getter(driver, last_reinforced_operandum)
    respond = _responder(driver, is_concurrent_resolved)
    has_virtual = _has_virtual_subjects(operanda)
    sources = _sources(operanda)
    connections = Connections(
        operanda, reinforcers, interval=reconnect_interval, notify=on_connection
    )

    # Read but not handed to the driver yet, in the order of arrival.
    pending: deque[ResponseSample] = deque()

    def hand_over(samples: Sequence[ResponseSample]) -> None:
        for sample in samples:
            now = clock()
            respond(sample, now)
            if on_response is not None:
                on_response(sample, now)

    def hand_over_pending() -> None:
        while pending:
            hand_over((pending.popleft(),))

    def poll(source: _Source) -> Sequence[ResponseSample]:
        if connections.is_down(source.device):
            return ()
        try:
            return source.poll()
        except DeviceDisconnected as exc:
            if not connections.can_reopen(source.device):
                raise
            connections.lost(source.device, exc, clock())
            return ()

    def deliver(index: int) -> None:
        reinforcer = reinforcers[index]
        if connections.is_down(reinforcer):
            connections.undelivered(index, clock(), attempted=False)
            return
        try:
            reinforcer.deliver(reinforcer_duration)
        except DeviceDisconnected as exc:
            if not connections.can_reopen(reinforcer):
                raise
            # Responses already received go with the old port; read them first.
            hand_over_pending()
            for source in sources:
                if source.index in connections.operanda_with(reinforcer):
                    with contextlib.suppress(OSError):
                        hand_over(source.poll())
            now = clock()
            connections.lost(reinforcer, exc, now)
            connections.undelivered(index, now, attempted=True)

    disconnected = False
    try:
        session_start = clock()

        steps = 0
        while not driver.is_finished and steps < max_steps:
            steps += 1
            if max_duration is not None and (clock() - session_start) >= max_duration:
                break
            connections.step(clock())

            if driver.is_reinforcing:
                deliver(get_last_op() or 0)
                if has_virtual:
                    _advance(clock, reinforcer_duration)
                    _freeze_virtual_subjects(operanda, reinforcer_duration)
                else:
                    deadline = clock() + reinforcer_duration
                    # Read before access began, so they come before anything
                    # that arrives during access.
                    hand_over_pending()
                    while True:
                        # The driver is reinforcing, so it records these responses
                        # without counting them toward the schedule. The last round
                        # is at the end of access, so that nothing that arrived
                        # during access is handed over after end_reinforcement.
                        connections.step(clock())
                        for source in sources:
                            hand_over(poll(source))
                        remaining = deadline - clock()
                        if remaining <= 0:
                            break
                        _advance(clock, min(poll_interval, remaining))
                driver.end_reinforcement(clock())
                continue

            routed_any = False
            if pending:
                routed_any = True
                _route(driver, respond, pending, clock, on_response)
            else:
                for source in sources:
                    pending.extend(poll(source))
                    if pending:
                        routed_any = True
                        _route(driver, respond, pending, clock, on_response)
                    if driver.is_reinforcing or driver.is_finished:
                        break

            if not routed_any and not driver.is_reinforcing:
                _advance(clock, poll_interval)
                driver.handle_tick(clock())

        if steps >= max_steps and not driver.is_finished:
            raise RuntimeError(
                f"drive: did not finish within {max_steps} steps"
            )
    except DeviceDisconnected:
        disconnected = True
        raise
    finally:
        connections.abandon()
        for device in [*operanda, *reinforcers]:
            if connections.is_down(device):
                continue  # closed by the attempt to reopen it
            if disconnected or connections.can_reopen(device):
                close_quietly(device)
            else:
                _close(device)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------


@dataclass(frozen=True)
class _Source:
    """What ``drive`` polls: an operandum, or all those that one reader serves."""

    index: int  # of ``device`` in ``operanda``
    device: Operandum
    poll: Callable[[], Sequence[ResponseSample]]


def _sources(operanda: Sequence[Operandum]) -> list[_Source]:
    """Return what to poll, in the order of ``operanda``.

    Operanda split from one reader (``MultiSerialOperandum``) are polled
    together: one after the other, responses that arrived in one read would
    be handed over by operandum and not in the order of arrival, which
    changes when a changeover takes place.
    """
    sources: list[_Source] = []
    seen: set[int] = set()
    for index, op in enumerate(operanda):
        reader = getattr(op, "_parent", None)
        poll_in_order = getattr(reader, "poll_in_order", None)
        if not callable(poll_in_order):
            sources.append(_Source(index, op, op.poll))
        elif id(reader) not in seen:
            seen.add(id(reader))
            wanted = frozenset(
                o.operandum_index for o in operanda if getattr(o, "_parent", None) is reader
            )
            sources.append(_Source(index, op, partial(poll_in_order, wanted)))
    return sources


def _close(device: object) -> None:
    close = getattr(device, "close", None)
    if callable(close):
        close()


def _resolve_concurrent(
    driver: object, operanda: Sequence[Operandum], explicit: bool | None
) -> bool:
    if explicit is not None:
        return explicit
    session = getattr(driver, "session", None)
    is_concurrent_attr = getattr(session, "_is_concurrent", None)
    if isinstance(is_concurrent_attr, bool):
        return is_concurrent_attr
    return len(operanda) > 1


def _resolve_last_op_getter(
    driver: object, explicit: Callable[[], int | None] | None
) -> Callable[[], int | None]:
    if explicit is not None:
        return explicit

    def _default() -> int | None:
        session = getattr(driver, "session", None)
        return getattr(session, "_last_reinforced_operandum", None)

    return _default


def _accepts_device_time(method: Callable[..., object]) -> bool:
    try:
        params = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        p.kind is inspect.Parameter.VAR_KEYWORD
        or (
            p.name == "device_time"
            and p.kind in (inspect.Parameter.KEYWORD_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )
        for p in params
    )


def _responder(
    driver: SessionDriverLike, is_concurrent: bool
) -> Callable[[ResponseSample, float], None]:
    """Return the call that hands one sample to ``driver`` at session time ``now``."""
    if is_concurrent:
        if _accepts_device_time(driver.handle_response_on):
            return lambda sample, now: driver.handle_response_on(  # type: ignore[call-arg]
                sample.operandum_index, now, device_time=sample.timestamp
            )
        return lambda sample, now: driver.handle_response_on(sample.operandum_index, now)
    if _accepts_device_time(driver.handle_response):
        return lambda sample, now: driver.handle_response(  # type: ignore[call-arg]
            now, device_time=sample.timestamp
        )
    return lambda sample, now: driver.handle_response(now)


def _route(
    driver: SessionDriverLike,
    respond: Callable[[ResponseSample, float], None],
    pending: deque[ResponseSample],
    clock: Callable[[], float],
    on_response: Callable[[ResponseSample, float], None] | None,
) -> None:
    """Hand queued samples to ``driver`` at host time until it reinforces or finishes."""
    while pending and not (driver.is_reinforcing or driver.is_finished):
        sample = pending.popleft()
        now = clock()
        respond(sample, now)
        if on_response is not None:
            on_response(sample, now)


def _has_virtual_subjects(operanda: Sequence[Operandum]) -> bool:
    """Whether any operandum is driven by a virtual subject.

    Virtual subjects do not respond during reinforcer access; their
    timelines are shifted by ``freeze_for_reinforcer`` instead.
    """
    return any(
        hasattr(op, "freeze_for_reinforcer")
        or hasattr(getattr(op, "_parent", None), "freeze_for_reinforcer")
        for op in operanda
    )


def _advance(clock: Callable[[], float], duration: float) -> None:
    advance = getattr(clock, "advance", None)
    if callable(advance):
        advance(duration)
    else:
        time.sleep(duration)


def _freeze_virtual_subjects(operanda: Sequence[Operandum], duration: float) -> None:
    """Advance the pending-event timeline of virtual backends.

    Real hardware operanda report wall-clock samples and need no
    adjustment. Virtual backends expose ``freeze_for_reinforcer`` so
    their internal timelines stay ahead of ``now`` after a reinforcer
    delivery.
    """
    seen: set[int] = set()
    for op in operanda:
        targets = []
        if hasattr(op, "freeze_for_reinforcer"):
            targets.append(op)
        parent = getattr(op, "_parent", None)
        if parent is not None and hasattr(parent, "freeze_for_reinforcer"):
            targets.append(parent)
        for tgt in targets:
            if id(tgt) in seen:
                continue
            seen.add(id(tgt))
            tgt.freeze_for_reinforcer(duration)
