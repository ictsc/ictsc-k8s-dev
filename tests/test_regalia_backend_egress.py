"""The regalia API may leave the cluster only on 443 to public addresses.

Also checks that every in-cluster destination of the policy really matches the
pods and Services the backend connects to, so a label or namespace edit on
either side is caught before it drops DB, Valkey, DNS or OTel traffic.
"""
import copy
import importlib.util
import ipaddress
from pathlib import Path
import shutil
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
OVERLAYS = ROOT / "manifest/base/apps/regalia/workload/overlays"
NAMESPACE = "scoreserver"
POLICY = "scoreserver-backend-egress"
# overlay -> (environment, sends OTel to the in-cluster collector)
ENVIRONMENTS = {"openapi-dev": ("dev", True)}
MUST_EXCLUDE = [
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # private
    "100.64.0.0/10",  # CGNAT
    "169.254.0.0/16",  # link-local (metadata)
    "127.0.0.0/8", "0.0.0.0/8",
    "27.133.146.96/27", "163.43.86.192/27",  # the dev and prod clusters' public segments
]
# Examples of public addresses that must stay reachable (Discord, GitHub, rstate as resolved on
# 2026-12-04). They only guard the CIDR list; current DNS answers are checked during rollout.
PUBLIC_EXAMPLES = ["162.159.128.233", "20.27.177.116", "59.106.223.204"]
DNS_LABELS = {"k8s:io.kubernetes.pod.namespace": "kube-system", "k8s:k8s-app": "kube-dns"}


def render(overlay):
    out = subprocess.check_output(["kubectl", "kustomize", str(OVERLAYS / overlay)], text=True)
    return [doc for doc in yaml.safe_load_all(out) if doc]


def ports(rule):
    return {(p["port"], p["protocol"]) for to in rule.get("toPorts", []) for p in to["ports"]}


def find(docs, kind, name):
    return next(d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name)


def endpoints_rule(policy, port):
    rules = [r for r in policy["spec"]["egress"] if "toEndpoints" in r and ports(r) == {(port, "TCP")}]
    assert len(rules) == 1, (port, rules)
    return rules[0]["toEndpoints"]


def selects(selector, labels):
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def load_validation():
    spec = importlib.util.spec_from_file_location("validation", ROOT / "scripts/validate-gitops.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_app(application, extra_values=()):
    """Render an Argo CD Helm Application the way validate-gitops does, plus the env values."""
    app = yaml.safe_load((ROOT / application).read_text())
    source = copy.deepcopy(app["spec"]["sources"][0])
    source["helm"]["valueFiles"] = list(source["helm"].get("valueFiles", [])) + [f"$values/{v}" for v in extra_values]
    docs = load_validation().source_render((app, source))
    for doc in docs:
        doc.setdefault("metadata", {}).setdefault("namespace", app["spec"]["destination"]["namespace"])
    return docs


def pod_template(docs, kinds=("Deployment", "StatefulSet")):
    return [d for d in docs if d["kind"] in kinds]


@unittest.skipUnless(shutil.which("kubectl"), "kubectl is required to render the overlays")
class BackendEgressTests(unittest.TestCase):
    def check(self, overlay, otel):
        docs = render(overlay)
        backend = find(docs, "Deployment", "scoreserver-backend")
        policy = find(docs, "CiliumNetworkPolicy", POLICY)
        spec = policy["spec"]

        # Same namespace as the backend, selects its pods (and a non-empty selector), egress only.
        self.assertEqual(policy["metadata"]["namespace"], NAMESPACE)
        self.assertEqual(backend["metadata"]["namespace"], NAMESPACE)
        labels = backend["spec"]["template"]["metadata"]["labels"]
        self.assertTrue(selects(spec["endpointSelector"]["matchLabels"], labels))
        self.assertEqual(set(spec), {"endpointSelector", "egress"})

        env = {e["name"]: e.get("value") for e in backend["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertTrue(env["ICTSC_DATABASE_URL"].startswith("postgresql://postgres-rw:5432/"))
        self.assertTrue(env["ICTSC_REDIS_URL"].startswith("redis://valkey-proxy:6379/"))
        self.assertEqual("OTEL_EXPORTER_OTLP_ENDPOINT" in env, otel)
        if otel:
            self.assertEqual(env["OTEL_EXPORTER_OTLP_ENDPOINT"],
                             "http://opentelemetry-collector.monitoring.svc.cluster.local:4317")

        cluster = [r for r in spec["egress"] if "toEndpoints" in r]
        world = [r for r in spec["egress"] if "toEndpoints" not in r]
        self.assertTrue(all(set(r) == {"toEndpoints", "toPorts"} for r in cluster))
        self.assertTrue(all(sel.get("matchLabels") for r in cluster for sel in r["toEndpoints"]))

        # Same-namespace destinations carry no namespace label (Cilium then limits them to scoreserver).
        self.assertEqual(endpoints_rule(policy, "5432"), [{"matchLabels": {"cnpg.io/cluster": "postgres"}}])
        self.assertEqual(endpoints_rule(policy, "6379"), [{"matchLabels": {
            "app.kubernetes.io/name": "valkey", "app.kubernetes.io/instance": "valkey"}}])
        dns = [r for r in cluster if ports(r) == {("53", "UDP"), ("53", "TCP")}]
        self.assertEqual(len(dns), 1)
        self.assertEqual(dns[0]["toEndpoints"], [{"matchLabels": DNS_LABELS}])
        if otel:
            self.assertEqual(endpoints_rule(policy, "4317"), [{"matchLabels": {
                "k8s:io.kubernetes.pod.namespace": "monitoring",
                "app.kubernetes.io/name": "opentelemetry-collector",
                "app.kubernetes.io/instance": "opentelemetry-collector"}}])
        else:
            self.assertFalse(any(ports(r) == {("4317", "TCP")} for r in cluster))
        self.assertEqual(len(cluster), 4 if otel else 3)

        # Outside the cluster: one rule, 443 only, internal ranges excluded.
        self.assertEqual(len(world), 1)
        self.assertEqual(set(world[0]), {"toCIDRSet", "toPorts"})
        self.assertEqual(ports(world[0]), {("443", "TCP")})
        self.assertEqual(len(world[0]["toCIDRSet"]), 1)
        cidr = world[0]["toCIDRSet"][0]
        self.assertEqual(cidr["cidr"], "0.0.0.0/0")
        excluded = [ipaddress.ip_network(e) for e in cidr["except"]]
        for must in map(ipaddress.ip_network, MUST_EXCLUDE):
            self.assertTrue(any(must.subnet_of(e) for e in excluded), must)
        for host in PUBLIC_EXAMPLES:
            self.assertFalse(any(ipaddress.ip_address(host) in e for e in excluded), host)

    def test_overlays(self):
        for overlay, (_, otel) in ENVIRONMENTS.items():
            with self.subTest(overlay=overlay):
                self.check(overlay, otel)


@unittest.skipUnless(shutil.which("kubectl") and shutil.which("helm"), "kubectl and helm render the charts")
class DestinationWiringTests(unittest.TestCase):
    """The policy's in-cluster selectors match the Services the backend actually dials."""

    def service_and_pods(self, docs, service, port):
        svc = find(docs, "Service", service)
        selector = svc["spec"]["selector"]
        self.assertIn(port, [p["port"] for p in svc["spec"]["ports"]])
        pods = [w for w in pod_template(docs) if selects(selector, w["spec"]["template"]["metadata"]["labels"])]
        self.assertTrue(pods, f"no pods behind Service {service}")
        return svc, pods

    def test_valkey(self):
        for overlay, (env, _) in ENVIRONMENTS.items():
            with self.subTest(overlay=overlay):
                docs = render_app("manifest/base/apps/regalia/valkey/application.yaml",
                                  [f"manifest/envs/{env}/values/regalia-valkey.yaml"])
                svc, pods = self.service_and_pods(docs, "valkey-proxy", 6379)
                self.assertEqual(svc["metadata"]["namespace"], NAMESPACE)
                rule = endpoints_rule(find(render(overlay), "CiliumNetworkPolicy", POLICY), "6379")
                for pod in pods:
                    self.assertTrue(selects(rule[0]["matchLabels"], pod["spec"]["template"]["metadata"]["labels"]))
                    container_ports = [p["containerPort"] for c in pod["spec"]["template"]["spec"]["containers"]
                                       for p in c.get("ports", [])]
                    self.assertIn(6379, container_ports)

    def test_postgres_cluster_name(self):
        # CNPG labels its instance pods cnpg.io/cluster=<Cluster name> and serves <name>-rw.
        for overlay, (env, _) in ENVIRONMENTS.items():
            with self.subTest(overlay=overlay):
                docs = render_app("manifest/base/apps/regalia/postgres/application.yaml",
                                  ["manifest/base/apps/regalia/postgres/backup-values.yaml",
                                   f"manifest/envs/{env}/values/regalia-postgres.yaml"])
                clusters = [d for d in docs if d["kind"] == "Cluster"]
                self.assertEqual([(c["metadata"]["name"], c["metadata"]["namespace"]) for c in clusters],
                                 [("postgres", NAMESPACE)])

    def test_otel_collector(self):
        for overlay, (env, otel) in ENVIRONMENTS.items():
            if not otel:
                continue
            with self.subTest(overlay=overlay):
                docs = render_app(f"manifest/envs/{env}/resources/opentelemetry-collector.yaml")
                svc, pods = self.service_and_pods(docs, "opentelemetry-collector", 4317)
                self.assertEqual(svc["metadata"]["namespace"], "monitoring")
                rule = endpoints_rule(find(render(overlay), "CiliumNetworkPolicy", POLICY), "4317")
                self.assertEqual(rule[0]["matchLabels"]["k8s:io.kubernetes.pod.namespace"], svc["metadata"]["namespace"])
                selector = {k: v for k, v in rule[0]["matchLabels"].items() if not k.startswith("k8s:")}
                for pod in pods:
                    self.assertEqual(pod["metadata"]["namespace"], "monitoring")
                    self.assertTrue(selects(selector, pod["spec"]["template"]["metadata"]["labels"]))


if __name__ == "__main__":
    unittest.main()
