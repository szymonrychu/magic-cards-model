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


def test_root_goes_to_the_app_with_nginx_timeouts():
    docs = _docs()
    route = docs[("HTTPRoute", "play-magic")]["spec"]
    assert route["parentRefs"] == [GATEWAY]
    assert route["hostnames"] == ["play-magic.szymonrichert.pl"]
    (rule,) = route["rules"]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/"}}]
    assert rule["backendRefs"] == [{"name": "mtg-stack", "port": 8000}]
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


def test_root_is_behind_spellslinger_realm_oidc_and_group():
    """Task 23: EG OIDC replaces mtg-oauth2-proxy (keycloak-oidc, --api-route=^/api/)."""
    spec = _docs()[("SecurityPolicy", "play-magic")]["spec"]
    assert spec["targetRefs"] == [
        {"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "play-magic"}
    ]
    realm = "https://auth.szymonrichert.pl/realms/spellslinger"
    oidc = spec["oidc"]
    assert oidc["provider"] == {
        "issuer": realm,
        "endSessionEndpoint": f"{realm}/protocol/openid-connect/logout",
    }
    assert oidc["clientID"] == "magic-trainer-webui"
    assert oidc["clientSecret"] == {"name": "magic-trainer-webui-oidc"}
    assert oidc["scopes"] == ["openid", "groups"]
    assert oidc["forwardAccessToken"] is True
    assert oidc["cookieDomain"] == "play-magic.szymonrichert.pl"
    assert oidc["logoutPath"] == "/oauth2/sign_out"
    assert oidc["passThroughAuthHeader"] is True
    assert oidc["denyRedirect"] == {
        "headers": [{"name": ":path", "type": "Prefix", "value": "/api"}]
    }
    (provider,) = spec["jwt"]["providers"]
    assert provider == {
        "name": "keycloak-spellslinger",
        "issuer": realm,
        "remoteJWKS": {"uri": f"{realm}/protocol/openid-connect/certs"},
    }
    authz = spec["authorization"]
    assert authz["defaultAction"] == "Deny"
    (rule,) = authz["rules"]
    assert rule["action"] == "Allow"
    assert rule["principal"] == {
        "jwt": {
            "provider": "keycloak-spellslinger",
            "claims": [
                {"name": "groups", "valueType": "StringArray", "values": ["magic-trainer-webui"]}
            ],
        }
    }


def test_deny_route_carries_no_auth():
    """/metrics and /sim stay a plain 403, no login detour."""
    names = {
        d["spec"]["targetRefs"][0]["name"]
        for (kind, _), d in _docs().items()
        if kind == "SecurityPolicy"
    }
    assert names == {"play-magic"}
