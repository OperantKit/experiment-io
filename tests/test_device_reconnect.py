"""``drive_device`` when the port, the device, or the device's run goes away.

The session goes on: the port is reopened without ``load``, ``start`` or
``stop``, a device that restarted or was stopped is waited for, and only the
number of reinforcers, ``max_duration`` or the user ends it. The fake device
runs on the clock of ``ManualClock`` whether or not anybody reads it.
"""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest

from experiment_io import DeviceDisconnected, connection
from experiment_io.device import DeviceEvent, DeviceRun, DeviceStatus, drive_device
from experiment_io.hw.backends.virtual import ManualClock

IRT = 0.3
CRF = {"type": "CRF", "params": {}}
EPOCH = 500.0  # the device's clock when the host's reads 0


class Device:
    """A CRF device with the firmware's numbering, clock and ``report``.

    ``start`` comes at 0.2 s, so the presses are at 0.5, 0.8, 1.1, ... s.
    """

    def __init__(self, clock: ManualClock) -> None:
        self.clock = clock
        self.commands: list[tuple[float, str]] = []
        self.out = b""
        self.connected = True
        self.keeps = False  # keep the lines written while nobody is connected
        self.running = False
        self.booted = -EPOCH  # host time at which the device's clock read 0
        self.seq = 0
        self.n_sr = 0
        self.n_resp = 0
        self.stop_after = 0
        self.next_press = 0.0
        self.script: list[tuple[float, Callable[[float], None]]] = []
        self.stopped_has_count = True

    def at(self, t: float, do: Callable[[float], None]) -> None:
        self.script.append((t, do))
        self.script.sort(key=lambda entry: entry[0])

    def say(self, kind: str, t: float | None = None, **more: object) -> None:
        line: dict[str, object] = {"kind": kind, **more}
        if t is not None:
            line |= {"op": 0, "ts": round(t - self.booted, 6), "seq": self.seq}
            self.seq += 1
        if self.connected or self.keeps:
            self.out += (json.dumps(line) + "\n").encode()

    def start(self, t: float) -> None:
        self.running, self.seq, self.n_sr, self.n_resp = True, 0, 0, 0
        self.say("started", t)
        self.next_press = t + IRT

    def stop(self, t: float) -> None:
        if self.running:
            self.running = False
            count = {"n_reinforcers": self.n_sr} if self.stopped_has_count else {}
            self.say("stopped", t, **count)

    def reboot(self, t: float) -> None:
        self.running, self.booted, self.seq, self.n_sr = False, t, 0, 0

    def unplug(self, _t: float) -> None:
        self.connected = False

    def advance(self) -> None:
        now = self.clock()
        while True:
            press = self.next_press if self.running else float("inf")
            scripted = self.script[0][0] if self.script else float("inf")
            if min(press, scripted) > now:
                return
            if scripted <= press:
                t, do = self.script.pop(0)
                do(t)
                continue
            self.n_resp += 1
            self.n_sr += 1
            self.say("response", press)
            self.say("reinforcer_start", press)
            self.say("reinforcer_end", press + 0.05)
            self.next_press = press + IRT
            if self.n_sr >= self.stop_after:
                self.stop(press + 0.05)

    def command(self, command: dict) -> None:
        now = self.clock()
        self.commands.append((now, command["cmd"]))
        if command["cmd"] == "load":
            self.stop_after = command["stop_after"]["reinforcers"]
            self.say("loaded", firmware="fake")
        elif command["cmd"] == "start":
            self.start(now)
        elif command["cmd"] == "stop":
            self.stop(now)
        elif command["cmd"] == "report":
            self.say("report", n=self.n_sr, lat_us=[1] * self.n_sr)

    def sent_after(self, t: float) -> set[str]:
        return {cmd for when, cmd in self.commands if when > t}


class Port:
    """One opening of the device's port; dead once the device was unplugged."""

    def __init__(self, device: Device, *, chunk: int | None = None) -> None:
        self.device = device
        self.dead = False
        self.closed = 0
        self.chunk = chunk
        device.connected = True

    def _check(self, doing: str) -> None:
        self.device.advance()
        self.dead = self.dead or not self.device.connected
        if self.dead and (doing == "write" or not self.device.out or self.device.keeps):
            raise OSError(6, f"{doing} failed: Device not configured")

    def readline(self) -> bytes:
        self._check("read")
        line, newline, _ = self.device.out.partition(b"\n")
        line = (line + newline)[: self.chunk]  # in pieces, like pyserial with timeout=0
        self.device.out = self.device.out[len(line) :]
        return line

    def write(self, data: bytes) -> int:
        self._check("write")
        self.device.command(json.loads(data))
        return len(data)

    def flush(self) -> None:
        pass

    def reset_input_buffer(self) -> None:
        self.device.out = b""

    def close(self) -> None:
        self.closed += 1


class Session:
    """Runs ``drive_device`` on a device that the test has scripted."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Reopen in the loop's own thread, so that the clock waits for it.
        monkeypatch.setattr(connection, "_spawn", lambda run: run())
        self.clock = ManualClock()
        self.device = Device(self.clock)
        self.ports: list[Port] = []
        self.back_at = 0.0
        self.chunk: int | None = None
        self.log: list[DeviceEvent | DeviceStatus] = []

    def open(self) -> Port:
        self.device.advance()
        if self.ports and self.clock() < self.back_at:
            raise OSError(2, "No such file or directory")
        self.ports.append(Port(self.device, chunk=self.chunk))
        return self.ports[-1]

    def run(self, reinforcers: int, max_duration: float = 60.0, **more) -> DeviceRun:
        options = {"reopen": self.open, **more}
        return drive_device(
            self.open, CRF, reinforcers=reinforcers, clock=self.clock,
            max_duration=max_duration, on_event=self.log.append,
            on_status=self.log.append, **options,
        )  # fmt: skip

    def statuses(self, kind: str) -> list[DeviceStatus]:
        return [e for e in self.log if isinstance(e, DeviceStatus) and e.kind == kind]

    def responses(self) -> list[DeviceEvent]:
        return [e for e in self.log if isinstance(e, DeviceEvent) and e.kind == "response"]

    def check_times(self) -> None:
        times = [e.ts for e in self.log]
        assert times == sorted(times)


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch) -> Session:
    return Session(monkeypatch)


def test_after_a_short_outage_the_rest_is_recorded(session: Session) -> None:
    session.device.at(2.0, session.device.unplug)
    session.back_at = 3.1

    run = session.run(20)

    (gone,), (back,), (resumed,) = map(session.statuses, ("disconnected", "reconnected", "resumed"))
    assert gone.host_time == pytest.approx(2.0, abs=0.01)
    assert isinstance(gone.error, DeviceDisconnected)
    before = [r for r in session.responses() if r.ts <= gone.ts]
    assert gone.ts == pytest.approx(before[-1].ts + 0.05)  # the last time that arrived
    assert gone.device_time == gone.ts
    assert back.outage == pytest.approx(back.host_time - gone.host_time)
    assert 1.1 <= back.outage < 1.7
    assert back.ts - EPOCH == pytest.approx(back.host_time, abs=0.06)

    # The device's clock went on, so its times are taken as they are.
    after = [r for r in session.responses() if r.ts > back.ts]
    assert after and all(r.device_time == r.ts for r in after)
    assert resumed.clock_restarted is False
    lost = session.device.n_resp - len(session.responses())
    assert lost > 0
    assert resumed.lost_lines == 3 * lost
    session.check_times()

    assert session.device.sent_after(2.0) == {"report"}
    assert run.finished
    assert run.n_reinforcers == 20 - lost  # recorded; the device counted 20
    assert run.reinforcers_exact is False
    assert run.outages == 1
    (finished,) = session.statuses("finished")
    assert session.log[-1] is finished
    assert [p.closed for p in session.ports] == [1, 1]


def test_a_device_that_finished_during_the_outage_ends_the_session(session: Session) -> None:
    session.device.at(1.2, session.device.unplug)  # the fifth reinforcer comes at 1.7 s
    session.back_at = 4.0

    run = session.run(5)

    assert run.finished
    assert run.n_reinforcers == 3
    assert run.reinforcers_exact is False
    assert session.clock() < 6.0
    assert not session.statuses("resumed")
    (finished,) = session.statuses("finished")
    assert finished.ts - EPOCH == pytest.approx(finished.host_time, abs=0.06)
    session.check_times()


def test_a_report_lost_on_the_way_is_asked_for_again(session: Session) -> None:
    session.device.at(1.0, session.device.unplug)
    session.back_at = 4.0
    answer = session.device.command
    asked: list[float] = []

    def deaf_once(command: dict) -> None:
        if command["cmd"] == "report":
            asked.append(session.clock())
            if len(asked) == 1:
                return
        answer(command)

    session.device.command = deaf_once  # type: ignore[method-assign]
    assert session.run(5).finished
    assert len(asked) >= 2
    assert session.clock() < 15.0


def test_a_device_that_restarted_is_waited_for_and_goes_on_in_the_same_session(
    session: Session,
) -> None:
    device = session.device
    device.at(1.2, device.unplug)
    device.at(1.5, device.reboot)
    device.at(6.0, device.start)
    session.back_at = 2.0

    run = session.run(8)

    assert run.finished
    assert run.n_reinforcers == 8  # 3 before and 5 after
    assert run.reinforcers_exact is False  # what it did in the outage is not known
    (resumed,) = session.statuses("resumed")
    assert resumed.clock_restarted is True
    assert resumed.lost_lines is None
    assert resumed.device_time == pytest.approx(4.5)
    # Joined with the host's clock: 6 s into the host's time.
    assert resumed.ts - EPOCH == pytest.approx(6.0, abs=0.06)
    (started,) = session.statuses("started")
    assert started.ts == resumed.ts
    after = [r for r in session.responses() if r.ts > resumed.ts]
    assert len(after) == 5
    # Within the new run the intervals are the device's own.
    offset = resumed.ts - resumed.device_time
    assert all(r.ts - r.device_time == pytest.approx(offset) for r in after)
    assert [b.ts - a.ts for a, b in zip(after, after[1:], strict=False)] == pytest.approx([IRT] * 4)
    session.check_times()
    assert not {"load", "start"} & device.sent_after(1.0)
    assert [r.index for r in session.responses()] == list(range(1, 9))


def test_a_restart_is_noticed_when_the_new_clock_is_already_ahead(session: Session) -> None:
    device = session.device
    device.at(1.0, device.unplug)
    device.at(1.5, device.reboot)
    device.at(1.6, lambda t: setattr(device, "booted", t - 9000.0))  # reads far ahead
    device.at(4.0, device.start)
    session.back_at = 2.0

    session.run(5)

    (resumed,) = session.statuses("resumed")
    assert resumed.clock_restarted is True
    assert resumed.ts - EPOCH == pytest.approx(4.0, abs=0.06)
    session.check_times()


def test_a_restart_without_an_outage_is_recorded_too(session: Session) -> None:
    device = session.device
    device.at(1.0, device.reboot)
    device.at(3.0, device.start)

    run = session.run(6, reopen=None)

    assert run.finished and run.n_reinforcers == 6
    (resumed,) = session.statuses("resumed")
    assert resumed.clock_restarted is True
    assert resumed.ts - EPOCH == pytest.approx(3.0, abs=0.06)
    session.check_times()


def test_a_stop_before_the_target_does_not_end_the_session(session: Session) -> None:
    device = session.device
    device.at(1.0, device.stop)
    device.at(5.0, device.start)

    run = session.run(6, reopen=None)

    assert run.finished
    assert run.n_reinforcers == 6
    assert run.reinforcers_exact is True
    (stopped,), (started,) = session.statuses("stopped"), session.statuses("started")
    assert stopped.ts - EPOCH == pytest.approx(1.0)
    assert started.ts - EPOCH == pytest.approx(5.0)
    assert not session.statuses("resumed")  # the clock went on and nothing was lost
    session.check_times()


def test_responses_after_a_stop_mean_that_the_device_was_started(session: Session) -> None:
    device = session.device
    device.at(1.0, device.stop)
    device.at(2.0, device.unplug)
    device.at(2.5, device.start)
    session.back_at = 4.0

    session.run(12)

    (started,) = session.statuses("started")
    after = [r for r in session.responses() if r.ts >= started.ts]
    assert after[0].ts == started.ts
    assert len(session.statuses("resumed")) == 1


def test_a_stop_that_reports_the_target_ends_the_session(session: Session) -> None:
    device = session.device
    say = device.say

    def drops_one(kind: str, t: float | None = None, **more: object) -> None:
        if kind == "reinforcer_start" and device.seq == 5:
            device.seq += 1
            return
        say(kind, t, **more)

    device.say = drops_one  # type: ignore[method-assign]
    run = session.run(4, reopen=None)
    assert run.finished
    assert (run.n_reinforcers, run.reinforcers_exact, run.seq_gaps) == (3, False, 1)
    assert session.clock() < 3.0


def test_without_a_count_in_stopped_the_report_is_asked(session: Session) -> None:
    device = session.device
    device.stopped_has_count = False
    device.at(1.0, device.unplug)
    session.back_at = 1.3  # back before the device reaches the target

    run = session.run(6)

    assert run.finished
    assert run.n_reinforcers < 6
    assert session.clock() < 10.0


def test_a_port_that_stays_away_ends_at_max_duration(session: Session) -> None:
    session.device.at(1.0, session.device.unplug)
    session.back_at = float("inf")

    run = session.run(50, max_duration=8.0)

    assert not run.finished
    assert run.device is None
    assert run.reinforcers_exact is False
    assert run.elapsed_s == pytest.approx(8.0, abs=0.01)
    (finished,) = session.statuses("finished")
    # The device started 0.2 s after the host's clock did.
    assert finished.ts - EPOCH == pytest.approx(8.2, abs=0.06)
    session.check_times()


def test_lines_the_device_kept_are_recorded_when_they_arrive(session: Session) -> None:
    device = session.device
    device.keeps = True
    device.at(1.0, device.unplug)
    session.back_at = 2.0

    run = session.run(10)

    assert run.finished and run.n_reinforcers == 10
    (back,), (resumed,) = session.statuses("reconnected"), session.statuses("resumed")
    assert resumed.lost_lines == 0
    kept = [r for r in session.responses() if r.device_time < back.ts <= r.ts]
    assert kept and all(r.ts == back.ts for r in kept)
    made = [r.device_time for r in session.responses()]
    assert [b - a for a, b in zip(made, made[1:], strict=False)] == pytest.approx([IRT] * 9)
    session.check_times()


def test_the_target_ends_the_session_even_if_stop_cannot_be_sent(session: Session) -> None:
    device = session.device
    answer = device.command

    def fails_on_stop(command: dict) -> None:
        if command["cmd"] == "stop" and device.n_sr:
            device.connected = False
            raise OSError(6, "write failed: Device not configured")
        answer(command)
        device.stop_after = 99  # it does not stop by itself

    device.command = fails_on_stop  # type: ignore[method-assign]
    session.back_at = float("inf")

    run = session.run(3)

    assert run.finished
    assert run.device is None
    assert session.clock() < 3.0


def test_two_outages_are_two(session: Session) -> None:
    device = session.device
    device.at(1.0, device.unplug)
    session.back_at = 1.2

    def again(_t: float) -> None:
        device.connected = False
        session.back_at = 5.0

    device.at(3.0, again)
    run = session.run(25)
    assert run.finished and run.outages == 2
    assert len(session.statuses("resumed")) == 2
    session.check_times()


def test_lines_that_arrive_in_pieces_are_put_together(session: Session) -> None:
    session.chunk = 7
    run = session.run(4)
    assert run.finished
    assert (run.n_reinforcers, run.seq_gaps, run.reinforcers_exact) == (4, 0, True)


def test_before_the_start_a_disconnect_is_still_an_error(session: Session) -> None:
    session.device.at(0.1, session.device.unplug)
    with pytest.raises(DeviceDisconnected):
        session.run(5)
    assert session.log == []
    assert len(session.ports) == 1


def test_without_reopen_a_disconnect_is_still_an_error(session: Session) -> None:
    session.device.at(1.0, session.device.unplug)
    with pytest.raises(DeviceDisconnected):
        session.run(5, reopen=None)
    assert [p.closed for p in session.ports] == [1]


def test_lines_lost_before_the_outage_are_not_counted_to_it(session: Session) -> None:
    device = session.device
    device.at(0.6, lambda _t: setattr(device, "seq", device.seq + 7))
    device.at(1.2, device.unplug)
    session.back_at = 1.3

    run = session.run(10)

    (resumed,) = session.statuses("resumed")
    assert resumed.lost_lines == 3 * (device.n_resp - len(session.responses()))
    assert run.seq_gaps == 7 + resumed.lost_lines


def test_a_gap_in_the_numbers_makes_the_count_uncertain(session: Session) -> None:
    device = session.device
    device.at(0.6, lambda _t: setattr(device, "seq", device.seq + 7))
    run = session.run(4, reopen=None)
    assert (run.n_reinforcers, run.reinforcers_exact) == (4, False)


def test_a_new_run_on_a_clock_that_may_be_another_is_joined_with_the_host(
    session: Session,
) -> None:
    device = session.device
    device.at(1.0, device.unplug)

    def reboot(t: float) -> None:
        device.reboot(t)
        device.booted = 2.0 - EPOCH  # at 4 s it reads 2 s past the epoch, not 4

    device.at(1.4, reboot)
    device.at(4.0, device.start)
    session.back_at = 2.0

    session.run(5)

    (resumed,) = session.statuses("resumed")
    assert resumed.clock_restarted is None
    assert resumed.ts - EPOCH == pytest.approx(4.0, abs=0.06)
    session.check_times()


def test_numbers_that_begin_again_are_recorded_without_a_started_line(session: Session) -> None:
    device = session.device
    device.at(1.0, lambda _t: setattr(device, "seq", 0))
    run = session.run(5, reopen=None)
    (resumed,) = session.statuses("resumed")
    assert (resumed.clock_restarted, resumed.lost_lines) == (False, None)
    assert run.reinforcers_exact is False


def test_a_second_run_that_finished_during_an_outage_is_added_to_the_first(
    session: Session,
) -> None:
    device = session.device
    device.at(1.2, device.stop)  # after three

    def start(t: float) -> None:
        device.stop_after = 5
        device.start(t)

    device.at(3.0, start)
    device.at(3.7, device.unplug)
    session.back_at = 8.0

    run = session.run(8)

    assert run.finished
    assert run.n_reinforcers == 5  # three and two
    assert session.clock() < 10.0


def test_a_device_that_ignores_stop_does_not_hold_up_the_end(session: Session) -> None:
    device = session.device
    answer = device.command

    def ignores_stop(command: dict) -> None:
        if command["cmd"] != "stop":
            answer(command)
        device.stop_after = 99

    device.command = ignores_stop  # type: ignore[method-assign]
    assert session.run(3).finished
    assert session.clock() < 12.0


def test_half_a_line_from_the_old_port_does_not_spoil_the_first_new_one(session: Session) -> None:
    device = session.device

    def cut(_t: float) -> None:
        device.out += b'{"kind": "resp'
        device.connected = False

    device.at(1.2, cut)
    session.back_at = 4.0
    assert session.run(5, report_timeout=30.0).finished
    assert session.clock() < 6.0  # the first report was understood


def test_errors_before_and_after_an_outage_are_counted_together(session: Session) -> None:
    session.back_at = 1.6
    device = session.device
    device.at(0.6, lambda t: device.say("error", t, code="bad_request", msg="first"))
    device.at(1.0, device.unplug)
    device.at(3.0, lambda t: device.say("error", t, code="bad_state", msg="second"))

    run = session.run(12)

    (back,) = session.statuses("reconnected")
    assert back.host_time < 3.0  # the second one comes after the reconnection
    assert run.finished
    assert run.n_errors == 2
    assert run.first_error == {"code": "bad_request", "msg": "first"}
    session.check_times()
