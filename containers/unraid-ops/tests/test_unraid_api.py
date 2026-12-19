import json

import httpx
import respx

import pytest

from app.backends.unraid_api import UnraidApi, UnraidApiTimeout

URL = "http://unraid/graphql"
CONTAINERS = {"data": {"docker": {"containers": [
    {"id": "docker:abc", "names": ["/Deluge"], "image": "i", "state": "RUNNING", "status": "Up",
     "autoStart": True, "webUiUrl": "http://x", "templatePath": "/t.xml", "isOrphaned": False}]}}}


def handler(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content)
    q = body["query"]
    assert request.headers["x-api-key"] in ("read", "op")
    if "containers(skipCache: true)" in q:
        return httpx.Response(200, json=CONTAINERS)
    if "logs(" in q:
        assert body["variables"]["id"] == "docker:abc"
        assert "lines { timestamp message }" in q and "$since: DateTime" in q
        assert body["variables"]["since"] in (None, "2026-12-18T00:00:00Z")
        return httpx.Response(200, json={"data": {"docker": {"logs": {"lines": [
            {"timestamp": "t1", "message": "m1"}, "plain"]}}}})
    if "mutation" in q and "docker { restart(id" in q:
        assert request.headers["x-api-key"] == "op"
        return httpx.Response(200, json={"data": {"docker": {"restart": {"id": "docker:abc", "state": "RUNNING"}}}})
    return httpx.Response(200, json={"errors": [{"message": "unexpected"}]})


@respx.mock
async def test_list_logs_and_mutation():
    respx.post(URL).mock(side_effect=handler)
    api = UnraidApi(URL, "read", "op")
    cs = await api.list_containers()
    assert cs[0]["name"] == "Deluge" and cs[0]["state"] == "running"
    assert await api.logs("deluge", tail=5) == ["t1 m1", "plain"]
    assert await api.logs("deluge", tail=5, since=1797552000) == ["t1 m1", "plain"]
    await api.restart("Deluge")


@respx.mock
async def test_gateway_timeout_is_not_a_plain_failure():
    def h(request):
        if "mutation" in json.loads(request.content)["query"]:
            return httpx.Response(504, text="<html>504 Gateway Time-out</html>")
        return httpx.Response(200, json=CONTAINERS)
    respx.post(URL).mock(side_effect=h)
    with pytest.raises(UnraidApiTimeout, match="may still be running"):
        await UnraidApi(URL, "read", "op").update("deluge")


@respx.mock
async def test_probe_without_introspection():
    from app.probe import probe

    def h(request):
        q = json.loads(request.content)["query"]
        if "__schema" in q:
            return httpx.Response(200, json={"errors": [{"message": "GraphQL introspection is not allowed"}]})
        if "mutation" in q:
            if "updateContainer" in q:
                return httpx.Response(200, json={"errors": [{"message": "Forbidden resource"}]})
            return httpx.Response(200, json={"errors": [{"message": "Container not found"}]})
        return handler(request)
    respx.post(URL).mock(side_effect=h)
    report = await probe(URL, "read", "op")
    by = {c["capability"]: c for c in report["checks"]}
    assert by["schema introspection"]["ok"] is None
    assert by["mutation docker.start"]["ok"] is True
    assert by["mutation docker.updateContainer"]["ok"] is False
