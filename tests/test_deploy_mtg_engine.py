"""Envoy Gateway manifests for play-magic.szymonrichert.pl (deploy/mtg-engine/).

Plain manifests applied with kubectl (S-201 Task 16); this pins the nginx parity
of the Ingress mtg-stack-sso they replace.
"""

from __future__ import annotations

from pathlib import Path

import yaml

MANIFEST = Path(__file__).resolve().parent.parent / "deploy" / "mtg-engine" / "play-magic.yaml"
GATEWAY = {
    "group": "gateway.networking.k8s.io",
    "kind": "Gateway",
    "name": "public",
    "namespace": "envoy-gateway-system",
    "port": 443,
}


def _docs() -> dict[tuple[str, str], dict]:
    docs = [d for d in yaml.safe_load_all(MANIFEST.read_text()) if d]
    for d in docs:
        assert d["metadata"]["namespace"] == "mtg-engine"
    return {(d["kind"], d["metadata"]["name"]): d for d in docs}


def test_metrics_and_sim_get_a_403_at_the_edge():
    docs = _docs()
    route = docs[("HTTPRoute", "play-magic-deny")]["spec"]
    assert route["parentRefs"] == [GATEWAY]
    assert route["hostnames"] == ["play-magic.szymonrichert.pl"]
    (rule,) = route["rules"]
    assert [m["path"] for m in rule["matches"]] == [
        {"type": "PathPrefix", "value": "/metrics"},
        {"type": "PathPrefix", "value": "/sim"},
    ]
    assert "backendRefs" not in rule
    ref = rule["filters"][0]["extensionRef"]
    assert ref["kind"] == "HTTPRouteFilter"
    assert docs[("HTTPRouteFilter", ref["name"])]["spec"] == {"directResponse": {"statusCode": 403}}


def test_root_goes_to_the_proxy_with_nginx_timeouts():
    docs = _docs()
    route = docs[("HTTPRoute", "play-magic")]["spec"]
    assert route["parentRefs"] == [GATEWAY]
    assert route["hostnames"] == ["play-magic.szymonrichert.pl"]
    (rule,) = route["rules"]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/"}}]
    assert rule["backendRefs"] == [{"name": "mtg-oauth2-proxy", "port": 80}]
    assert rule["timeouts"] == {"request": "3600s"}
    btp = docs[("BackendTrafficPolicy", "play-magic")]["spec"]
    assert btp["targetRefs"][0]["name"] == "play-magic"
    assert btp["timeout"]["tcp"] == {"connectTimeout": "30s"}


def test_every_rule_sets_the_edge_security_headers():
    for name in ("play-magic", "play-magic-deny"):
        for rule in _docs()[("HTTPRoute", name)]["spec"]["rules"]:
            (mod,) = [f for f in rule["filters"] if f["type"] == "ResponseHeaderModifier"]
            headers = {h["name"] for h in mod["responseHeaderModifier"]["set"]}
            assert {"X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"} <= headers
            assert mod["responseHeaderModifier"]["remove"] == ["X-Powered-By", "Server"]
