import json

import httpx
import respx

from app.backends.unraid_api import UnraidApi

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
        return httpx.Response(200, json={"data": {"docker": {"logs": {"lines": [
            {"timestamp": "t1", "message": "m1"}, "plain"]}}}})
    if "docker { stop" in q:  # namespaced form unsupported on this fake server
        return httpx.Response(200, json={"errors": [{"message": 'Cannot query field "stop" on type "DockerMutations"'}]})
    if "mutation" in q and "stop(id" in q:
        assert request.headers["x-api-key"] == "op"
        return httpx.Response(200, json={"data": {"stop": {"id": "docker:abc", "state": "EXITED"}}})
    return httpx.Response(200, json={"errors": [{"message": "unexpected"}]})


@respx.mock
async def test_list_logs_and_mutation_fallback():
    respx.post(URL).mock(side_effect=handler)
    api = UnraidApi(URL, "read", "op")
    cs = await api.list_containers()
    assert cs[0]["name"] == "Deluge" and cs[0]["state"] == "running"
    assert await api.logs("deluge", tail=5) == ["t1 m1", "plain"]
    await api.stop("Deluge")
