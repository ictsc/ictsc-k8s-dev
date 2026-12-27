# Longhorn の容量不足とディスク移行

## 次の prod の容量（2026-12-27）

2026-12 の prod は本戦後に撤去済み。次に作るときは、worker の Longhorn 専用 SSD を
最初から100 GiBにする（`terraform/vars.tf` の `longhorn_disk_size`）。
SSD は東京ゾーンで1本 月3,850円（40 GBは1,540円、2026-10-01の料金）。
worker 3台なら40 GB構成より月6,930円高い。

撤去前7日間のピークと、次の設定は次のとおり。

| 対象 | 2026-12 の容量 | ピーク | 次の設定 |
| --- | --- | --- | --- |
| worker の Longhorn SSD | 40 GiB × 4、100 GiB × 2 | 40 GiB側で34.2 GiB（85%） | 100 GiB |
| Prometheus PVC | 15 GiB | 8.5 GiB（実ディスクは31.9 GiB） | 20 GiB、`retentionSize` 14GB |
| Grafana PVC | 1 GiB | 82% | 5 GiB |
| PostgreSQL PVC | 2 GiB | 40% | 5 GiB |
| Tempo PVC | 20 GiB | 6% | 変更なし |
| NFS | 20 GiB | 16% | 変更なし |

Prometheus の実ディスク使用量が PVC の2倍を超えたのは、snapshot と、削除済みブロックが
解放されずに残ったため。容量だけ増やしても再発するので、
`manifest/envs/prod/resources/longhorn-maintenance.yaml` で毎日 snapshot-cleanup と
filesystem-trim を実行する。手動で取った snapshot は消えないので、作業後に自分で消す。


## 2026-10-28 の dev 拡張

dev の Longhorn 専用 SSD は、容量不足に対するユーザー承認（各ディスクを
従来の2〜3倍まで拡張可）を受け、worker 1/2/3 とも20 GiBから40 GiBへ
コピー・切替した。OSディスクは変更していない。旧20 GiBディスクは切り離して
一時保持した後、ユーザーの許可を受けて3本とも削除した（[#36](https://github.com/ictsc/ictsc-k8s-dev/pull/36)）。
現在のLonghorn専用ディスクは各workerで40 GiBとなり、旧構成の2倍。
削除前に旧ディスク3本のdetached、worker 3台Ready、Longhorn全8 volume healthyを確認した。
削除後は旧ディスク3本がSakura APIで404、新ディスク3本が200、dev Terraformは差分なし。

対応したPRは [#29](https://github.com/ictsc/ictsc-k8s-dev/pull/29)、
[#30](https://github.com/ictsc/ictsc-k8s-dev/pull/30)、
[#31](https://github.com/ictsc/ictsc-k8s-dev/pull/31)、
[#32](https://github.com/ictsc/ictsc-k8s-dev/pull/32)、
[#33](https://github.com/ictsc/ictsc-k8s-dev/pull/33)、
[#34](https://github.com/ictsc/ictsc-k8s-dev/pull/34)。Prometheus PVCは
20 GiBへ拡張した。切替時は1台ずつcordon/drain・正常停止し、Sakura APIで
OSディスクIDと新データディスクIDを確認してから起動した。TalosのXFSとLonghornが
各ディスク約40 GiBを認識し、3 workerがReadyに復帰した。
切替後、devのLonghorn全8 volumeがhealthy、PostgreSQLが3/3 Ready、
Prometheus・Grafana・Tempo・OpenTelemetry CollectorがReady、Argo CD rootと
各監視ApplicationがSynced/Healthyであることを確認した。

worker 2の停止前、CNPG primaryをworker 1へswitchoverし、PostgreSQLの
3 PVCのLonghorn replica数をそれぞれ1から2へ変更した。これらは稼働中volumeへの
直接変更であり、StorageClassの値は変更していない。今後PVCを作り直す場合は
StorageClassとレプリカ配置を再確認する。クラウドコピーは元ディスクの稼働中に
作成したため、そのコピーだけを整合済みバックアップとして扱わない。

## 2026-10-01 の prod 方針と復旧記録

2026-10-01時点のprod方針では、物理ディスクは既存の20 GiBを維持する。
prodの有料ディスク追加・拡張は実施していない。以下の拡張案はprodの未採用検討記録。
ログは7日、Prometheusのメトリクスは15日・8 GB上限を維持する。
ユーザー承認のもと、worker 1のOS領域へ停止済みPrometheus replicaをコピーし、
全7ファイルのバイト単位の一致を確認してからPrometheusのPVCを再作成した。
旧メトリクスは通常の画面からは参照できない。
退避先はworker 1の `/var/longhorn-recovery/20261001-prometheus-worker1`、
一致確認記録は同階層の `.verified` ファイル。
これは障害時replicaのコピーであり、アプリケーションとしての復元検証は未実施。
OSディスクと同時に失われるため恒久バックアップとして扱わない。
この退避先はLonghornへ登録していない。

追加確認で `postgres-3` が `pg_wal/RECOVERYHISTORY` のfsync時に
`No space left on device` で再起動していた。primaryとpostgres-2はReady。
DBのファイルシステム内の満杯とLonghorn物理ディスク満杯は分けて確認する。
空き容量が戻った後も旧primaryのpostgres-1にはI/O errorが残ったため、
standby 2台のSQL応答・同一WAL再生位置を確認してからPodを再起動した。
postgres-2がprimaryへ昇格し、postgres-1/3のstreamingと全3台Readyを確認済み。
DBのPVCは削除していない。Longhorn全7volumeがhealthyへ復旧した。

Omniのクラスタetcd定期バックアップは `s3 store is not initialized` で失敗していた。
prod CPから手動snapshotを取得し、SHA-256チェックサムを検証してから
Kubernetes 1.36.4→1.36.5の更新をapplyした。
更新完了後、全6nodeのv1.36.5/Ready、Omni ready、DB 3/3 Ready、
全7volume healthy、scoreserver frontend/backend各2/2 Ready、Prometheus 2/2 Readyを確認した。
Omni Terraformの再planは差分なし。
snapshotはGit除外の `.omni/backups/ictsc-prod-before-k8s-1.36.5-20261001.snapshot`
（mode 600）。Omni本体のバックアップとは別物。定期バックアップ先の設定は未解決。

Discord通知先は `monitoring/alertmanager-discord` とさくらSecret Managerの
`prod-discord-webhook` をユーザー指定の値へ更新し、Alertmanagerへの読み込みを確認した。
Webhookの値はGitへ保存しない。Longhorn容量・degraded/faultedの4ルールを追加し、
評価正常と3disk・7volumeのメトリクス収集を確認済み。
送信先切替後にDiscord通知カウンターが16→17へ増加し、失敗カウンターは全理由0。
復旧中に停止したroot／kube-prometheus-stackのArgo CD自動同期は元へ戻した。

## 2026-10-01 の DB PVC 拡張

復旧後の `CNPGClusterLowDiskSpaceWarning` は、DB PVC内の使用率が70%を5分超えた警告。
各PVCは1Giで72〜75%使用、WALは約600MiB（`wal_keep_size=512MB`）、DBデータは約39MiBだった。
物理ディスクには空きがあり、ユーザー承認のもとprodのDB PVCだけを2Giへ拡張した。
設定は `manifest/envs/prod/values/regalia-postgres.yaml` の `cluster.storage` に保持する。

最初の拡張はLonghornの予約容量制限で拒否された。worker-3にDB replicaが2つあり、
追加1Giで `StorageScheduled` が `(StorageMaximum - StorageReserved)` を超えていた。
物理空きと予約可能容量は別なので、物理空きだけで拡張可否を判断しない。
postgres-1のreplicaを安全なevictionでworker-3からworker-1へ移し、新replicaのRW・healthyを確認。
3ノードの予約容量を均等化してからCNPGが既存PVCを拡張した。予約率・over-provisioningは変更していない。

全3PVCのcapacity=2Gi、ファイルシステム使用率36〜38%・空き約1.3GiBを確認。
`FileSystemResizePending` はkubeletによるオンライン拡張で解消し、Pod再起動やPVC削除は不要だった。
DBは3/3 Ready、primaryはpostgres-2のまま、standby 2台のstreamingとGitOps Synced/Healthyを確認した。
将来の拡張時も、先にreplica配置・予約容量・実空きを確認する。

## 2026-10-01 の prod 障害

worker 1/3 の専用 SSD (各20 GiB) が満杯になり、Prometheus の10 GiBボリューム
`pvc-72e7dca7-ccc8-437e-8c90-774e53a187ad` が detached / faulted になった。
worker 1 の当該replicaはスナップショット込みで約19 GiBを使用している。
worker 2には約8.6 GiBの空きがあるが、Prometheus replicaは再構築未完了で
`healthyAt` が空。これを復旧元にはしない。
この時点でPostgreSQLは3/3 Ready、DBの3ボリュームはhealthy。
これは確認時点の記録であり、操作前には必ず再確認する。

容量予約率やPVC容量の変更だけでは、物理ディスクの空きは増えない。
Longhornのsnapshot purgeも一時的な空き領域を必要とするため、満杯のディスクで
実行しない。replicaディレクトリ内のファイルを直接削除してはいけない。

## 移行前の確認

- インフラは `bash scripts/terraform-env.sh prod ...`、クラスタ操作は
  `kubectl --context ictsc-prod ...` を使用する。
- 新ディスク容量と追加費用を決める。東京ゾーンSSDの月額税込は20 GBが770円、
  40 GBが1,540円、100 GBが3,850円（2026-10-01の公式料金）。
  3台の置換完了・旧ディスク撤去後の差額は40 GBで2,310円、100 GBで9,240円。
  旧ディスク保持中は新ディスク分が追加課金される。
- 全volume/replicaの状態・配置・disk UUIDを保存する。DBバックアップと
  CNPGの健全性を確認する。faulted volumeの元replicaを削除しない。
- ディスクの `size` だけを変更してapplyしない。provider 3.12.7のplanで
  `3 to add, 3 to destroy` を確認済み。既存リソースは `prevent_destroy` で保護する。

## データを保持する移行方針（未実施）

1. 元ディスクを保持する別Terraformリソースとして、大きいコピー先を用意する。
   コピーは対象workerの書き込みを停止してから実施する。
2. worker 1を最初の候補とし、実際のDB・replica配置を再確認して1台だけ退避・停止する。
   PDBやLonghornの保護で停止する場合は強制drainせず、配置を解決する。
3. 停止中の専用データディスクをクラウドのディスクコピーで複製する。
   コピー完了・サイズ・元IDを確認後、OSディスクを維持してデータディスクだけ切り替える。
   元ディスクは切り離して保持し、同じUUIDのコピーと同時接続しない。
4. GPT/パーティションとXFSの拡張方法をコピー先で検証する。
   Talosの `grow: true` は既存パーティションの拡張を保証しない。
   さくらのパブリックアーカイブ向け「ディスク修正」をTalosへそのまま適用しない。
   実機コマンドはデバイス・パーティション開始位置・ラベルを確認してから確定する。
5. 再起動後、TalosのマウントとLonghornのdisk UUID・実容量を確認する。
   コピー先のreplicaでPrometheusのsalvage可否を確認し、履歴と読み書きを検証する。
   空き容量が戻っても破損データの回復までは保証されない。
6. 再構築完了を確認してから残りのworkerを1台ずつ移行する。
   元ディスクの削除は全ボリュームhealthy・アプリ正常・バックアップ確認後に別途判断する。
7. 最終構成をTerraformへ反映し、意図しない置換・削除がないplanを確認する。

## 復旧後の再発防止

- Prometheusは既に保持量8 GB・15日、PVCは10 GiB。Longhornのsnapshotはこの制限の外。
- 障害時はrecurring jobがなく、snapshot max countは250。
  system snapshotの毎時整理・filesystem trimの毎日実行をmanifestに準備済み。
  定期処理の登録は別途承認待ち。復旧前のsnapshot削除やtrimによる追加負荷は避ける。
- Longhornの物理空き容量・volume actual size・degraded/faultedを監視し、
  更新前は退避先の空き容量と再構築余力も確認する。
- Prometheus自身が停止すると通知できないため、外部からの死活監視も用意する。

## 参考

- [さくらのディスク料金](https://cloud.sakura.ad.jp/products/disk/)
- [さくらのディスクコピーによる拡張](https://manual.sakura.ad.jp/cloud/design-pattern/tips/disk-expand.html)
- [Longhorn: 容量不足からの復旧](https://longhorn.io/kb/manual-recovery-of-nodes-with-insufficient-space/)
- [Talos 1.13 User Volumes](https://docs.siderolabs.com/talos/v1.13/configure-your-talos-cluster/storage-and-disk-management/disk-management/user)
