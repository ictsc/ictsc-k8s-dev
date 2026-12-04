"""The regalia API may leave the cluster only on 443 to public addresses."""
import ipaddress
from pathlib import Path
import shutil
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
OVERLAYS = ROOT / "manifest/base/apps/regalia/workload/overlays"
ENVIRONMENTS = {"openapi-dev": True}  # overlay -> sends OTel to the in-cluster collector
MUST_EXCLUDE = [
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",  # private
    "100.64.0.0/10",  # CGNAT
    "169.254.0.0/16",  # link-local (metadata)
    "127.0.0.0/8", "0.0.0.0/8",
    "27.133.146.96/27", "163.43.86.192/27",  # the dev and prod clusters' public segments
]


def render(overlay):
    out = subprocess.check_output(["kubectl", "kustomize", str(OVERLAYS / overlay)], text=True)
    return [doc for doc in yaml.safe_load_all(out) if doc]


def ports(rule):
    return {(p["port"], p["protocol"]) for to in rule.get("toPorts", []) for p in to["ports"]}


@unittest.skipUnless(shutil.which("kubectl"), "kubectl is required to render the overlays")
class BackendEgressTests(unittest.TestCase):
    def check(self, overlay, otel):
        docs = render(overlay)
        backend = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "scoreserver-backend")
        policy = next(d for d in docs if d["kind"] == "CiliumNetworkPolicy"
                      and d["metadata"]["name"] == "scoreserver-backend-egress")
        spec = policy["spec"]

        # Selects the API pods, and only restricts egress.
        labels = backend["spec"]["template"]["metadata"]["labels"]
        for key, value in spec["endpointSelector"]["matchLabels"].items():
            self.assertEqual(labels.get(key), value)
        self.assertNotIn("ingress", spec)
        self.assertNotIn("ingressDeny", spec)

        env = {e["name"]: e.get("value") for e in backend["spec"]["template"]["spec"]["containers"][0]["env"]}
        self.assertTrue(env["ICTSC_DATABASE_URL"].startswith("postgresql://postgres-rw:5432/"))
        self.assertTrue(env["ICTSC_REDIS_URL"].startswith("redis://valkey-proxy:6379/"))
        self.assertEqual("OTEL_EXPORTER_OTLP_ENDPOINT" in env, otel)

        cluster = [r for r in spec["egress"] if "toEndpoints" in r]
        world = [r for r in spec["egress"] if "toEndpoints" not in r]
        self.assertTrue(all(set(r) == {"toEndpoints", "toPorts"} for r in cluster))
        by_port = {next(iter(ports(r))): r["toEndpoints"] for r in cluster if len(ports(r)) == 1}
        self.assertEqual(by_port[("5432", "TCP")], [{"matchLabels": {"cnpg.io/cluster": "postgres"}}])
        self.assertIn({"matchLabels": {"app.kubernetes.io/name": "valkey", "app.kubernetes.io/instance": "valkey"}},
                      by_port[("6379", "TCP")])
        self.assertEqual(("4317", "TCP") in by_port, otel)
        dns = [r for r in cluster if ports(r) == {("53", "UDP"), ("53", "TCP")}]
        self.assertEqual(dns[0]["toEndpoints"][0]["matchLabels"]["k8s:k8s-app"], "kube-dns")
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
        for host in ("162.159.128.233", "20.27.177.116", "59.106.223.204"):  # Discord, GitHub, rstate today
            self.assertFalse(any(ipaddress.ip_address(host) in e for e in excluded), host)

    def test_overlays(self):
        for overlay, otel in ENVIRONMENTS.items():
            with self.subTest(overlay=overlay):
                self.check(overlay, otel)


if __name__ == "__main__":
    unittest.main()
