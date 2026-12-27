# 遅いクエリの調べ方

Regalia の PostgreSQL（namespace `scoreserver`）が対象。設定は `manifest/base/apps/regalia/postgres/values.yaml`。

## いつ何が遅かったか（ログ）

500ms 以上かかったクエリと、1 秒以上のロック待ちを記録する。Grafana の Loki で検索する。

```logql
{namespace="scoreserver", pod=~"postgres-.*"} |= "duration:"
{namespace="scoreserver", pod=~"postgres-.*"} |= "still waiting for"
```

クエリの引数は解答本文や個人情報を含むため記録しない。ログの SQL では `$1` のように見える。

## 合計で重いクエリはどれか（pg_stat_statements）

1 回は速くても回数が多いクエリはログに出ない。こちらで見る。

```bash
PRIMARY=$(kubectl -n scoreserver get pod -l cnpg.io/instanceRole=primary -o name)
kubectl -n scoreserver exec -i "$PRIMARY" -c postgres -- psql -X -d ictscore_openapi <<'SQL'
SELECT calls, round(total_exec_time) AS total_ms, round(mean_exec_time::numeric, 1) AS mean_ms,
       round(max_exec_time) AS max_ms, left(query, 100) AS query
FROM pg_stat_statements
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
ORDER BY total_exec_time DESC LIMIT 20;
SQL
```

集計は Pod ごとで、レプリカには引き継がれない。クラスタを消すと失われるので、コンテスト後は片付ける前に控える。
コンテスト直前に `SELECT pg_stat_statements_reset();` を実行すると、当日ぶんだけを見られる。

## 接続数

バックエンドの接続数の上限は `ICTSC_DATABASE_URL` の `pool_max_conns` で決める（Pod あたり 12）。
全 Pod の合計は、ローリング更新で増える 1 Pod を含めて `max_connections`（100）に十分な余裕を残すこと。
不足は Prometheus の `pgxpool_acquired_connections` と `rate(pgxpool_empty_acquire_total[5m])` で分かる。
