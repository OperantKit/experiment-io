# Rust の装置のインタフェース

:gb: [English](../en/apparatus-interface.md)

[`crates/experiment-io`](../../crates/experiment-io) にある crate `experiment-io` は、Rust のプログラムのための、セッションと装置の間のインタフェースです。装置は、反応を受ける入力と、名前の付いた出力を持ち、出力は入れたり切ったりできます。出力が何の役をするかは、インタフェースでは決めません。給餌器も灯も音も同じ形で動かし、それが強化子なのか刺激なのかを知っているのは、セッションを進めるコードだけです。

この crate は、ほかの crate に依存しません。中にあるのは、型と、2 つの時計と、機材を使わない試験用の装置です。**実際の装置につなぐ実装は入っておらず、この crate を使う OperantKit のコマンドもありません。** シリアルの装置でのセッションは、Python のパッケージで実行します。

```toml
[dependencies]
experiment-io = { git = "https://github.com/OperantKit/experiment-io" }
```

Rust 1.84 以上が要ります。crates.io には出していません。API は安定していません。

## 部品

| 部品 | 中身 |
|---|---|
| `Apparatus` | ホストが判断する装置。`poll` は、届いた物を届いた順に追加する。`set_output` は、出力を入れる (`On`)、切る (`Off`)、決めた時間だけ入れる (`Pulse`)。`Pulse` は、時間が来ると装置が自分で切る |
| `DecidingApparatus` | 装置が `Program` に従って自分で判断し、ホストは聞くだけになる |
| `ApparatusEvent` | 装置から届く物。反応、同期パルス、装置の不具合、接続の失敗と回復。自分で判断する装置からは、出力の入・切も届く |
| `PortError` | 命令が実行されなかった理由。`Down` (何も送っていない) と `WriteFailed` (届いたかもしれない) の後も、セッションは続く。`Lost` ではセッションが終わる |
| `Clock` | セッションの時刻 (秒)。`HostClock` はホストの単調に進む時計、`ManualClock` は指示したときだけ進む時計 |
| `ScriptedApparatus` | 機材を使わない装置。出来事は台本 (時刻と出来事の一覧) のとおりに起き、受けた命令を、呼ばれた時刻と一緒に残す |
| `SyncPulses` | [同期パルス](sync-pulses.md)の設定 |

反応と接続の失敗は 1 本の列で届くので、その間の順序が分かります。接続が切れる前に届いた反応は、`LinkDown` より前に並びます。切れた接続を開き直すのは装置の実装で、つながると `LinkUp` を知らせます。`poll` が `LinkUp` を渡すまでは、その接続の出力への命令は `Down` になります。送れなかった命令を、後から送り直すことはありません。命令が送れなかったら、もう一度 `poll` を呼びます。失敗の前に届いていた反応と、まだ受け取っていなければ接続の失敗が、この順に届きます。それを先に記録し、そのあとで送れなかった命令を記録できます。

## 台本の装置で灯と給餌器を動かす

赤い灯を最初の反応まで点け、反応があったら給餌器を動かす例です。

```rust
use experiment_io::{
    Apparatus, ApparatusEvent, ApparatusInfo, Clock, ManualClock, OutputCommand, PortError,
    ResponseSample, ScriptedApparatus,
};

fn main() -> Result<(), PortError> {
    let info = ApparatusInfo {
        inputs: vec!["left_key".into()],
        outputs: vec!["left_red".into(), "feeder".into()],
    };
    let (red, feeder) = (0, 1);

    // 開始から 2.5 秒後に反応が 1 回ある。
    let peck = ResponseSample { input: 0, device_time: None, seq: None };
    let script = vec![(2.5, ApparatusEvent::Response(peck))];
    let mut apparatus = ScriptedApparatus::new(info, script);
    let mut clock = ManualClock(0.0);

    apparatus.open(&mut clock)?;
    apparatus.set_output(clock.now(), red, OutputCommand::On)?;
    let mut events = Vec::new();
    while events.is_empty() {
        clock.wait(0.5);
        apparatus.poll(clock.now(), &mut events)?;
    }
    apparatus.set_output(clock.now(), red, OutputCommand::Off)?;
    apparatus.set_output(clock.now(), feeder, OutputCommand::Pulse { seconds: 3.0 })?;
    apparatus.close();

    let sent: Vec<_> = apparatus.commands().iter().map(|c| (c.time, c.output, c.command)).collect();
    assert_eq!(
        sent,
        [
            (0.0, red, OutputCommand::On),
            (2.5, red, OutputCommand::Off),
            (2.5, feeder, OutputCommand::Pulse { seconds: 3.0 }),
        ]
    );
    Ok(())
}
```

この時刻は、ホストが命令した時刻です。出力が実際に変わった時刻は、装置が知らせてくるときにしか分かりません。

## Python のパッケージですることを、このインタフェースで書く

3 列目は、Rust ではどこが受け持つかです。

- **crate**: この crate にある。
- **装置**: 装置ごとの `Apparatus` の実装。この crate には入っていない。
- **セッション**: `Apparatus` を使ってセッションを進めるコード。

| Python | Rust | 受け持ち |
|---|---|---|
| **反応と出力** | | |
| `ResponseSample` | `ResponseSample`。装置が付けた時刻は `device_time` に入る。`metadata` は無い | crate |
| `Operandum.poll()` | `Apparatus::poll`。全部の入力の分が 1 度に来る | crate |
| `Reinforcer.deliver(duration)` | `set_output(…, Pulse { seconds })` | crate |
| オペランダム・強化子の装置の `close()` | `Apparatus::close` | crate |
| `RecordingReinforcer` | `ScriptedApparatus::commands`。呼ばれた時刻も残る | crate |
| `VirtualOperandum` と模擬の被験体 | 決めた時刻の反応なら `ScriptedApparatus`。被験体のモデルは、インタフェースに含まない | crate、セッション |
| **時刻** | | |
| `Clock` と、模擬の時計の `advance` | `Clock::now` と `Clock::wait` | crate |
| `ManualClock` | `ManualClock` | crate |
| `host_clock()` | `HostClock` | crate |
| `time_constraint` (`realtime`) | インタフェースに含まない。装置を読むスレッドの設定になる | 装置 |
| **セッションの進行** | | |
| `drive(…)` | `poll`・`set_output`・`Clock::wait` の繰り返し | セッション |
| 強化子への接近中の反応 | その間も `poll` を呼び続ける | セッション |
| 複数のオペランダムと、届いた順 | 出来事の順。装置に無い入力の反応は、装置の実装が捨てる | crate、装置 |
| `on_response(sample, now)` | `device_time` を、セッションが記録に書く | セッション |
| `SessionDriverLike` | 要らない。セッションは自分のコードを直接呼ぶ | セッション |
| `TrialSubject` | セッションの側の、反応の出どころ | セッション |
| **切れたポート** | | |
| `DeviceDisconnected` | `LinkDown`。開き直せないときは、エラー `Lost` | crate |
| `PortDisconnected`・`PortReconnected` | `LinkDown`・`LinkUp`。その接続の入力と出力が入る。切れた時刻は、セッションが覚えておく | crate |
| `ReinforcerUndelivered` | `set_output` が `Down` (`attempted` が偽の場合) か `WriteFailed` (`attempted` が真の場合) を返す | crate |
| `reopen`・`reconnect_interval` | 実装の設定 | 装置 |
| 書き込みを待つ時間の上限 | 越えたら `WriteFailed` | 装置 |
| **シリアルの装置と、別のプロセスの装置** | | |
| `SerialOperandum`・`MultiSerialOperandum`・`SerialReinforcer`・`open_serial` | ポート 1 本につき実装 1 つ。入力と出力をまとめて持つ。ポートを独占するか共有するかも、実装の設定 | 装置 |
| 書くだけの 2 本目のポート | 同じ実装に、出力だけの接続を足す。その `LinkDown` の `inputs` は空になる | 装置 |
| `HilBridge` の `start()`・`stop()` | `open`・`close` | 装置 |
| `HilBridge.deliver`・`HilBridge.reinforcers()` | `set_output(…, Pulse { seconds })` | crate |
| `HilBridge.set_stimulus(name, on)` | `set_output(…, On)`・`set_output(…, Off)` | crate |
| プログラムや装置の `error` の行 | `Fault` | crate |
| contingency-rs の文字の行 ([`serial_backend.rs`](https://github.com/OperantKit/contingency-rs/blob/main/src/hw/serial_backend.rs)) | `Pulse` は `D` の行、`On`・`Off` は `S` の行。`D` の行にある大きさは、実装が決めて書く。`device_time` は `None` | 装置 |
| **同期パルス** | | |
| `SyncPulses`・`intervals_us()` | `SyncPulses`・`intervals_us`。断る設定は同じで、同じ種からは同じ間隔が出る。既定の値は無く、`mode`・`interval`・`width`・`seed` を全部渡す | crate |
| `SyncPulses.command()` | 実装が、設定を自分の装置の形で書く | 装置 |
| `configure_sync_pulses` | `request_sync_pulses`。`open` の後、セッションが始まる前に呼ぶ | crate |
| `SyncPulse`・`on_sync_pulse` | `ApparatusEvent::SyncPulse`。セッションの時刻は、セッションが付ける | crate |
| `SyncPulseClock` | `ScriptedApparatus` の台本に、`intervals_us` から求めた時刻で `SyncPulse` を並べる | crate |
| **[機器での判断](device-decision.md)** | | |
| `drive_device(…)` | `DecidingApparatus` の `load`・`start`・`poll` の繰り返し | セッション |
| `load` の中身 | `Program`。規則は、装置だけが読む文字列 | crate |
| `DeviceUnsupportedError` と、返事をしない装置の `OSError` | `load`・`start` のエラー `Refused`・`NoReply` | crate |
| `device_schedule_from_spec`・`SUPPORTED_ON_DEVICE`・`SEEDED_ON_DEVICE`・`check_decision_clock` | インタフェースに含まない。スケジュールの名前を使うため | セッション |
| `DeviceEvent` | `Response`・`OutputEdge` | crate |
| `DeviceStatus` | `LinkDown`・`LinkUp`・`RunStopped`・`RunStarted`。切断の後に続きが始まったことと、装置の時計とセッションの時刻の対応は、セッションが求める | crate、セッション |
| `DeviceRun` | セッションが数える。装置の報告は `Report` | セッション |
| `probe_fixture` | インタフェースに含まない。装置に 1 行ずつ送り、返事を 1 行ずつ読む関数 | 装置 |

出力の大きさは、インタフェースに含みません。Python のパッケージも、大きさは送りません。
