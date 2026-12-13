"""Read Unraid's dockerMan user templates (my-<name>.xml) for metadata and masked fields."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .redact import MASK, is_secret_key, redact_value


@dataclass
class TemplateConfig:
    name: str
    target: str
    type: str
    mode: str
    mask: bool
    value: str


@dataclass
class Template:
    name: str
    path: str
    repository: str = ""
    network: str = ""
    webui: str = ""
    overview: str = ""
    category: str = ""
    extra_params: str = ""
    configs: list[TemplateConfig] = field(default_factory=list)

    @property
    def masked_targets(self) -> set[str]:
        return {c.target for c in self.configs if c.mask}

    def public(self) -> dict:
        """Template contents with secret values masked."""
        configs = []
        for c in self.configs:
            secret = c.mask or (c.type == "Variable" and is_secret_key(c.target))
            value = (MASK if c.value else "") if secret else redact_value(c.value)
            configs.append({"name": c.name, "target": c.target, "type": c.type, "mode": c.mode, "value": value})
        return {
            "name": self.name, "path": self.path, "repository": self.repository, "network": self.network,
            "webui": self.webui, "overview": self.overview, "category": self.category,
            "extra_params": redact_value(self.extra_params), "configs": configs,
        }


def _text(root: ET.Element, tag: str) -> str:
    el = root.find(tag)
    return " ".join((el.text or "").split()) if el is not None else ""


def parse_template(path: Path) -> Template | None:
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError):
        return None
    name = _text(root, "Name")
    if not name:
        return None
    tpl = Template(
        name=name, path=str(path), repository=_text(root, "Repository"), network=_text(root, "Network"),
        webui=_text(root, "WebUI"), overview=_text(root, "Overview"), category=_text(root, "Category"),
        extra_params=_text(root, "ExtraParams"),
    )
    for el in root.findall("Config"):
        tpl.configs.append(TemplateConfig(
            name=el.get("Name", ""), target=el.get("Target", ""), type=el.get("Type", ""),
            mode=el.get("Mode", ""), mask=el.get("Mask", "false").lower() == "true",
            value=(el.text or el.get("Default", "") or "").strip(),
        ))
    return tpl


class TemplateIndex:
    """Templates keyed by lower-cased container name; rescanned when the directory changes."""

    def __init__(self, directory: Path):
        self.directory = directory
        self._sig: tuple | None = None
        self._by_name: dict[str, Template] = {}

    def _signature(self) -> tuple:
        try:
            return tuple(sorted((p.name, p.stat().st_mtime) for p in self.directory.glob("*.xml")))
        except OSError:
            return ()

    def _refresh(self) -> None:
        sig = self._signature()
        if sig == self._sig:
            return
        by_name = {}
        for path in sorted(self.directory.glob("*.xml")):
            tpl = parse_template(path)
            if tpl:
                by_name[tpl.name.lower()] = tpl
        self._by_name, self._sig = by_name, sig

    def get(self, name: str) -> Template | None:
        self._refresh()
        return self._by_name.get(name.lower())

    def all(self) -> list[Template]:
        self._refresh()
        return list(self._by_name.values())
