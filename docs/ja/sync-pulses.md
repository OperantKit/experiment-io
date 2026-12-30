# 同期パルス

:gb: [English](../en/sync-pulses.md)

自分の時計で記録する装置 (電気生理・フォトメトリ・カメラなど) とセッションの時刻を合わせるために、機器は、セッションの間、同じパルスをその全部へ出せます。それぞれの装置がパルスの来た時刻を記録し、後でその時計を機器の時計に対応づけます。パルスを出す時点は機器が決め、機器自身の時計で時刻を付けます。ホストはセッションの前に設定を渡すだけです。**既定では切**で、設定を渡さなければ、機器には何も送らず、記録も増えません。

設定は `SyncPulses` (`experiment_io` から import できます) に入れます。

| 設定 | 既定 | 意味 |
|---|---|---|
| `mode` | `"random"` | `"random"`: 間隔が変わるので、装置が一部を取り逃しても、間隔の並びからどのパルスかが分かる (Akam et al., 2022)。`"fixed"`: いつも同じ間隔。規則的な信号が要る装置のための物で、取り逃しがあると対応が決まらない |
| `interval` | `5.0` | 立ち上がりから次の立ち上がりまでの秒数。乱数のときは、`interval` の 0.1〜1.9 倍の一様分布の平均。固定のときはその間隔。最大 1000 |
| `width` | `0.05` | パルスが ON の秒数。0.001 以上で、最も短い間隔の半分以下 |
| `seed` | 毎回新しく引く | 乱数の間隔を決める。同じシードなら同じ間隔になる |

パルスは 1 つずつ `SyncPulse` として届きます。`id` (1 から。抜けた番号は、行が失われたパルス)、`device_time` (機器の時計での立ち上がりの時刻)、`ts` (セッションの時刻) を持ちます。受け取り方はバックエンドごとに違います。

| バックエンド | 方法 |
|---|---|
| 機器での判断 | `drive_device(..., sync_pulses=SyncPulses(), on_sync_pulse=...)` |
| シリアル、ホストでの判断 | セッションの前に `configure_sync_pulses(port, SyncPulses())` (`experiment_io.device`)、受け取りは `SerialOperandum(..., on_sync_pulse=...)`。セッションの時刻はホストの時計なので、`ts` は `None` |
| 仮想 | `ManualClock` の代わりに `SyncPulseClock(SyncPulses(), on_sync_pulse)`。信号は出さず、同じ `seed` の機器が出すはずのパルスを知らせる |

仮想の時計で、パルスを並べる例です。

```python
from experiment_io import SyncPulses
from experiment_io.hw.backends.virtual import SyncPulseClock

pulses = []
sync_clock = SyncPulseClock(SyncPulses(interval=5.0, seed=7), pulses.append)
sync_clock.advance(20.0)
print([(p.id, p.device_time) for p in pulses])
# [(1, 4.008468), (2, 4.659562), (3, 13.266409), (4, 19.012782)]
```

パルスを出す機器は、命令を 1 つ多く受け取り、行を 1 種類多く送ります。設定は次のセッション 1 回だけに効きます。

```text
host -> device   {"cmd": "sync_pulse", "mode": "random", "interval": 5.0, "width": 0.05, "seed": 7}
device -> host   {"kind": "sync_pulse_set", ...}   or   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "sync_pulse", "id": 1, "ts": 17.2, "seq": 14}
```

パルスをログに書くには、session-recorder の `sync_pulse` の種類 (`SYNC_PULSE_CODEBOOK`) と `OklSink.write_custom` を使います。

## 参考文献

- Akam, T., Lustig, A., Rowland, J. M., Kapanaiah, S. K., Esteve-Agraz, J., Panniello, M., Márquez, C., Kohl, M. M., Kätzel, D., Costa, R. M., & Walton, M. E. (2022). Open-source, Python-based, hardware and software for controlling behavioural neuroscience experiments. *eLife*, 11, e67846. https://doi.org/10.7554/eLife.67846
