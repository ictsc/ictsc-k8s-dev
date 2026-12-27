# Longhorn の定期バックアップ（dev）

毎日 03:30 JST に `s3://ictsc-void-k8s-dev-longhorn-backups` へ取り、14世代残す。
定義は `manifest/envs/dev/resources/longhorn-recurring-backup.yaml`。

| 対象 | 方法 |
| --- | --- |
| Grafana（`monitoring/kube-prometheus-stack-grafana`） | Longhorn、日次 |
| Valkey（`scoreserver/valkey-proxy`） | Longhorn、日次 |
| PostgreSQL（`scoreserver/postgres`） | Barman、日次 + WAL（[postgres-backups.md](postgres-backups.md)） |
| Prometheus / Tempo / Alertmanager | 取らない |

NFS のボリューム（ai-chat、ictsc-audience、Loki）は Longhorn の対象外で、定期バックアップはまだない。
Omni 経由の etcd バックアップも、保存先が未設定のため動いていない（#14）。

## 対象を足す

PVC に次のラベルを付け、`longhorn-backup-alerts.yaml` の `LonghornBackupMetricsMissing` にも名前を足す。

```yaml
recurring-job.longhorn.io/source: enabled
recurring-job-group.longhorn.io/daily-backup: enabled
recurring-job-group.longhorn.io/default: enabled # 全ボリューム共通のジョブからも外れないようにする
```

## 確認

```bash
kubectl -n longhorn-system get recurringjobs.longhorn.io,cronjobs
kubectl -n longhorn-system get backups.longhorn.io --sort-by=.metadata.creationTimestamp
```

バックアップはスナップショットを作るので、replica のあるディスクに空きが要る。
Grafana のバックアップが26時間以上更新されないと `LonghornBackupStale` が通知される。
変更のないボリュームは Longhorn がバックアップを飛ばすため、Valkey は古さでは監視していない。
戻すときは既存の PVC を消さず、Longhorn UI の Backup から新しいボリュームへ復元して中身を確認する。
