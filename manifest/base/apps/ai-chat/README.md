# ai-chat（Libera、dev）

ここには ai-chat の宣言だけを置く。アプリのコード（Python・JavaScript・SQL など）は Private の `ictsc/libera` にあり、
このリポジトリには入れない。prod は未対応。

## 構成

| パス | 内容 |
| --- | --- |
| `workload/base/` | 資源の宣言と、設定の ConfigMap（`configMapGenerator`） |
| `workload/overlays/dev/` | 公開ルート、検証用 Pod からの接続許可、dev の Discord ロール ID |
| `workload/components/retention/` | 保持期間による削除の CronJob（まだ有効にしていない） |
| `../../../envs/dev/resources/ai-chat.yaml` | AppProject と Application |
| `../../../envs/dev/manual/ai-chat/` | 検証用 Pod（Argo CD の対象外） |

## コードの ConfigMap

workload は次の ConfigMap を名前で参照する。libera の `ops/code-configmaps.sh` で投入し、Git には置かない。
Argo CD は追跡注釈の無いこれらを管理せず、prune もしない。同じ名前の ConfigMap をここに書くとコードを上書きするので、
`tests/test_ai_chat_manifests.py` で禁止している。

`mcp-fetch-app`、`discord-oidc-app`、`upload-archiver-app`、`litellm-hooks`、`librechat-pdf-guard`、`librechat-branding`、
`audit-schema`、`mongodb-init`、`mongodb-users`、`litellm-bootstrap`

- コードを入れ替えると、同じスクリプトが Deployment の注釈 `libera.ictsc.net/code-hash` を書き換えて Pod を入れ替える。
- スキーマ・MongoDB のユーザー・仮想キーの登録は、`suspend: true` の CronJob をひな形にしてスクリプトが Job を起動する。
  Job の成否は Argo CD の health には出ない。
- ほかに Secret `sakura-secret-manager-credentials` を使う ClusterSecretStore `sakura-secret-manager-ai-chat` を手で管理している。

## 同期

Application `ai-chat` は自動同期しない。**画面の Sync ボタンは使わない**（`main` の最終形が当たる）。
担当者がコミットを指定して、Application の `operation` を書いて同期する。手順、順序、切り戻しは libera の
`docs/ai-chat-argocd-rollout.md` にある。

- 初回の引き継ぎから 3 段階の展開が終わるまでは、PR の本文にある段階のコミットを指定する。
- 段階の同期では prune しない。
- データと生成した Secret を持つ資源には `Prune=false` を付けている。Application には finalizer が無く、消しても資源は残る。

## 作り直し（空のデータから）

1. 基盤と StorageClass を root が作る。専用の ClusterSecretStore と認証情報は手で作る。
2. Namespace だけを同期し、libera の `ops/code-configmaps.sh push` でコードを入れる。
   コードより先に残りを同期すると、MongoDB がマウント待ちで止まる。
3. 残りを同期する。
4. `run-job` で `audit-schema`、`mongodb-users`、LiteLLM が Ready になってから `litellm-bootstrap` を実行し、`rollout` する。
