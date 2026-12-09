"""Multi-stage, mixed-weighting placement guidelines and physical constraint specs for `edaroute refine`."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class MoatBarrier:
    """Galvanic/RF isolation moat corridor: forbids non-barrier parts and locks barrier orientation."""
    name: str
    rect: tuple[float, float, float, float]   # (x0, y0, x1, y1) in mm
    allowed_refs: tuple[str, ...] = ()
    side_a: tuple[str, ...] = ()               # the nets that belong inside (edaloop isolation side_a), for the critic

    def critic_row(self) -> dict:
        return {"name": self.name, "rect": list(self.rect), "allowed_refs": list(self.allowed_refs), "side_a": list(self.side_a)}

    def is_allowed(self, ref: str) -> bool:
        return any(re.search(pat, ref) for pat in self.allowed_refs)


@dataclass
class HeightKeepout:
    """3D enclosure ceiling or bottom-side pogo/testpad clearance keepout."""
    name: str
    rect: tuple[float, float, float, float]
    max_height_mm: float = 1.5
    side: str = "both"  # "top" | "bottom" | "both"


@dataclass
class BendZoneKeepout:
    """Rigid-flex bend region where footprints must never be placed."""
    name: str
    rect: tuple[float, float, float, float]


@dataclass
class PlacementStage:
    """One optimization stage with its own budget share, move operators, and mixed cost weights."""
    name: str
    budget_fraction: float = 1.0
    passes: int | None = None
    nudges: tuple[float, ...] = (0.25, 0.5, 1.0, 2.0)
    allow_turns: bool = True
    allow_swaps: bool = True
    allow_group_nudges: bool = True
    allow_side_flip: bool = False
    focus: tuple[str, ...] = ()          # e.g. ("rf", "hsi", "limiter", "escape", "power", "thermal", "decoupling")
    lock_classes: tuple[str, ...] = ()   # e.g. ("rf",) freezes RF chain parts during later stages
    weights: dict[str, float] = field(default_factory=dict)


@dataclass
class PlacementGuidelines:
    """Full constraint + multi-stage schedule passed into `refine()`."""
    profile: str = "single_stage"
    stages: list[PlacementStage] = field(default_factory=list)
    locked_rotation: list[str] = field(default_factory=list)
    fixed: list[str] = field(default_factory=list)
    moat_barriers: list[MoatBarrier] = field(default_factory=list)
    height_keepouts: list[HeightKeepout] = field(default_factory=list)
    bend_zones: list[BendZoneKeepout] = field(default_factory=list)
    dru_clearances: list[dict[str, Any]] = field(default_factory=list)
    part_heights_mm: dict[str, float] = field(default_factory=dict)
    rigid_clusters: list[list[str]] = field(default_factory=list)
    power_rails: list[dict] = field(default_factory=list)
    part_watts: dict[str, float] = field(default_factory=dict)
    hsi_pairs: list[dict] = field(default_factory=list)
    proximity: list[dict] = field(default_factory=list)   # [{a, b, max_mm, name}]: parts that must sit close (PHY and magnetics)
    analytical_seed: bool = False
    edge_clearance_mm: float = 0.0
    body_clearance_mm: float = 0.0

    def rotation_locked(self, ref: str) -> bool:
        return any(re.search(pat, ref) for pat in self.locked_rotation) or any(
            m.is_allowed(ref) for m in self.moat_barriers
        )


def build_profile(name: str) -> list[PlacementStage]:
    """Return a copy of a built-in multi-stage placement profile."""
    if name == "single_stage":
        return [
            PlacementStage(
                name="single_stage",
                budget_fraction=1.0,
                nudges=(0.25, 0.5, 1.0, 2.0),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                weights={
                    "rf_excess_mm": 1.0,
                    "escape": 5.0,
                    "rf_crossing": 0.2,
                    "limiter_crossing": 5.0,
                    "overflow": 2.0,
                    "hsi_length_mm": 0.5,
                    "hsi_skew_mm": 3.0,
                    "power_ir_mm_a": 1.0,
                    "thermal_crowding": 2.0,
                    "decoupling_mm": 1.5,
                },
            )
        ]
    if name == "rf_hsi_power_default":
        return [
            PlacementStage(
                name="rf_hsi_anchor",
                budget_fraction=0.40,
                nudges=(2.0, 1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=False,
                allow_group_nudges=True,
                focus=("rf", "hsi", "limiter"),
                weights={
                    "rf_excess_mm": 3.0,
                    "hsi_length_mm": 2.0,
                    "hsi_skew_mm": 5.0,
                    "limiter_crossing": 8.0,
                    "escape": 2.0,
                    "rf_crossing": 0.1,
                    "power_ir_mm_a": 0.3,
                    "thermal_crowding": 0.5,
                    "decoupling_mm": 0.5,
                    "overflow": 0.5,
                },
            ),
            PlacementStage(
                name="power_thermal",
                budget_fraction=0.30,
                nudges=(2.0, 1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                focus=("power", "thermal", "decoupling", "rf", "hsi"),
                lock_classes=("rf",),
                weights={
                    "rf_excess_mm": 3.0,
                    "hsi_length_mm": 1.5,
                    "hsi_skew_mm": 5.0,
                    "limiter_crossing": 7.0,
                    "escape": 3.0,
                    "rf_crossing": 0.2,
                    "power_ir_mm_a": 2.5,
                    "thermal_crowding": 3.0,
                    "decoupling_mm": 2.0,
                    "overflow": 1.5,
                },
            ),
            PlacementStage(
                name="escape_polish",
                budget_fraction=0.30,
                nudges=(1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                weights={
                    "rf_excess_mm": 2.5,
                    "hsi_length_mm": 1.5,
                    "hsi_skew_mm": 4.0,
                    "limiter_crossing": 6.0,
                    "escape": 6.0,
                    "rf_crossing": 0.5,
                    "power_ir_mm_a": 1.5,
                    "thermal_crowding": 2.0,
                    "decoupling_mm": 1.5,
                    "overflow": 3.0,
                },
            ),
        ]
    if name == "mixed_hdi":
        return [
            PlacementStage(
                name="rf_hsi_anchor",
                budget_fraction=0.35,
                nudges=(2.0, 1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=False,
                allow_group_nudges=True,
                focus=("rf", "hsi", "limiter"),
                weights={
                    "rf_excess_mm": 3.0,
                    "hsi_length_mm": 2.5,
                    "hsi_skew_mm": 6.0,
                    "limiter_crossing": 8.0,
                    "escape": 3.0,
                    "rf_crossing": 0.1,
                    "power_ir_mm_a": 0.5,
                    "thermal_crowding": 0.5,
                    "decoupling_mm": 1.0,
                    "overflow": 1.0,
                },
            ),
            PlacementStage(
                name="power_thermal",
                budget_fraction=0.30,
                nudges=(2.0, 1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                focus=("power", "thermal", "decoupling", "hsi"),
                lock_classes=("rf",),
                weights={
                    "rf_excess_mm": 3.0,
                    "hsi_length_mm": 2.0,
                    "hsi_skew_mm": 6.0,
                    "limiter_crossing": 7.0,
                    "escape": 4.0,
                    "rf_crossing": 0.3,
                    "power_ir_mm_a": 2.5,
                    "thermal_crowding": 3.0,
                    "decoupling_mm": 2.5,
                    "overflow": 2.0,
                },
            ),
            PlacementStage(
                name="hdi_escape_polish",
                budget_fraction=0.35,
                nudges=(1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                weights={
                    "rf_excess_mm": 2.5,
                    "hsi_length_mm": 2.0,
                    "hsi_skew_mm": 6.0,
                    "limiter_crossing": 6.0,
                    "escape": 7.0,
                    "rf_crossing": 0.5,
                    "power_ir_mm_a": 1.5,
                    "thermal_crowding": 2.0,
                    "decoupling_mm": 2.5,
                    "overflow": 4.0,
                },
            ),
        ]
    if name == "analytical_mixed":
        return build_profile("rf_hsi_power_default")
    if name == "miniaturize":
        return [
            PlacementStage(
                name="rf_hsi_anchor",
                budget_fraction=0.35,
                nudges=(1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=False,
                allow_group_nudges=True,
                focus=("rf", "hsi", "limiter"),
                weights={
                    "rf_excess_mm": 3.0,
                    "hsi_length_mm": 2.0,
                    "hsi_skew_mm": 5.0,
                    "limiter_crossing": 8.0,
                    "escape": 2.5,
                    "rf_crossing": 0.2,
                    "board_area_mm2": 0.5,
                },
            ),
            PlacementStage(
                name="compact_side_flip",
                budget_fraction=0.35,
                nudges=(1.0, 0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=True,
                allow_side_flip=True,
                focus=("decoupling", "power", "thermal"),
                lock_classes=("rf",),
                weights={
                    "rf_excess_mm": 3.0,
                    "power_ir_mm_a": 2.0,
                    "decoupling_mm": 3.0,
                    "thermal_crowding": 2.0,
                    "escape": 3.5,
                    "board_area_mm2": 1.5,
                },
            ),
            PlacementStage(
                name="polish",
                budget_fraction=0.30,
                nudges=(0.5, 0.25),
                allow_turns=True,
                allow_swaps=True,
                allow_group_nudges=False,
                allow_side_flip=False,
                weights={
                    "rf_excess_mm": 2.5,
                    "escape": 5.0,
                    "overflow": 3.0,
                    "decoupling_mm": 2.0,
                    "board_area_mm2": 1.0,
                },
            ),
        ]
    raise ValueError(f"unknown placement profile {name!r}; expected one of: {', '.join(PROFILES)}")


PROFILES = ("single_stage", "rf_hsi_power_default", "mixed_hdi", "analytical_mixed", "miniaturize")


def _parse_moats(raw: list[dict] | None) -> list[MoatBarrier]:
    out = []
    for i, item in enumerate(raw or ()):
        if not isinstance(item, dict) or not item.get("rect"):
            continue
        r = [float(x) for x in item["rect"]]
        if len(r) != 4:
            raise ValueError(f"moat_barriers[{i}].rect must be [x0, y0, x1, y1]")
        allowed = tuple(str(x) for x in (item.get("allowed_refs") or ()))
        out.append(MoatBarrier(str(item.get("name") or f"moat_{i}"), (min(r[0], r[2]), min(r[1], r[3]), max(r[0], r[2]), max(r[1], r[3])), allowed,
                               tuple(str(x) for x in (item.get("side_a") or ()))))
    return out


def _parse_stages(raw: list[dict] | None) -> list[PlacementStage]:
    stages = []
    for i, row in enumerate(raw or ()):
        if not isinstance(row, dict):
            raise TypeError(f"stages[{i}] must be a mapping")
        stages.append(PlacementStage(
            name=str(row.get("name") or f"stage_{i + 1}"),
            budget_fraction=float(row.get("budget_fraction", 1.0 / max(len(raw or ()), 1))),
            passes=int(row["passes"]) if row.get("passes") is not None else None,
            nudges=tuple(float(x) for x in (row.get("nudges") or (0.25, 0.5, 1.0, 2.0))),
            allow_turns=bool(row.get("allow_turns", True)),
            allow_swaps=bool(row.get("allow_swaps", True)),
            allow_group_nudges=bool(row.get("allow_group_nudges", True)),
            allow_side_flip=bool(row.get("allow_side_flip", False)),
            focus=tuple(str(x) for x in (row.get("focus") or ())),
            lock_classes=tuple(str(x) for x in (row.get("lock_classes") or ())),
            weights={str(k): float(v) for k, v in (row.get("weights") or {}).items()},
        ))
    return stages


def moats_from_isolation(isolation: dict | None) -> list[MoatBarrier]:
    """MoatBarriers from edaloop's `isolation:` section: each barrier with a `rect` is a corridor, its `allowed_refs` the parts
    that may sit in it. edaloop's `isolation` check measures the copper gap; this keeps placement out of the corridor, so both
    tools read one statement of the barrier."""
    out = []
    for i, bar in enumerate((isolation or {}).get("barriers") or ()):
        if not isinstance(bar, dict) or not bar.get("rect"):
            continue
        out += _parse_moats([{"name": bar.get("name") or f"isolation_{i}", "rect": bar["rect"],
                              "allowed_refs": bar.get("allowed_refs") or (), "side_a": bar.get("side_a") or ()}])
    return out


def find_edaloop_yaml(board_path: Path, levels: int = 3) -> Path | None:
    """The `edaloop.yaml` beside the board or in one of the few folders above it, so placement sees edaloop's barriers."""
    d = Path(board_path).resolve().parent
    for _ in range(levels + 1):
        if (d / "edaloop.yaml").is_file():
            return d / "edaloop.yaml"
        if d.parent == d:
            break
        d = d.parent
    return None


def _load_yaml_dict(path: Path) -> dict[str, Any]:
    import yaml
    doc = yaml.safe_load(Path(path).read_text())
    return doc if isinstance(doc, dict) else {}


def load_guidelines(
    guidelines_path: Path | dict | None = None,
    profile: str | None = None,
    chains_path: Path | None = None,
    lock_rotation: str | None = None,
    dru_path: Path | None = None,
    edaloop_path: Path | None = None,
) -> PlacementGuidelines:
    """Load multi-stage guidelines and constraints from YAML, embedded chain metadata, or `.kicad_dru`.

    `edaloop_path` (an `edaloop.yaml`) adds its `isolation` barriers as moat corridors, as does an `isolation` key in
    the guidelines themselves.
    """
    from . import dru as dru_mod

    merged: dict[str, Any] = {}
    if chains_path is not None and Path(chains_path).is_file():
        cdoc = _load_yaml_dict(Path(chains_path))
        for sec in ("placement", "guidelines"):
            if isinstance(cdoc.get(sec), dict):
                merged.update(cdoc[sec])
        for k in ("locked_rotation", "fixed", "moat_barriers", "height_keepouts", "bend_zones", "part_heights_mm", "rigid_clusters", "power_rails", "part_watts", "hsi_pairs", "proximity", "isolation"):
            if k in cdoc and cdoc[k] is not None:
                merged[k] = cdoc[k]
        if cdoc.get("guidelines") and not isinstance(cdoc.get("guidelines"), dict):
            merged["guidelines"] = cdoc["guidelines"]

    if isinstance(guidelines_path, dict):
        merged.update(guidelines_path)
    elif guidelines_path is not None:
        gdoc = _load_yaml_dict(Path(guidelines_path))
        if isinstance(gdoc.get("placement"), dict):
            merged.update(gdoc["placement"])
        merged.update({k: v for k, v in gdoc.items() if k != "placement"})

    raw_stages = merged.get("stages")
    has_mixed_meta = any(merged.get(k) for k in ("power_rails", "part_watts", "hsi_pairs", "moat_barriers", "rigid_clusters", "guidelines", "isolation", "proximity"))
    chosen_profile = profile or merged.get("profile") or ("rf_hsi_power_default" if (has_mixed_meta and not raw_stages) else "single_stage")
    stages = _parse_stages(raw_stages) if raw_stages else build_profile(chosen_profile)

    locked_rot = [str(x) for x in (merged.get("locked_rotation") or ())]
    if lock_rotation:
        locked_rot.append(str(lock_rotation))
    fixed = [str(x) for x in (merged.get("fixed") or ())]

    height_kos = [
        HeightKeepout(
            str(h.get("name") or f"height_{i}"),
            (min(float(h["rect"][0]), float(h["rect"][2])), min(float(h["rect"][1]), float(h["rect"][3])),
             max(float(h["rect"][0]), float(h["rect"][2])), max(float(h["rect"][1]), float(h["rect"][3]))),
            float(h.get("max_height_mm", 1.5)),
            str(h.get("side") or "both").lower(),
        )
        for i, h in enumerate(merged.get("height_keepouts") or ())
        if isinstance(h, dict) and len(h.get("rect") or ()) == 4
    ]
    bend_zones = [
        BendZoneKeepout(
            str(b.get("name") or f"bend_{i}"),
            (min(float(r[0]), float(r[2])), min(float(r[1]), float(r[3])), max(float(r[0]), float(r[2])), max(float(r[1]), float(r[3]))),
        )
        for i, b in enumerate(merged.get("bend_zones") or ())
        if isinstance(b, dict) for r in [b.get("rect") or b.get("bounds") or ()] if len(r) == 4
    ]
    dru_rules = []
    dru_edge_mm = None
    if dru_path is not None and Path(dru_path).is_file():
        rs = dru_mod.parse_dru(Path(dru_path))
        dru_rules.extend({"class_a": r.class_a, "class_b": r.class_b, "clearance_mm": r.clearance_mm} for r in rs.class_clearances)
        dru_edge_mm = rs.edge_clearance_mm
    elif merged.get("dru_clearances"):
        dru_rules.extend(list(merged.get("dru_clearances") or ()))

    edge_clr = float(merged["edge_clearance_mm"]) if merged.get("edge_clearance_mm") is not None else float(dru_edge_mm or 0.0)
    body_clr = float(merged.get("body_clearance_mm", 0.0) or 0.0)

    return PlacementGuidelines(
        profile=chosen_profile,
        stages=stages,
        locked_rotation=locked_rot,
        fixed=fixed,
        moat_barriers=_parse_moats(merged.get("moat_barriers")) + moats_from_isolation(
            merged.get("isolation") or (_load_yaml_dict(Path(edaloop_path)).get("isolation")
                                        if edaloop_path is not None and Path(edaloop_path).is_file() else None)),
        height_keepouts=height_kos,
        bend_zones=bend_zones,
        dru_clearances=dru_rules,
        part_heights_mm={str(k): float(v) for k, v in (merged.get("part_heights_mm") or {}).items()},
        rigid_clusters=[[str(r) for r in grp] for grp in (merged.get("rigid_clusters") or ()) if len(grp) >= 2],
        power_rails=list(merged.get("power_rails") or ()),
        part_watts={str(k): float(v) for k, v in (merged.get("part_watts") or {}).items()},
        hsi_pairs=list(merged.get("hsi_pairs") or ()),
        proximity=list(merged.get("proximity") or ()),
        analytical_seed=bool(merged.get("analytical_seed", chosen_profile == "analytical_mixed")),
        edge_clearance_mm=edge_clr,
        body_clearance_mm=body_clr,
    )
