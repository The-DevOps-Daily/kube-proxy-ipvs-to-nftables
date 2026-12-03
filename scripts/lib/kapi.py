"""Small Kubernetes API client over `kubectl proxy` (stdlib only).

Services are created without a selector, each with one hand-written EndpointSlice
that points at real backend pods. kube-proxy programs them exactly like Services
with selectors; we just avoid running one pod per Service.
"""
import json
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor

API = "http://127.0.0.1:8001"
NS = "scale"


def req(method, path, body=None, ctype="application/json"):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(API + path, data=data, method=method)
    if data is not None:
        r.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(r, timeout=60) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def ensure_namespace(ns=NS):
    st, _ = req("POST", "/api/v1/namespaces", {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}})
    if st not in (201, 409):
        raise RuntimeError(f"namespace {ns}: {st}")


def service_ip(i):
    """ClusterIP for scale Service i: 10.96.16.1 .. 10.96.55.250 for i < 10000."""
    return f"10.96.{16 + i // 250}.{1 + i % 250}"


def slice_body(name, addrs, node, ns=NS):
    return {
        "apiVersion": "discovery.k8s.io/v1",
        "kind": "EndpointSlice",
        "metadata": {
            "name": name,
            "namespace": ns,
            "labels": {
                "kubernetes.io/service-name": name,
                "endpointslice.kubernetes.io/managed-by": "kpm-bench",
            },
        },
        "addressType": "IPv4",
        "ports": [{"name": "", "port": 8080, "protocol": "TCP"}],
        "endpoints": [
            {"addresses": [a], "conditions": {"ready": True}, "nodeName": node} for a in addrs
        ],
    }


def service_body(name, ip, ns=NS, extra_spec=None):
    spec = {"clusterIP": ip, "ports": [{"port": 80, "targetPort": 8080, "protocol": "TCP"}]}
    if extra_spec:
        spec.update(extra_spec)
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": ns}, "spec": spec}


def create_service(name, ip, addrs, node, ns=NS, extra_spec=None):
    """EndpointSlice first, then the Service. Raises on anything but 201."""
    st, b = req("POST", f"/apis/discovery.k8s.io/v1/namespaces/{ns}/endpointslices", slice_body(name, addrs, node, ns))
    if st != 201:
        raise RuntimeError(f"slice {name}: {st} {b.get('message')}")
    st, b = req("POST", f"/api/v1/namespaces/{ns}/services", service_body(name, ip, ns, extra_spec))
    if st != 201:
        raise RuntimeError(f"service {name}: {st} {b.get('message')}")


def patch_slice_endpoints(name, addrs, node, ns=NS):
    body = {"endpoints": [{"addresses": [a], "conditions": {"ready": True}, "nodeName": node} for a in addrs]}
    st, b = req("PATCH", f"/apis/discovery.k8s.io/v1/namespaces/{ns}/endpointslices/{name}", body,
                ctype="application/merge-patch+json")
    if st != 200:
        raise RuntimeError(f"patch {name}: {st} {b.get('message')}")


def bulk_create(items, workers=16):
    """items: list of (name, ip, addrs, node). Returns the number created."""
    with ThreadPoolExecutor(workers) as ex:
        for _ in ex.map(lambda it: create_service(*it), items):
            pass
    return len(items)


def count_services(ns=NS):
    st, b = req("GET", f"/api/v1/namespaces/{ns}/services?limit=1")
    if st != 200:
        raise RuntimeError(f"count: {st}")
    rem = b.get("metadata", {}).get("remainingItemCount", 0) or 0
    return len(b.get("items", [])) + rem
