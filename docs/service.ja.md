# quietの連続運転と自動起動

VDX 6710-54のNOS 4.1.3cでは、通常起動のrunlevel 3で`/etc/rc.d/rc`が`rc3.d/S*`を実行する。検証機では、この起動処理にサービスを登録し、`--preset quiet --continuous --boot-wait 300`を渡すようにした。

| 用途 | 配置先 |
| --- | --- |
| 制御プログラム | `/usr/local/lib/vdx6710-fanctl/vdx6710_fanctl.py` |
| サービススクリプト | `/etc/rc.d/init.d/vdx6710-fanctl` |
| 自動起動リンク | `/etc/rc.d/rc3.d/S99zz-vdx6710-fanctl` |
| 停止リンク | `rc0.d`、`rc1.d`、`rc6.d`の`K01vdx6710-fanctl` |
| PIDファイル | `/var/run/vdx6710-fanctl.pid` |
| JSONログ | `/var/log/vdx6710-fanctl.log` |

起動スクリプトは制御プロセスをログインシェルから独立して起動する。そのプロセスは温度、風向、回転数などを読み取り、300秒を期限に準備が整うのを待つ。条件がそろうとログに`boot_ready`を記録し、運転を始める。 [vdx6710-fanctl.init](../scripts/vdx6710-fanctl.init)

本体のrootシェルで、サービスの状態と直近のログを確認する。

```sh
/etc/init.d/vdx6710-fanctl status
tail -n 5 /var/log/vdx6710-fanctl.log
```

`status`の`running`には準備待ちも含まれる。ログで`preset`が`quiet`の`sample`が更新されていれば、温度と回転数を読みながら運転を続けていると判断できる。

手動で起動・停止するときは、次のコマンドを使う。異常で停止した場合は、原因を解消してから手動で`start`を実行するか、次回の本体起動で運転を再開できる。

```sh
/etc/init.d/vdx6710-fanctl start
/etc/init.d/vdx6710-fanctl stop
```

自動起動を無効にする場合は、サービスを停止してから`/etc/rc.d/rc3.d/S99zz-vdx6710-fanctl`の専用リンクを削除する。

自動起動は検証機を`reload system`で再起動し、COM13で確認した。再起動を確定してから約118秒後、ログイン前のシリアル出力にサービスの起動メッセージが出た。再ログイン後にカーネルの起動IDの変化を確かめ、起動メッセージと同じPIDでサービスが動いていることを確認した。 [Network OS 4.1 コマンドリファレンス](https://documentation.extremenetworks.com/Active_Archive/networkos/SW/41x/53-1003115-01_CmdNetworkOS_4.1.0_CRG_Feb2014.pdf#page=651)

再起動後の実測では、運転開始から約182秒後の最高温度が44℃だった。`quiet`は標準を選び、回転数はユニットごとの最小値で3,593／3,557 RPMだった。

実機に配置したプログラムの判定部分に模擬温度を入力したところ、52℃で高速を選び、48℃以下が20秒続くと標準へ戻った。 [配備と再起動の検証記録](../results/quiet-deployment.json)
