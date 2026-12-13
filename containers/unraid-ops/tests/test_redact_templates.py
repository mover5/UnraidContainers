from app.redact import MASK, redact_cmd, redact_env, redact_mapping, redact_value
from app.templates_xml import TemplateIndex, parse_template

TEMPLATE = """<?xml version="1.0"?>
<Container version="2">
  <Name>binhex-delugevpn</Name>
  <Repository>binhex/arch-delugevpn</Repository>
  <Network>lcarsnet</Network>
  <WebUI>http://[IP]:[PORT:8112]/</WebUI>
  <Overview>Deluge   with
     OpenVPN</Overview>
  <Config Name="VPN user" Target="VPN_USER" Type="Variable" Mask="false">purevpn0s123</Config>
  <Config Name="Odd secret" Target="ODD_THING" Type="Variable" Mask="true">hunter2</Config>
  <Config Name="Data" Target="/data" Type="Path" Mode="rw">/mnt/user/downloads</Config>
  <Config Name="Proxy" Target="PROXY_URL" Type="Variable" Mask="false">http://bob:pw@proxy:8080</Config>
</Container>
"""


def test_redact_env_masks_secret_keys_and_template_masked():
    env = ["VPN_PASS=abc", "WEBUI_PORT=8112", "ODD_THING=hunter2", "DB_URL=postgres://u:secret@db/x",
           "API_KEY=zzz", "TZ=America/Chicago", "EMPTY_TOKEN="]
    out = redact_env(env, {"ODD_THING"})
    assert out == ["VPN_PASS=***", "WEBUI_PORT=8112", "ODD_THING=***", "DB_URL=postgres://u:***@db/x",
                   "API_KEY=***", "TZ=America/Chicago", "EMPTY_TOKEN="]


def test_redact_cmd_and_mapping():
    assert redact_cmd(["app", "--password", "x", "--token=y", "--port", "80"]) == \
        ["app", "--password", MASK, f"--token={MASK}", "--port", "80"]
    assert redact_mapping({"traefik.auth": "x", "net.unraid.docker.webui": "http://a"}) == \
        {"traefik.auth": MASK, "net.unraid.docker.webui": "http://a"}
    assert redact_value("see https://a:b@h/ ok") == "see https://a:***@h/ ok"


def test_template_parse_and_public_masks(tmp_path):
    (tmp_path / "my-binhex-delugevpn.xml").write_text(TEMPLATE)
    tpl = parse_template(tmp_path / "my-binhex-delugevpn.xml")
    assert tpl.name == "binhex-delugevpn"
    assert tpl.overview == "Deluge with OpenVPN"
    assert tpl.masked_targets == {"ODD_THING"}
    values = {c["target"]: c["value"] for c in tpl.public()["configs"]}
    assert values == {"VPN_USER": MASK, "ODD_THING": MASK, "/data": "/mnt/user/downloads",
                      "PROXY_URL": "http://bob:***@proxy:8080"}
    idx = TemplateIndex(tmp_path)
    assert idx.get("BINHEX-DELUGEVPN").name == "binhex-delugevpn"
    (tmp_path / "broken.xml").write_text("<nope")
    assert len(idx.all()) == 1
