# experiment-io

:gb: [English README](README.md)

experiment-io は、セッションと装置をつなぎます。オペランダム (レバー、キー、ノーズポークのセンサ) から反応を読み、強化子の装置 (給餌器、ディッパー、ポンプ) を動かします。同じループが、模擬の時間で動く仮想被験体、シリアルポートにつないだマイコン、ハードウェア・イン・ザ・ループ (HIL) のプログラムのどれとも動きます。[OperantKit](https://github.com/OperantKit) の中では、[session-runner](https://github.com/OperantKit/session-runner) の下にあるハードウェア抽象化層 (HAL) です。

- **ハードウェアなしでセッションを試せます。** 種を固定した仮想被験体と手動の時計で、セッション全体が数ミリ秒で終わり、毎回同じ結果になります。
- **どの装置でも同じループです。** `drive` がオペランダムを読み、反応をセッションに渡し、反応したオペランダムと対になった装置に強化子を提示させます。
- **時間に基づくスケジュールも進みます。** 反応が来ないあいだも FI・VI・FT・VT・DRO と制限時間を判定します。

AI のコーディングエージェント向けの案内は [AGENTS.md](AGENTS.md) にあります。

## インストール


Python 3.11 以上が必要です。PyPI から入れます。配布名は `operantkit-experiment-io`、import 名は `experiment_io` です。依存するパッケージはありません。

```bash
pip install operantkit-experiment-io
pip install pyserial     # 任意: 実際のシリアルポートを開くときだけ
```

下の例ではセッションも必要です。セッションは session-runner とその下のパッケージが提供します。これも入れます。

```bash
pip install operantkit-session-runner
```

OperantKit 以外のパッケージは要りません。

## 例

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

## 含まれるもの

| 部分 | 名前 | 役目 |
|---|---|---|
| ループ | `drive`、`SessionDriverLike` | `SessionDriverLike` のメソッドを持つセッション (ふつうは `session_runner.SessionRunner`) を、終わるまで装置から動かします。`max_duration` と `max_steps` でループの上限を決め、`on_response` は各反応をセッションの時刻とともに受け取ります |
| インタフェース | `Clock`、`Operandum`、`Reinforcer`、`ResponseSample` (`experiment_io.hw`) | 装置の実装が備えるべきもの |
| 仮想の装置 | `ManualClock`、`VirtualOperandum`、`MultiVirtualOperandum`、`RecordingReinforcer` | 模擬の時間、模擬のオペランダム、提示を 1 回ずつ記録する強化子の装置 |
| 仮想被験体 | `VirtualSubject`、`MultiVirtualSubject` | ポアソン型の反応者 (反応間時間が指数分布)。複数版はオペランダムごとに 1 つ |
| | `ScallopSubject` | 直前の強化子からの時間とともに反応率が上がります。FI では強化後休止 (PRP) のあとに反応が加速します |
| | `SpacedRespondingSubject` | どの反応間時間 (IRT) が強化されるかで IRT が形作られます |
| | `IrtCopyistSubject` | 強化された IRT を写します (Tanno & Silberberg, 2012) |
| | `MprSubject` | 得た強化率、スケジュールの結合 (`("FR", n)`、`("VR", n)`、`"interval"` のどれかを実験者が渡します)、反応にかかる時間で反応率が決まります (Killeen の強化の数理原理、MPR)。強化子のあとに直前の強化間間隔の一定の割合だけ反応を止める休止を付けられます。既定は原典の公表値です (VR のラット、Killeen & Sitomer, 2003。FI のハト、Killeen, 2023) |
| | `MatchingSubject` | 局所的な強化率が高いオペランダムへ反応を移します (逐次改良; Herrnstein & Vaughan, 1980) |
| | `RaCSubject` | 2 つのオペランダム (標的・代替) を、選択としての再燃 (Resurgence as Choice) で反応します。選択肢の価値はセッションごとの強化率の履歴を時間で重みづけた平均で、代替を消去すると標的の反応が戻ります (再燃)。既定は原典の模擬に使われた値です (Shahan & Craig, 2017) |
| | `TrialSubject` (`experiment_io.hw.backends.trial_subject`) | 見本合わせと Go/NoGo で、決めた割合の試行に正答します。反応潜時は指数分布で、学習はしません |
| シリアル | `SerialOperandum`、`MultiSerialOperandum`、`SerialReinforcer`、`open_serial` (`experiment_io.hw.backends.serial`) | `readline` / `write` / `flush` を持つ任意のストリームで、改行区切りの JSON を話す装置。`open_serial` は pyserial で実際のポートを開きます |
| HIL | `HilBridge` (`experiment_io.hw.backends.hil_bridge`) | HIL のプログラムを起動し、その標準入力と標準出力でやりとりします |
| 機器での判断 | `drive_device`、`device_schedule_from_spec`、`check_decision_clock`、`probe_fixture` (`experiment_io.device`) | 随伴性を自分で判断する機器に単一のスケジュールを載せ、決めた数の強化子まで動かし、機器の報告を受け取ります。[機器での判断](#機器での判断) を参照 |
| 時間制約スレッド | `time_constraint` (`experiment_io.realtime`) | 呼び出したスレッドを macOS の時間制約ポリシー (周期 = 渡した `poll_interval`、計算時間 = 周期の 1/5) で動かし、抜けるときに標準のポリシーへ戻す context manager。macOS 以外や呼び出しに失敗したときは何も変えず、返す `RealtimeResult` に理由が入ります |

複数のオペランダムを受け持つ仮想被験体は、強化子への接近中は反応しません。

ヨークした VR と VI で、`IrtCopyistSubject` は Catania et al. (1977) の反応率の差 (VR のほうが速い) を再現しますが、Baum (1993) が報告した中程度の強化率での 2 つの反応率の収束は再現しません。プールの大きさ 5〜200、IRT のばらつき (CV) 0.1〜0.5 の範囲で、VR とヨークした VI の反応率の比が 1.1 まで下がる強化率の 10 シード中央値は、1 時間あたり 300〜600 回の範囲に一度も入りませんでした。ヨーク比較 (プールの大きさ 70、CV 0.2。この範囲から選んだ値) は [operantkit-py](https://github.com/OperantKit/operantkit-py) の `tests/laws/test_ratio_vs_interval.py` です。

### やりとりの形式

シリアルの装置。1 行に JSON オブジェクト 1 つ:

```text
device -> host   {"op": 0, "ts": 1.25, "kind": "response"}
host -> device   {"cmd": "reinforcer", "op": 0, "duration": 3.0}
```

pyserial の `Serial` をそのまま渡せます。`io.StringIO` のような文字列のストリームも渡せます。命令は UTF-8 のバイト列で書き、文字列のストリームには文字列で書きます。`timeout=0` では、改行がまだ届いていない途中の行が読めることがあります。`SerialOperandum` はその途中の分を取っておき、残りが届いてから 1 行として読むので、2 回の poll に分かれた反応も失われません。

並立スケジュールでは、1 本のポートで複数のオペランダムを扱えます。このときポートを読むのは `MultiSerialOperandum` だけで、`split()` が `op` ごとに 1 つのオペランダムを返します。`op` は `Conc(...)` の 1 つ目の成分が 0、2 つ目が 1、… です (1 本のポートに `SerialOperandum` を複数付けると、互いに相手の行を捨ててしまいます)。まとめて届いた反応は、オペランダムが違っても、`drive` が届いた順にセッションへ渡します。どのオペランダムにも当たらない `op` の行は捨て、その `op` ごとに 1 回だけ警告します。

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import MultiSerialOperandum, SerialReinforcer, open_serial

port = open_serial("/dev/ttyACM0")
operanda = MultiSerialOperandum(port, 2).split()
feeders = [SerialReinforcer(port, operandum_index=i) for i in range(2)]
```

セッションの途中でポートが失敗しても、装置に `reopen` (ポートを開き直して新しいストリームを返す関数) を渡してあれば、`drive` はセッションを続けます。セッションの時計、時間に基づくスケジュール、終了条件、ほかのポートの装置は止まりません。`drive` は失敗したポートを閉じ、`reopen` を別のスレッドで 0.5 秒 (`reconnect_interval`) ごとに、成功するまで回数の上限なしで呼びます。`reopen` が出す例外は、種類によらず「まだ開けない」とみなします。失敗の前に届いていた反応は記録されます。ポートが切れている間の反応は記録されません。装置がためておいて後で送ってきた場合は、届いたときのセッション時刻で記録されます。送れなかった強化子の命令は後から送り直さず、セッションはその強化子を普段どおり数えます。

`on_connection` は、そのたびに `PortDisconnected`、`PortReconnected`、`ReinforcerUndelivered` (`experiment_io` から import できます) のどれかを受け取るので、自分の記録に書けます。`drive` 自身がするのは、`reopen` が失敗したときに警告をログに出すことだけです。書くだけのポートが切れたことは、次の命令を送るときに初めて分かります。

`reopen` が無ければ、`drive` は `DeviceDisconnected` (`OSError` の一種。`experiment_io` から import できます) で止まります。`operation` は `"read"` か `"write"`、`__cause__` はポートが出した元の例外です。`drive_device` も、自分の `reopen` が無ければ同じ形で止まります ([機器での判断](#機器での判断) を参照)。どちらの場合も、ポートが開いたまま何も送ってこないことは失敗とみなしません。被験体が反応しないときと見分けが付かないためです。セッションの上限は `max_duration` で決めてください。

```python
# requires pyserial and a device on the port
from experiment_io.hw.backends.serial import SerialOperandum, SerialReinforcer, open_serial

def reopen():
    return open_serial("/dev/ttyACM0")  # pyserial の Serial、timeout=0

port = reopen()
lever = SerialOperandum(port, operandum_index=0, reopen=reopen)
feeder = SerialReinforcer(port, operandum_index=0, reopen=reopen)
```

HIL のプログラム。標準入力と標準出力の 1 行に JSON オブジェクト 1 つ:

```text
host -> program  {"cmd": "start", "session_id": "..."}
                 {"cmd": "reinforcer", "op": 0, "duration": 3.0}
                 {"cmd": "stop"}
program -> host  {"event": "ready", "ts": 0.0}
                 {"event": "response", "op": 0, "ts": 1.25}
                 {"event": "reinforcer_done", "op": 0, "ts": 4.25}
                 {"event": "error", "msg": "..."}
```

時刻 (`ts`) は装置自身の時計の秒です。[セッションの時刻](#セッションの時刻) を参照してください。`HilBridge` に起動するプログラムを渡すには、`binary=` か環境変数 `OPERANTKIT_HIL_BINARY` を使います。

```python
# requires a HIL program that speaks the protocol above
from experiment_io.hw.backends.hil_bridge import HilBridge

bridge = HilBridge(binary="/path/to/hil-program")
```

### 同期パルス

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

### セッションの時刻

セッションは `drive` に渡した `clock` だけで進みます。`drive` は反応をセッションに渡すとき、その瞬間の `clock()` を時刻にします。装置の `ts` は `ResponseSample.timestamp` に記録として残り、セッションの時刻にはなりません。装置の行がホストに届くのは反応の 1〜7 ミリ秒後 (Teensy 4.1 と USB で測った値) で、そのときには `drive` がホストの時計で tick を既に進めています。装置の時刻を使うとセッションの時刻が戻り、スケジュールが `ScheduleStateError: Non-monotonic time` で止まります。そのため、装置の時計をホストの時計に合わせる必要はありません。上流のソースでは、Teensy のコアは、埋まっていない送信バッファを最後の書き込みから 75 マイクロ秒後に送り (`usb_serial.c` の [63](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L63) 行と [390](https://github.com/PaulStoffregen/cores/blob/27adf000f85619481a47233bb977b64ac41f71d8/teensy4/usb_serial.c#L390) 行)、pyserial の POSIX 版の read は `timeout=0` なら何も届いていないときすぐ戻る ([`serialposix.py` の 569〜578 行](https://github.com/pyserial/pyserial/blob/a5c48d445fbc1943d4fabf8d9090a50fda3172fd/serial/serialposix.py#L569-L578)) ので、行は届いた後の最初の poll で読まれます。1〜7 ミリ秒という値そのものは測定値で、どちらのソースからも導けません。

実際の装置では `experiment_io.host_clock()` を渡します。中身は `time.monotonic` で、その刻みが 1 ミリ秒より粗い環境でだけ `time.perf_counter` になります。Windows の Python 3.11 では `time.monotonic` が約 15.6 ミリ秒ずつ進むため、50 ミリ秒の強化子が 62〜78 ミリ秒と記録されました。`time.perf_counter` では 50.2〜51.6 ミリ秒でした (Teensy 4.1 で測った値)。2 つの時計は起点が違うので、1 つのセッションで呼ぶのは 1 回だけにします。

装置の時刻を残すには `on_response` を渡します。各サンプルと、それに付けたセッションの時刻を受け取ります。

```python
# requires the runner, lever and feeder from the examples above
log = []
drive(runner, [lever], [feeder], time.monotonic,
      on_response=lambda sample, t: log.append((sample.timestamp, t)))
```

セッションの `handle_response` / `handle_response_on` が `device_time` キーワードを受け付けるとき (`session_runner.SessionRunner` は受け付けます)、`drive` は装置の時刻も `device_time=sample.timestamp` として渡し、それがセッションの出来事に入ります (session-recorder の `OklSink` なら `response` 行の `device_time` 列)。2 引数のメソッドだけを持つセッションは、これまでどおりに呼ばれます。

仮想のオペランダムは自分で `clock` を進めるので、2 つの時刻は同じです。

強化子への接近中も、`drive` は `poll_interval` ごとに装置を読み、届いた反応をその時点でセッションに渡します。`end_reinforcement` の前にもう一度読むので、接近中の反応は記録の `reinforcer_start` と `reinforcer_end` のあいだに並びます。セッションはそれを記録しますが、スケジュールには数えません。ホストやポートが一時的に止まった後のように、1 回の読み取りで反応がまとめて届いたときは、強化子を生んだ反応より後の分を接近の始めに先に渡し、同じように、数えずに記録します。そのため、記録は反応が届いた順に並びます。仮想被験体は接近中は反応しません。

### 機器での判断

随伴性をどこで判断するかは研究者が選びます。ホスト (`drive` がセッションを進める) か、機器 (`drive_device`) かです。どちらかへ勝手に切り替わることはありません。機器とは JSON の行でやりとりします:

```text
host -> device   {"cmd": "load", "schedule": {"type": "FR", "params": {"n": 5}},
                  "reinforcer": {"op": 0, "duration": 0.05}, "stop_after": {"reinforcers": 20}}
                 {"cmd": "start"}   {"cmd": "stop"}   {"cmd": "report"}
device -> host   {"kind": "loaded", "firmware": "..."}   {"kind": "error", "code": "...", "msg": "..."}
                 {"kind": "started", "ts": 12.5, "seq": 0}
                 {"kind": "response", "op": 0, "ts": 13.1, "seq": 1}
                 {"kind": "reinforcer_start", ...}   {"kind": "reinforcer_end", ...}   {"kind": "stopped", ...}
```

`drive_device` はスケジュールを `{type, params}` の形 (適合試験の fixture と同じ形) で受け取り、ポートを開く前に検めます。通るのは `SUPPORTED_ON_DEVICE` の単一スケジュールだけで、乱数を使うもの (`SEEDED_ON_DEVICE`) には `seed` が要ります。通らないスケジュールは `DeviceUnsupportedError` になり、そのメッセージの最後にホストで動かす方法が書かれます。セッションの時刻は機器の時計です。`on_start(session_start, firmware)` は `started` の `ts` を受け取り、`on_event` は反応と強化子の始まり・終わりを機器の `ts` 付きで 1 つずつ受け取ります。`load` への返事が `error` なら `DeviceUnsupportedError`、`start` への返事が `error` なら `OSError` になり、どちらにも機器の `code` と `msg` が入ります。セッション中の `error` ではセッションは止まりません。戻り値の `DeviceRun` の `n_errors` がその件数で、`first_error` が最初の 1 件の `code` と `msg` です。式から形への変換とログの書き込みは、呼び出し側が行います。

セッションを終わらせるのは、強化子の数と `max_duration` だけです。ほかに起きたことは、`DeviceStatus` として `on_status` に渡します:

- **ポートが切れたとき** (`disconnected`、`reconnected`)。`reopen` があれば、`drive` と同じようにポートを開き直し、その後は読むだけです。`load`、`start`、`stop` は送りません。切れている間に機器が決めた数の強化子に達して止まっていることがあるので、`report` を求め、達していればセッションを終えます。`reopen` が無いときと、機器が `started` を返す前は、`DeviceDisconnected` を出します。
- **機器が途中で止まったとき** (`stopped`) と、再起動したとき。`drive_device` は受信を続け、スケジュールを入れ直しません。誰かが機器を開始させると、その後の事象は同じセッションに続き (`started`)、強化子の数は前の分と通算します。
- **切断か再起動の後の最初の行** (`resumed`)。機器の時計が始めからになったかと、失われた行の数が入ります。分からないものは `None` です。

セッションの時刻は逆戻りしません。機器の時計が始めからになったときは、最初の行まではホストの時計で進め、その後は機器の時計に一定の値を足します。機器自身の値は `device_time` に残ります。切断の間に機器がためていた行の `ts` は、再接続した時刻になります。

`DeviceRun.n_reinforcers` は記録できた強化子の数です。機器がそれより多く出した可能性があるときは、`reinforcers_exact` が偽になります。切断の間に終わったことは、`report` の `n` で見分けます。`n` に入らない強化子がある機器では、切断の間に終わっても気づけないことがあるので、`max_duration` を付けてください。たとえば contingency-bench の Teensy のファームウェアは、2,000 で数えるのをやめ、FT のように反応が先に無い強化子は数えません。

## 制限

- API は変わることがあります。
- ファームウェアは配布していません。シリアルの装置は上の JSON の行を話す必要があり、そのプログラムは自分で書きます。
- [contingency-rs](https://github.com/OperantKit/contingency-rs) の `contingency-hil` は TCP のサーバで、メッセージの形式も違うため、`HilBridge` からはそのままでは動かせません。`binary=` も `OPERANTKIT_HIL_BINARY` も無いとき、`HilBridge` は組み込みの相対パスを使いますが、contingency-rs はそこにプログラムを作りません。
- 実時間の時計では、`drive` は `time.sleep` で待ち、既定で 1 ミリ秒ごとに読みます (`poll_interval`)。ハードウェアでの時間の精度は測っていません。
- macOS の時間制約スレッド (`experiment_io.realtime`) は管理者権限なしで取れますが、計算時間を超えて動き続けたスレッドはカーネルが標準のポリシーへ戻します。
- 仮想被験体はモデルです。書いたスケジュールどおりにプログラムが強化子を提示することは示しますが、動物がどう振る舞うかは示しません。

## 開発

```bash
git clone https://github.com/OperantKit/experiment-io && cd experiment-io
python -m venv .venv
.venv/bin/python -m pip install -e ".[test]"
.venv/bin/pytest
```

## 参考文献

- Akam, T., Lustig, A., Rowland, J. M., Kapanaiah, S. K., Esteve-Agraz, J., Panniello, M., Márquez, C., Kohl, M. M., Kätzel, D., Costa, R. M., & Walton, M. E. (2022). Open-source, Python-based, hardware and software for controlling behavioural neuroscience experiments. *eLife*, 11, e67846. https://doi.org/10.7554/eLife.67846
- Baum, W. M. (1993). Performances on ratio and interval schedules of reinforcement: Data and theory. *Journal of the Experimental Analysis of Behavior*, 59(2), 245–264. https://doi.org/10.1901/jeab.1993.59-245
- Catania, A. C., Matthews, T. J., Silverman, P. J., & Yohalem, R. (1977). Yoked variable-ratio and variable-interval responding in pigeons. *Journal of the Experimental Analysis of Behavior*, 28(2), 155–161. https://doi.org/10.1901/jeab.1977.28-155
- Herrnstein, R. J., & Vaughan, W. (1980). Melioration and behavioral allocation. In J. E. R. Staddon (Ed.), *Limits to action: The allocation of individual behavior* (pp. 143-176). Academic Press.
- Shahan, T. A., & Craig, A. R. (2017). Resurgence as choice. *Behavioural Processes*, 141, 100–127. https://doi.org/10.1016/j.beproc.2016.10.006
- Tanno, T., & Silberberg, A. (2012). The copyist model of response emission. *Psychonomic Bulletin & Review*, 19(5), 759–778. https://doi.org/10.3758/s13423-012-0267-1

## ライセンス

MIT です。[LICENSE](LICENSE) を参照してください。
