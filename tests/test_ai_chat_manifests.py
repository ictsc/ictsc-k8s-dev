"""ai-chat declarations: no application code in this public repository, and no automatic or destructive sync."""
from pathlib import Path
import re
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / 'manifest/base/apps/ai-chat'

# Kubernetes YAML treats the Alertmanager match operator '=' as a string.
yaml.SafeLoader.add_constructor('tag:yaml.org,2002:value', lambda loader, node: loader.construct_scalar(node))

# ConfigMaps holding application code. They are pushed from the private repository; declaring one here
# would make Argo CD overwrite or prune the code.
CODE_CONFIGMAPS = {
    'audit-viewer-app', 'audit-schema', 'discord-oidc-app', 'librechat-branding', 'librechat-pdf-guard', 'litellm-bootstrap',
    'litellm-hooks', 'mcp-fetch-app', 'mongodb-init', 'mongodb-users', 'retention-app', 'upload-archiver-app',
}
CODE_SUFFIXES = ('.cjs', '.py', '.mjs', '.js', '.sql', '.zip', '.sh')
# Inline interpreters that only assemble arguments or start the mounted code, as (workload, container).
ALLOWED_INLINE = {
    ('valkey', 'valkey'),                 # builds valkey-server arguments and the ping probe
    ('mongodb-users', 'mongosh'),         # builds the connection URI for the mounted script
    ('mcp-fetch', 'mcp-fetch'),           # imports the mounted server module
    ('discord-oidc', 'discord-oidc'),     # imports the mounted server module
    ('librechat', 'upload-archiver'),     # imports the mounted server module
    ('ai-chat-retention', 'retention'),   # imports the mounted retention module
}
INTERPRETER_FLAGS = {'sh': '-c', 'bash': '-c', 'python': '-c', 'python3': '-c', 'node': '-e', 'mongosh': '--eval'}
HARMLESS_EVAL = ["mongosh", "--quiet", "--eval", "db.adminCommand('ping').ok"]


def documents(text):
    return [doc for doc in yaml.safe_load_all(text) if doc]


def render(path):
    return documents(subprocess.check_output(['kubectl', 'kustomize', str(ROOT / path)], text=True))


def containers(value):
    """Every container (including init containers) found anywhere inside a manifest."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ('containers', 'initContainers') and isinstance(child, list):
                yield from child
            else:
                yield from containers(child)
    elif isinstance(value, list):
        for child in value:
            yield from containers(child)


def command_lines(container):
    yield container.get('command', []) + container.get('args', [])
    for key, value in container.items():
        if key.endswith('Probe') and 'exec' in value:
            yield value['exec']['command']


def is_inline_code(command):
    if command == HARMLESS_EVAL:
        return False
    if any('\n' in str(part).strip() for part in command):
        return True
    for index, part in enumerate(command):
        flag = INTERPRETER_FLAGS.get(str(part).rsplit('/', 1)[-1])
        if flag and flag in command[index + 1:]:
            return True
    return False


class AiChatManifests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dev = render('manifest/base/apps/ai-chat/workload/overlays/dev')
        cls.prod = render('manifest/base/apps/ai-chat/workload/overlays/prod')
        cls.workload = cls.dev + cls.prod
        # The rendered tree misses components that are not enabled yet and manual manifests.
        files = [*APP.rglob('*.yaml'), *(ROOT / 'manifest/envs/dev/manual/ai-chat').glob('*.yaml')]
        cls.every_document = cls.workload + [
            doc for path in files if path.name != 'kustomization.yaml' and 'litellm' not in path.parts
            and 'librechat' not in path.parts for doc in documents(path.read_text())]

    def test_code_configmaps_are_not_declared(self):
        for doc in self.every_document:
            if doc['kind'] == 'ConfigMap':
                name = re.sub(r'-[a-z0-9]{10}$', '', doc['metadata']['name'])
                self.assertNotIn(name, CODE_CONFIGMAPS)
                keys = [*doc.get('data', {}), *doc.get('binaryData', {})]
                self.assertEqual([k for k in keys if k.endswith(CODE_SUFFIXES)], [], name)

    def test_no_embedded_code(self):
        for doc in self.every_document:
            name = doc['metadata']['name']
            for container in containers(doc):
                if (name, container['name']) not in ALLOWED_INLINE:
                    for command in command_lines(container):
                        self.assertFalse(is_inline_code(command), f"{doc['kind']}/{name} {container['name']}")
            if doc['kind'] in ('Secret', 'ExternalSecret'):
                data = {**doc.get('stringData', {}), **doc.get('data', {})} if doc['kind'] == 'Secret' else \
                    doc['spec'].get('target', {}).get('template', {}).get('data', {})
                for key, value in data.items():
                    self.assertNotIn('\n', str(value).strip(), f'{name} {key}')

    def test_data_and_generated_secrets_survive_sync(self):
        protected = ('Namespace', 'PersistentVolumeClaim', 'Cluster', 'Database', 'StatefulSet', 'ExternalSecret',
                     'Password', 'Issuer')
        for doc in self.workload:
            if doc['kind'] in protected or doc['metadata']['name'] == 'discord-oidc-signing':
                options = doc['metadata'].get('annotations', {}).get('argocd.argoproj.io/sync-options', '')
                self.assertIn('Prune=false', options, f"{doc['kind']}/{doc['metadata']['name']}")

    def test_jobs_only_run_when_requested(self):
        for workload in (self.dev, self.prod):
            self.assertEqual([d['metadata']['name'] for d in workload if d['kind'] == 'Job'], [])
            suspended = {d['metadata']['name'] for d in workload if d['kind'] == 'CronJob' and d['spec']['suspend']}
            self.assertEqual(suspended, {'audit-schema', 'mongodb-users', 'litellm-bootstrap'})

    def test_applications_are_manual(self):
        for env in ('dev', 'prod'):
            rendered = {(d['kind'], d['metadata']['name']): d for d in render(f'manifest/envs/{env}')}
            app = rendered[('Application', 'ai-chat')]
            self.assertNotIn('automated', app['spec']['syncPolicy'])
            self.assertNotIn('finalizers', app['metadata'])
            self.assertEqual(app['spec']['syncPolicy']['syncOptions'], ['ServerSideApply=true', 'FailOnSharedResource=true'])
            self.assertIn('Sync', [item['name'] for item in app['spec']['info']])
            self.assertIn({'name': 'Environment', 'value': env}, app['spec']['info'])
            self.assertEqual(app['spec']['source']['path'], f'manifest/base/apps/ai-chat/workload/overlays/{env}')
            self.assertIn(('AppProject', 'ai-chat'), rendered)

    def test_prod_uses_prod_hosts_and_no_secret_manager(self):
        # mcp-fetch blocks both clusters' public ranges on purpose, so only the dev host names are searched for.
        self.assertNotIn('k8s-dev.ictsc.net', yaml.safe_dump_all(self.prod))
        self.assertNotIn('k8s.ictsc.net', yaml.safe_dump_all(self.dev))
        policy = next(d for d in self.prod if d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == 'librechat')
        self.assertIn(['163.43.86.192/27'], [rule.get('toCIDR') for rule in policy['spec']['egress']])
        self.assertEqual([d['metadata']['name'] for d in self.prod
                          if d['kind'] == 'ExternalSecret' and 'secretStoreRef' in d['spec']], [])
        namespace = next(d for d in self.prod if d['kind'] == 'Namespace')
        self.assertFalse({'app.kubernetes.io/part-of', 'gateway-access'} & set(namespace['metadata']['labels']))

    def test_librechat_and_discord_oidc_agree_on_hosts(self):
        for docs, client, issuer in ((self.dev, 'https://ai-chat.k8s-dev.ictsc.net', 'https://ai-chat-auth.k8s-dev.ictsc.net'),
                                     (self.prod, 'https://libera.k8s.ictsc.net', 'https://ai-chat-auth.k8s.ictsc.net')):
            env = next(d for d in docs if d['kind'] == 'ConfigMap' and d['metadata']['name'].startswith('librechat-env'))['data']
            oidc = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'discord-oidc')
            oidc_env = {e['name']: e.get('value') for c in oidc['spec']['template']['spec']['containers'] for e in c.get('env', [])}
            self.assertEqual((env['DOMAIN_CLIENT'], env['DOMAIN_SERVER'], env['OPENID_ISSUER']), (client, client, issuer))
            self.assertEqual(oidc_env['OIDC_ISSUER'], issuer)
            callbacks = [f'{client}/oauth/openid/callback']
            if docs is self.dev:
                callbacks.append(f'{client}/api/admin/oauth/openid/callback')
                callbacks.append("https://ai-chat-admin.k8s-dev.ictsc.net/review/callback")
            else:
                callbacks.append("https://libera-admin.k8s.ictsc.net/review/callback")
            self.assertEqual(oidc_env['OIDC_REDIRECT_URIS'].split(','), callbacks)

    def test_prod_librechat_files_on_nfs(self):
        claims = {d['metadata']['name']: d['spec'] for d in self.prod if d['kind'] == 'PersistentVolumeClaim'}
        self.assertEqual(claims['librechat-files-nfs']['storageClassName'], 'nfs')
        self.assertEqual(claims['librechat-files-nfs']['accessModes'], ['ReadWriteMany'])
        for name in ('librechat-files', 'librechat-upload-archive'):
            self.assertEqual(claims[name]['storageClassName'], 'longhorn-single-replica-retain')
        app = next(d for d in self.prod if d['kind'] == 'Deployment' and d['metadata']['name'] == 'librechat')
        volumes = {v['name']: v['persistentVolumeClaim']['claimName']
                   for v in app['spec']['template']['spec']['volumes'] if 'persistentVolumeClaim' in v}
        self.assertEqual(volumes, {'files': 'librechat-files-nfs', 'upload-archive': 'librechat-upload-archive'})

    def test_review_hosts_and_isolation(self):
        for docs, host, path in ((self.dev, 'ai-chat-admin.k8s-dev.ictsc.net', '/review'),
                                 (self.prod, 'libera-admin.k8s.ictsc.net', '/')):
            resources = {d['kind']: d.get('spec') for d in docs if d['metadata']['name'] == 'audit-viewer'}
            route = resources['HTTPRoute']
            self.assertEqual(route['hostnames'], [host])
            self.assertEqual(route['rules'][0]['matches'][0]['path']['value'], path)
            pod = resources['Deployment']['template']['spec']
            env = {e['name']: e.get('value') for e in pod['containers'][0]['env']}
            self.assertEqual(env['ORIGIN'], 'https://' + host)
            self.assertFalse(pod['automountServiceAccountToken'])
            self.assertTrue(pod['securityContext']['runAsNonRoot'])

    def test_admin_panel_only_in_dev(self):
        self.assertNotIn('librechat-admin', yaml.safe_dump_all(self.prod))
        self.assertNotIn('ADMIN_PANEL_URL', yaml.safe_dump_all(self.prod))
        self.assertNotIn('OPENID_ADMIN_ROLE', yaml.safe_dump_all(self.prod))
        self.assertNotIn('ENABLE_INSIGHTS', yaml.safe_dump_all(self.prod))
        deployments = {d['metadata']['name']: d['spec']['template']['spec']['containers'][0]
                       for d in self.dev if d['kind'] == 'Deployment'}
        panel = deployments['librechat-admin']
        env = {e['name']: e.get('value') for e in panel['env']}
        self.assertEqual(env['ADMIN_SSO_ONLY'], 'true')
        self.assertEqual(env['SESSION_COOKIE_SECURE'], 'true')
        self.assertEqual(env['API_SERVER_URL'], 'http://librechat:3080')
        self.assertIn('@sha256:', panel['image'])
        host = 'ai-chat-admin.k8s-dev.ictsc.net'
        chat = {e['name']: e.get('value') for e in deployments['librechat']['env']}
        self.assertEqual(chat['ADMIN_PANEL_URL'], f'https://{host}')
        self.assertEqual(chat['ENABLE_INSIGHTS'], 'true')
        self.assertEqual(chat['OPENID_ADMIN_ROLE'], 'staff')
        self.assertEqual(chat['OPENID_ADMIN_ROLE_PARAMETER_PATH'], 'roles')
        self.assertEqual(chat['OPENID_ADMIN_ROLE_TOKEN_KIND'], 'id')
        resources = {d['kind']: d['spec'] for d in self.dev if d['metadata']['name'] == 'librechat-admin'}
        self.assertEqual(resources['Certificate']['dnsNames'], [host])
        self.assertEqual(resources['ListenerSet']['listeners'][0]['hostname'], host)
        self.assertEqual(resources['HTTPRoute']['hostnames'], [host])
        self.assertEqual(resources['HTTPRoute']['rules'][0]['backendRefs'], [{'name': 'librechat-admin', 'port': 3000}])
        self.assertEqual(resources['CiliumNetworkPolicy']['ingress'][0]['fromEntities'], ['ingress'])

if __name__ == '__main__':
    unittest.main()
