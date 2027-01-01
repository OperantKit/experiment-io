# Devices and virtual subjects

:jp: [日本語版](../ja/parts.md)

## A concurrent schedule with two levers

Drive a concurrent FR 5 FR 5 schedule from two virtual operanda, with one feeder per operandum, until ten reinforcers have been delivered:

```python
from contingency_dsl import parse
from contingency import from_dsl
from experiment_core import ReinforcementCountExit
from experiment_io import drive
from experiment_io.hw.backends.virtual import (
    ManualClock, MultiVirtualOperandum, MultiVirtualSubject, RecordingReinforcer,
)
from session_runner import SessionConfig, SessionRunner

clock = ManualClock()
subject = MultiVirtualSubject(rates_hz=[2.0, 0.5], seeds=[1, 2])  # seeded Poisson responders
operanda = MultiVirtualOperandum(subject, clock).split()
feeders = [RecordingReinforcer(operandum_index=i) for i in range(2)]

runner = SessionRunner(
    SessionConfig(
        name="conc-fr",
        schedule=from_dsl(parse("Conc(FR 5, FR 5)")),
        exit_condition=ReinforcementCountExit(count=10),
    ),
    clock=clock,
)
runner.start(start_time=clock())
drive(runner, operanda, feeders, clock, reinforcer_duration=3.0)

print(runner.state_name, runner.component_responses, [len(f.calls) for f in feeders], round(clock(), 1))
# FINISHED [45, 6] [9, 1] 49.8
```

The faster responder (2 responses/s) produced 9 of the 10 reinforcers, each delivered by the feeder paired with the operandum that completed the ratio; the clock includes 3 s of reinforcer access per delivery. Replacing `MultiVirtualOperandum` and `RecordingReinforcer` with `MultiSerialOperandum` and `SerialReinforcer` runs the same session on a microcontroller.

## Devices, subjects, and functions

| Part | Names | What it does |
|---|---|---|
| Loop | `drive`, `SessionDriverLike` | Runs any session object with the `SessionDriverLike` methods (such as `session_runner.SessionRunner`) from the devices until it finishes; `max_duration` and `max_steps` bound the loop, and `on_response` receives each response with its session time |
| Interfaces | `Clock`, `Operandum`, `Reinforcer`, `ResponseSample` (`experiment_io.hw`) | What a device backend has to provide |
| Virtual devices | `ManualClock`, `VirtualOperandum`, `MultiVirtualOperandum`, `RecordingReinforcer` | Simulated time, simulated operanda, and a reinforcer device that records each delivery |
| Virtual subjects | `VirtualSubject`, `MultiVirtualSubject` | Poisson responders (exponential interresponse times), one per operandum in the multi version |
| | `ScallopSubject` | Response rate grows with time since the last reinforcer: a post-reinforcement pause followed by accelerated responding under FI |
| | `SpacedRespondingSubject` | Interresponse times (IRTs) shaped by which IRTs are reinforced |
| | `IrtCopyistSubject` | Copies the IRTs that were reinforced (Tanno & Silberberg, 2012) |
| | `MagnitudeSensitiveSubject` | Pause and run speed set by the previous interreinforcer interval, with the reinforcer duration setting how long one reinforcer activates responding (after Bradshaw & Killeen, 2012; Rickard et al., 2009); knows nothing of the ratio requirement. After a reinforcer of duration 0 it makes one more response and stops, so give the session a time limit as well as a number of reinforcers, and a `max_steps` × `poll_interval` in `drive` that covers that limit |
| | `MprSubject` | Response rate set by the obtained reinforcement rate, the coupling of the schedule (`("FR", n)`, `("VR", n)` or `"interval"`, passed by the experimenter) and the response time, after Killeen's Mathematical Principles of Reinforcement; optional pause of a fraction of the last interval after each reinforcer; published parameters by default (rats on VR, Killeen & Sitomer, 2003; pigeons on FI, Killeen, 2023) |
| | `MatchingSubject` | Shifts responding toward the operandum with the higher local reinforcement rate (melioration; Herrnstein & Vaughan, 1980) |
| | `RaCSubject` | Two operanda (target, alternative) responding by Resurgence as Choice: the values of the options are temporally weighted histories of the session reinforcement rates, so the target recovers when the alternative is extinguished (resurgence); published simulation parameters by default (Shahan & Craig, 2017) |
| | `TrialSubject` (`experiment_io.hw.backends.trial_subject`) | Correct on a set proportion of trials in matching-to-sample and Go/NoGo, with an exponential latency; no learning |
| Serial | `SerialOperandum`, `MultiSerialOperandum`, `SerialReinforcer`, `open_serial` (`experiment_io.hw.backends.serial`) | A device that speaks newline-delimited JSON over any stream with `readline` / `write` / `flush`; `open_serial` opens a real port with pyserial |
| HIL | `HilBridge` (`experiment_io.hw.backends.hil_bridge`) | Talks to an apparatus in another process, such as `contingency-hil`, over the standard input and output of a program it starts or over TCP; `split()` and `reinforcers()` give the devices for `drive` |
| Decision on the device | `drive_device`, `device_schedule_from_spec`, `check_decision_clock`, `probe_fixture` (`experiment_io.device`) | Loads an atomic schedule onto a device that decides the contingency itself, runs it until a number of reinforcers, and fetches the device's report; see [Decision on the device](device-decision.md) |
| Real-time thread | `time_constraint` (`experiment_io.realtime`) | A context manager that runs the calling thread under the macOS time-constraint policy (period = the `poll_interval` you pass, computation = period / 5) and restores the standard policy on exit; elsewhere, or if the call fails, it changes nothing and its `RealtimeResult` says why |

Virtual subjects that serve several operanda do not respond during reinforcer access.

Under yoked VR and VI, `IrtCopyistSubject` reproduces the rate difference of Catania et al. (1977), VR responding faster, but not the convergence of the two rates in the midrange reported by Baum (1993): across pool sizes 5 to 200 and IRT variations (CV) 0.1 to 0.5, the ten-seed median of the reinforcement rate at which its VR / yoked VI rate ratio falls to 1.1 never lies within 300 to 600 reinforcers per hour. The yoked comparison (pool size 70 and CV 0.2, chosen from that sweep) is `tests/laws/test_ratio_vs_interval.py` in [operantkit-py](https://github.com/OperantKit/operantkit-py).

## References

- Baum, W. M. (1993). Performances on ratio and interval schedules of reinforcement: Data and theory. *Journal of the Experimental Analysis of Behavior*, 59(2), 245–264. https://doi.org/10.1901/jeab.1993.59-245
- Bradshaw, C. M., & Killeen, P. R. (2012). A theory of behaviour on progressive ratio schedules, with applications in behavioural pharmacology. *Psychopharmacology*, 222(4), 549–564. https://doi.org/10.1007/s00213-012-2771-4
- Catania, A. C., Matthews, T. J., Silverman, P. J., & Yohalem, R. (1977). Yoked variable-ratio and variable-interval responding in pigeons. *Journal of the Experimental Analysis of Behavior*, 28(2), 155–161. https://doi.org/10.1901/jeab.1977.28-155
- Herrnstein, R. J., & Vaughan, W. (1980). Melioration and behavioral allocation. In J. E. R. Staddon (Ed.), *Limits to action: The allocation of individual behavior* (pp. 143-176). Academic Press.
- Rickard, J. F., Body, S., Zhang, Z., Bradshaw, C. M., & Szabadi, E. (2009). Effect of reinforcer magnitude on performance maintained by progressive-ratio schedules. *Journal of the Experimental Analysis of Behavior*, 91(1), 75–87. https://doi.org/10.1901/jeab.2009.91-75
- Shahan, T. A., & Craig, A. R. (2017). Resurgence as choice. *Behavioural Processes*, 141, 100–127. https://doi.org/10.1016/j.beproc.2016.10.006
- Tanno, T., & Silberberg, A. (2012). The copyist model of response emission. *Psychonomic Bulletin & Review*, 19(5), 759–778. https://doi.org/10.3758/s13423-012-0267-1
