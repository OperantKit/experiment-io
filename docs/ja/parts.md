# 装置と仮想被験体

:gb: [English](../en/parts.md)

## レバーが 2 つの並立スケジュール

並立 FR 5 FR 5 スケジュールを 2 つの仮想オペランダムで動かし、オペランダムごとに 1 台の給餌器を対にして、強化子を 10 回提示するまで続けます。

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
subject = MultiVirtualSubject(rates_hz=[2.0, 0.5], seeds=[1, 2])  # 種を固定したポアソン型の反応者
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

速いほうの反応者 (毎秒 2 反応) が 10 回のうち 9 回の強化子を得ました。どの強化子も、比率を満たしたオペランダムと対になった給餌器が提示しています。時計には 1 回の提示ごとに 3 秒の強化子への接近時間が含まれます。`MultiVirtualOperandum` と `RecordingReinforcer` を `MultiSerialOperandum` と `SerialReinforcer` に置き換えると、同じセッションがマイコンで動きます。

## 装置・被験体・関数

| 部分 | 名前 | 役目 |
|---|---|---|
| ループ | `drive`、`SessionDriverLike` | `SessionDriverLike` のメソッドを持つセッション (ふつうは `session_runner.SessionRunner`) を、終わるまで装置から動かします。`max_duration` と `max_steps` でループの上限を決め、`on_response` は各反応をセッションの時刻とともに受け取ります |
| インタフェース | `Clock`、`Operandum`、`Reinforcer`、`ResponseSample` (`experiment_io.hw`) | 装置の実装が備えるべきもの |
| 仮想の装置 | `ManualClock`、`VirtualOperandum`、`MultiVirtualOperandum`、`RecordingReinforcer` | 模擬の時間、模擬のオペランダム、提示を 1 回ずつ記録する強化子の装置 |
| 仮想被験体 | `VirtualSubject`、`MultiVirtualSubject` | ポアソン型の反応者 (反応間時間が指数分布)。複数版はオペランダムごとに 1 つ |
| | `ScallopSubject` | 直前の強化子からの時間とともに反応率が上がります。FI では強化後休止 (PRP) のあとに反応が加速します |
| | `SpacedRespondingSubject` | どの反応間時間 (IRT) が強化されるかで IRT が形作られます |
| | `IrtCopyistSubject` | 強化された IRT を写します (Tanno & Silberberg, 2012) |
| | `MagnitudeSensitiveSubject` | 一つ前の強化間間隔で休止と走行の速さが決まり、強化子の長さで強化子 1 回が反応を活性化する時間が決まります (Bradshaw & Killeen, 2012; Rickard et al., 2009 に基づく)。比率の要求数は知りません。長さ 0 の強化子のあとは 1 回だけ反応して止まるので、強化子の数だけでなく時間の終了条件も付け、`drive` の `max_steps` × `poll_interval` をその時間より長くしてください |
| | `MprSubject` | 得た強化率、スケジュールの結合 (`("FR", n)`、`("VR", n)`、`"interval"` のどれかを実験者が渡します)、反応にかかる時間で反応率が決まります (Killeen の強化の数理原理、MPR)。強化子のあとに直前の強化間間隔の一定の割合だけ反応を止める休止を付けられます。既定は原典の公表値です (VR のラット、Killeen & Sitomer, 2003。FI のハト、Killeen, 2023) |
| | `MatchingSubject` | 局所的な強化率が高いオペランダムへ反応を移します (逐次改良; Herrnstein & Vaughan, 1980) |
| | `RaCSubject` | 2 つのオペランダム (標的・代替) を、選択としての再燃 (Resurgence as Choice) で反応します。選択肢の価値はセッションごとの強化率の履歴を時間で重みづけた平均で、代替を消去すると標的の反応が戻ります (再燃)。既定は原典の模擬に使われた値です (Shahan & Craig, 2017) |
| | `TrialSubject` (`experiment_io.hw.backends.trial_subject`) | 見本合わせと Go/NoGo で、決めた割合の試行に正答します。反応潜時は指数分布で、学習はしません |
| シリアル | `SerialOperandum`、`MultiSerialOperandum`、`SerialReinforcer`、`open_serial` (`experiment_io.hw.backends.serial`) | `readline` / `write` / `flush` を持つ任意のストリームで、改行区切りの JSON を話す装置。`open_serial` は pyserial で実際のポートを開きます |
| HIL | `HilBridge` (`experiment_io.hw.backends.hil_bridge`) | `contingency-hil` など、別のプロセスで動く装置とやりとりします。起動したプログラムの標準入出力か TCP を使い、`split()` と `reinforcers()` が `drive` に渡す装置を返します |
| 機器での判断 | `drive_device`、`device_schedule_from_spec`、`check_decision_clock`、`probe_fixture` (`experiment_io.device`) | 随伴性を自分で判断する機器に単一のスケジュールを載せ、決めた数の強化子まで動かし、機器の報告を受け取ります。[機器での判断](device-decision.md) を参照 |
| 時間制約スレッド | `time_constraint` (`experiment_io.realtime`) | 呼び出したスレッドを macOS の時間制約ポリシー (周期 = 渡した `poll_interval`、計算時間 = 周期の 1/5) で動かし、抜けるときに標準のポリシーへ戻す context manager。macOS 以外や呼び出しに失敗したときは何も変えず、返す `RealtimeResult` に理由が入ります |

複数のオペランダムを受け持つ仮想被験体は、強化子への接近中は反応しません。

ヨークした VR と VI で、`IrtCopyistSubject` は Catania et al. (1977) の反応率の差 (VR のほうが速い) を再現しますが、Baum (1993) が報告した中程度の強化率での 2 つの反応率の収束は再現しません。プールの大きさ 5〜200、IRT のばらつき (CV) 0.1〜0.5 の範囲で、VR とヨークした VI の反応率の比が 1.1 まで下がる強化率の 10 シード中央値は、1 時間あたり 300〜600 回の範囲に一度も入りませんでした。ヨーク比較 (プールの大きさ 70、CV 0.2。この範囲から選んだ値) は [operantkit-py](https://github.com/OperantKit/operantkit-py) の `tests/laws/test_ratio_vs_interval.py` です。

## 参考文献

- Baum, W. M. (1993). Performances on ratio and interval schedules of reinforcement: Data and theory. *Journal of the Experimental Analysis of Behavior*, 59(2), 245–264. https://doi.org/10.1901/jeab.1993.59-245
- Bradshaw, C. M., & Killeen, P. R. (2012). A theory of behaviour on progressive ratio schedules, with applications in behavioural pharmacology. *Psychopharmacology*, 222(4), 549–564. https://doi.org/10.1007/s00213-012-2771-4
- Catania, A. C., Matthews, T. J., Silverman, P. J., & Yohalem, R. (1977). Yoked variable-ratio and variable-interval responding in pigeons. *Journal of the Experimental Analysis of Behavior*, 28(2), 155–161. https://doi.org/10.1901/jeab.1977.28-155
- Herrnstein, R. J., & Vaughan, W. (1980). Melioration and behavioral allocation. In J. E. R. Staddon (Ed.), *Limits to action: The allocation of individual behavior* (pp. 143-176). Academic Press.
- Rickard, J. F., Body, S., Zhang, Z., Bradshaw, C. M., & Szabadi, E. (2009). Effect of reinforcer magnitude on performance maintained by progressive-ratio schedules. *Journal of the Experimental Analysis of Behavior*, 91(1), 75–87. https://doi.org/10.1901/jeab.2009.91-75
- Shahan, T. A., & Craig, A. R. (2017). Resurgence as choice. *Behavioural Processes*, 141, 100–127. https://doi.org/10.1016/j.beproc.2016.10.006
- Tanno, T., & Silberberg, A. (2012). The copyist model of response emission. *Psychonomic Bulletin & Review*, 19(5), 759–778. https://doi.org/10.3758/s13423-012-0267-1
