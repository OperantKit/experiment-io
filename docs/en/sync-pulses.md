# Sync pulses

:jp: [日本語版](../ja/sync-pulses.md)

To align a session with devices that record on their own clocks (electrophysiology, photometry, cameras), the device can send the same pulses to all of them while the session runs. Each device records when the pulses came, and its clock is mapped to the apparatus's afterwards. The device decides when to send each pulse and stamps it with its own clock; the host only passes on the settings before the session. **Off by default**: without settings nothing is sent to the device and nothing is recorded.

`SyncPulses` (importable from `experiment_io`) holds the settings:

| Setting | Default | Meaning |
|---|---|---|
| `mode` | `"random"` | `"random"`: the intervals vary, so the sequence shows which pulse is which even when a device missed some (Akam et al., 2022). `"fixed"`: always the same interval, for a device that needs a regular signal; after a missed pulse the match is open |
| `interval` | `5.0` | Seconds from onset to onset: the mean of a uniform distribution from 0.1 to 1.9 times `interval`, or the fixed interval. At most 1000 |
| `width` | `0.05` | Seconds each pulse is on. At least 0.001, and at most half of the shortest interval |
| `seed` | drawn anew | Sets the random intervals. The same seed gives the same ones |

Each pulse arrives as a `SyncPulse` with `id` (from 1; a missing number is a pulse whose line was lost), `device_time` (its onset on the device's clock) and `ts` (session time). How to receive them depends on the backend:

| Backend | How |
|---|---|
| Decision on the device | `drive_device(..., sync_pulses=SyncPulses(), on_sync_pulse=...)` |
| Serial, decision on the host | `configure_sync_pulses(port, SyncPulses())` (`experiment_io.device`) before the session, and `SerialOperandum(..., on_sync_pulse=...)`. `ts` is `None`, because session time is the host's clock |
| Virtual | `SyncPulseClock(SyncPulses(), on_sync_pulse)` in place of `ManualClock`. Nothing is put out; it reports the pulses that a device with the same `seed` would send |

This session on a virtual clock lists the pulses:

```python
from experiment_io import SyncPulses
from experiment_io.hw.backends.virtual import SyncPulseClock

pulses = []
sync_clock = SyncPulseClock(SyncPulses(interval=5.0, seed=7), pulses.append)
sync_clock.advance(20.0)
print([(p.id, p.device_time) for p in pulses])
# [(1, 4.008468), (2, 4.659562), (3, 13.266409), (4, 19.012782)]
```

A device that sends pulses answers one more command and sends one more kind of line. The settings hold for the next session only:

```text
host -> device   {"cmd": "sync_pulse", "mode": "random", "interval": 5.0, "width": 0.05, "seed": 7}
device -> host   {"kind": "sync_pulse_set", ...}   or   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "sync_pulse", "id": 1, "ts": 17.2, "seq": 14}
```

To write the pulses to a log, session-recorder has the type `sync_pulse` (`SYNC_PULSE_CODEBOOK`) and `OklSink.write_custom`.

## Reference

- Akam, T., Lustig, A., Rowland, J. M., Kapanaiah, S. K., Esteve-Agraz, J., Panniello, M., Márquez, C., Kohl, M. M., Kätzel, D., Costa, R. M., & Walton, M. E. (2022). Open-source, Python-based, hardware and software for controlling behavioural neuroscience experiments. *eLife*, 11, e67846. https://doi.org/10.7554/eLife.67846
