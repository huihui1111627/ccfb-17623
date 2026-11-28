"""配置清单生成：把每个组件的 knob 模板按容器限额渲染成可直接落地的配置。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from .catalog import CATALOG_BY_KEY
from .model import Container, ServiceDefinition


@dataclass
class RenderedKnob:
    component: str
    target: str
    flag: str
    value: str
    description: str


def render_knobs(service: ServiceDefinition, container: Container) -> List[RenderedKnob]:
    quota = container.effective_cpus
    limit = container.mem_mb
    mapping = {
        "quota": str(quota),
        "limit_mb": str(limit),
        "limit_mb_75": str(int(limit * 0.75)),
        "limit_mb_soft": str(int(limit * 0.90)),
        "netty_io": str(2 * quota),
    }
    out: List[RenderedKnob] = []
    for key, ver in service.components.items():
        comp = CATALOG_BY_KEY[key]
        if comp.kind == "shim":
            continue
        for knob in comp.knobs:
            value = knob.template
            for k, v in mapping.items():
                value = value.replace("{" + k + "}", v)
            out.append(RenderedKnob(
                component=comp.name, target=knob.target, flag=knob.flag,
                value=value, description=knob.description,
            ))
    return out


def config_report(service: ServiceDefinition, container: Container) -> List[Dict[str, str]]:
    return [
        {
            "component": r.component, "target": r.target, "flag": r.flag,
            "value": r.value, "description": r.description,
        }
        for r in render_knobs(service, container)
    ]
