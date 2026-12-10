# ai-chat（Libera）

ここには ai-chat の宣言だけを置く。アプリのコード（Python・JavaScript・SQL など）は Private の `ictsc/libera` にあり、
このリポジトリには入れない。

| 環境 | チャット | ログイン（OIDC の発行元） |
| --- | --- | --- |
| dev | https://ai-chat.k8s-dev.ictsc.net | https://ai-chat-auth.k8s-dev.ictsc.net |
| prod | https://libera.k8s.ictsc.net | https://ai-chat-auth.k8s.ictsc.net |

Namespace と Application の名前は、どちらの環境も `ai-chat`。

## 構成

| パス | 内容 |
| --- | --- |
| `workload/base/` | 資源の宣言と、設定の ConfigMap（`configMapGenerator`）。ホスト名は dev の値を持つ |
| `workload/overlays/dev/` | 公開ルート、検証用 Pod からの接続許可 |
| `workload/overlays/prod/` | 公開ルートと、ホスト名・公開アドレスの範囲を prod の値に変える patch。Secret Manager を使う ExternalSecret 2 つを外す |
| `workload/components/retention/` | 保持期間による削除の CronJob（まだ有効にしていない） |
| `application.yaml` | AppProject と Application。prod は `envs/prod` で `path` を変える |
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
- dev は、Secret `sakura-secret-manager-credentials` を使う ClusterSecretStore `sakura-secret-manager-ai-chat` を手で管理している。
- prod は Secret Manager を使わない。Secret `discord-app` と `sakura-ai-engine` は、展開の手順（libera の `docs/ai-chat-prod.md`）で既存の Secret から写す。
  そのほかの Secret は、dev と同じく ESO の Password generator が作る。
- prod の ESO（`envs/prod` の `external-secrets`）は、ai-chat を入れた後は外さない。外すと Argo CD が ESO の CRD を消し、
  ExternalSecret と、それが持ち主の生成した Secret（DB や MongoDB のパスワードなど）も消える。

## 同期

Application `ai-chat` は自動同期しない。**画面の Sync ボタンは使わない**（`main` の最終形が当たる）。
担当者がコミットを指定して、Application の `operation` を書いて同期する。手順、順序、切り戻しは libera の
`docs/ai-chat-argocd-rollout.md` にある。

- dev は、初回の引き継ぎから 3 段階の展開が終わるまで、PR の本文にある段階のコミットを指定する。
- 段階の同期では prune しない。
- データと生成した Secret を持つ資源には `Prune=false` を付けている。Application には finalizer が無く、消しても資源は残る。

## 作り直し（空のデータから）

1. 基盤と StorageClass を root が作る。dev は専用の ClusterSecretStore と認証情報を手で作る。prod は `discord-app` と `sakura-ai-engine` を手で作る（Namespace の同期の後）。
2. Namespace だけを同期し、libera の `ops/code-configmaps.sh push` でコードを入れる。
   コードより先に残りを同期すると、MongoDB がマウント待ちで止まる。
3. 残りを同期する。
4. `run-job` で `audit-schema`、`mongodb-users`、LiteLLM が Ready になってから `litellm-bootstrap` を実行し、`rollout` する。
