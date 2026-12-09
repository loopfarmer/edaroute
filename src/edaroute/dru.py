"""Standalone KiCad custom DRC rule (`.kicad_dru`) parser for `edaroute` placement constraints."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import kicad

_NETCLASS_A = re.compile(r"A\s*\.\s*(?:NetClass|netclass)\s*==\s*['\"]([^'\"]+)['\"]")
_NETCLASS_B = re.compile(r"B\s*\.\s*(?:NetClass|netclass)\s*==\s*['\"]([^'\"]+)['\"]")
_SINGLE_NC = re.compile(r"(?:A|B)\s*\.\s*(?:NetClass|netclass)\s*==\s*['\"]([^'\"]+)['\"]")
_REF_COND = re.compile(r"A\s*\.\s*Reference\s*(?:==|match)\s*['\"]([^'\"]+)['\"]")


def _parse_mm(raw: str) -> float:
    s = str(raw).strip().lower()
    if s.endswith("mm"):
        return float(s[:-2].strip())
    if s.endswith("um"):
        return float(s[:-2].strip()) / 1000.0
    if s.endswith("mil"):
        return float(s[:-3].strip()) * 0.0254
    return float(s)


@dataclass
class ClassClearance:
    name: str
    class_a: str
    class_b: str
    clearance_mm: float


@dataclass
class CourtyardOverride:
    name: str
    pattern: str
    clearance_mm: float


@dataclass
class CustomRuleSet:
    class_clearances: list[ClassClearance] = field(default_factory=list)
    courtyard_overrides: list[CourtyardOverride] = field(default_factory=list)
    edge_clearance_mm: float | None = None
    hole_clearance_mm: float | None = None


def parse_dru(source: str | Path) -> CustomRuleSet:
    """Parse KiCad `(version 1)` `.kicad_dru` file or text into class clearances & courtyard overrides."""
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and Path(source).exists()):
        p = Path(source)
        if not p.exists():
            return CustomRuleSet()
        text = p.read_text(errors="replace")
    else:
        text = str(source)
    if not text.strip():
        return CustomRuleSet()

    cleaned = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    root, _ = kicad.sexp("(\n" + cleaned + "\n)", 0)

    out = CustomRuleSet()
    for node in root:
        if not isinstance(node, list) or not node or node[0] != "rule" or len(node) < 2:
            continue
        name = str(node[1])
        cond = ""
        constraints = []
        for ch in node[2:]:
            if not isinstance(ch, list) or not ch:
                continue
            if ch[0] == "condition" and len(ch) >= 2:
                cond = str(ch[1])
            elif ch[0] == "constraint" and len(ch) >= 2:
                constraints.append(ch)
        for c in constraints:
            ctype = str(c[1])
            min_mm = None
            for sub in c[2:]:
                if isinstance(sub, list) and len(sub) >= 2 and sub[0] == "min":
                    try:
                        min_mm = _parse_mm(str(sub[1]))
                    except ValueError:
                        min_mm = None
            if min_mm is None:
                continue
            if ctype == "edge_clearance" and not _SINGLE_NC.search(cond):
                out.edge_clearance_mm = max(out.edge_clearance_mm or 0.0, min_mm)
            elif ctype == "hole_clearance" and not _SINGLE_NC.search(cond):
                out.hole_clearance_mm = max(out.hole_clearance_mm or 0.0, min_mm)
            if ctype in ("clearance", "edge_clearance", "hole_clearance"):
                ma, mb = _NETCLASS_A.search(cond), _NETCLASS_B.search(cond)
                if ma and mb:
                    out.class_clearances.append(ClassClearance(name, ma.group(1), mb.group(1), min_mm))
                else:
                    singles = _SINGLE_NC.findall(cond)
                    if len(singles) >= 2:
                        out.class_clearances.append(ClassClearance(name, singles[0], singles[1], min_mm))
                    elif len(singles) == 1:
                        out.class_clearances.append(ClassClearance(name, singles[0], "*", min_mm))
            elif ctype == "courtyard_clearance":
                mr = _REF_COND.search(cond)
                out.courtyard_overrides.append(CourtyardOverride(name, mr.group(1) if mr else "*", min_mm))
    return out
