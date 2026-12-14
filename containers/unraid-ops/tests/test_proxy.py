import httpx
import pytest
import respx

from app.backends import BackendError, NotFound
from app.backends.proxy import DockerProxy, demux_lines, normalize_container, summarize_stats


def frame(stream: int, text: str) -> bytes:
    data = text.encode()
    return bytes([stream, 0, 0, 0]) + len(data).to_bytes(4, "big") + data


def test_demux_multiplexed_and_tty():
    raw = frame(1, "hello\nworld\n") + frame(2, "oops\n")
    assert demux_lines(raw) == ["hello", "world", "[stderr] oops"]
    assert demux_lines(b"plain tty output\nline2") == ["plain tty output", "line2"]


def test_normalize_container():
    c = normalize_container({
        "Id": "abcdef1234567890", "Names": ["/deluge"], "Image": "lscr.io/linuxserver/deluge", "State": "running",
        "Status": "Up 2 hours (unhealthy)", "Ports": [{"PrivatePort": 8112, "PublicPort": 8112, "Type": "tcp"}],
        "Labels": {"net.unraid.docker.webui": "http://[IP]:[PORT:8112]"},
        "NetworkSettings": {"Networks": {"lcarsnet": {}}}, "HostConfig": {"NetworkMode": "lcarsnet"},
    })
    assert c["name"] == "deluge" and c["health"] == "unhealthy" and c["ports"] == ["8112->8112/tcp"]
    assert c["networks"] == ["lcarsnet"]


def test_stats_summary():
    s = summarize_stats("x", {
        "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
        "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
        "memory_stats": {"usage": 1000, "limit": 4000, "stats": {"inactive_file": 200}},
        "networks": {"eth0": {"rx_bytes": 5, "tx_bytes": 7}},
    })
    assert s["cpu_percent"] == 80.0 and s["mem_bytes"] == 800 and s["net_rx_bytes"] == 5


@respx.mock
async def test_proxy_errors_and_logs():
    respx.get("http://proxy/containers/nope/json").mock(return_value=httpx.Response(404))
    respx.post("http://proxy/containers/x/restart").mock(return_value=httpx.Response(403, text="Forbidden"))
    respx.get("http://proxy/containers/x/logs").mock(return_value=httpx.Response(200, content=frame(1, "a\nb\n")))
    p = DockerProxy("http://proxy")
    with pytest.raises(NotFound):
        await p.inspect("nope")
    with pytest.raises(BackendError, match="refused"):
        await p.restart("x")
    assert await p.logs("x", tail=10) == ["a", "b"]
