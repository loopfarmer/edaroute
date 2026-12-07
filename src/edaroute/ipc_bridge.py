"""Out-of-process KiCad IPC placement bridge (`edaroute ipc`) with explicit socket targeting.

Supports multi-instance KiCad `api.sock` discovery, selection-scoped `refine`, live
`CriticSession` scoring, and single-commit placement deltas with safe rotation handling.
"""
from __future__ import annotations

import glob
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


def discover_ipc_sockets(
    *,
    env: dict[str, str] | None = None,
    search_dirs: list[Path] | None = None,
) -> list[str]:
    """Return available KiCad IPC socket URIs (`ipc://...`), env override first."""
    environ = os.environ if env is None else env
    found: list[str] = []
    explicit = environ.get("KICAD_API_SOCKET")
    if explicit:
        found.append(explicit)

    dirs = list(search_dirs) if search_dirs is not None else [
        Path(tempfile.gettempdir()) / "kicad",
        Path("/tmp/kicad"),
        Path(environ.get("XDG_RUNTIME_DIR", "")) / "kicad" if environ.get("XDG_RUNTIME_DIR") else None,
    ]
    for d in dirs:
        if not d or not Path(d).exists():
            continue
        for hit in sorted(glob.glob(str(Path(d) / "*.sock"))):
            uri = f"ipc://{hit}"
            if uri not in found:
                found.append(uri)
    return found


@dataclass
class PlacementDelta:
    ref: str
    x_mm: float
    y_mm: float
    rotation_deg: float
    dx_mm: float
    dy_mm: float
    drot_deg: float
    flipped: bool = False


def compute_placement_deltas(
    before_parts: list[dict[str, Any]],
    after_parts: list[dict[str, Any]],
    *,
    tol_mm: float = 1e-4,
) -> list[PlacementDelta]:
    """Compute minimal delta list from before/after part dicts (`ref`, `x`, `y`, `rotation`, `side`)."""
    before = {str(p["ref"]): p for p in before_parts}
    deltas: list[PlacementDelta] = []
    for ap in after_parts:
        ref = str(ap["ref"])
        bp = before.get(ref)
        if bp is None:
            continue
        dx = float(ap["x"]) - float(bp["x"])
        dy = float(ap["y"]) - float(bp["y"])
        drot = (float(ap.get("rotation", 0.0)) - float(bp.get("rotation", 0.0))) % 360.0
        flipped = str(ap.get("side", "top")) != str(bp.get("side", "top"))
        if math.hypot(dx, dy) > tol_mm or drot > 0.01 or flipped:
            deltas.append(PlacementDelta(
                ref=ref,
                x_mm=round(float(ap["x"]), 5),
                y_mm=round(float(ap["y"]), 5),
                rotation_deg=round(float(ap.get("rotation", 0.0)) % 360.0, 2),
                dx_mm=round(dx, 5),
                dy_mm=round(dy, 5),
                drot_deg=round(drot, 2),
                flipped=flipped,
            ))
    return deltas


def _fp_ref(item: Any) -> str:
    rf = getattr(item, "reference_field", None)
    if rf is not None:
        txt = getattr(rf, "text", rf)
        val = getattr(txt, "value", None)
        if val is not None:
            return str(val)
        return str(txt)
    ref = getattr(item, "ref", "")
    return str(ref)


def _is_kipy_item(fp: Any) -> bool:
    return hasattr(fp, "proto")


def _update_kipy_items(board: Any, items: list[Any]) -> None:
    """Send direct UpdateItems protobuf command (avoids kicad-python double-unpack bug on some builds)."""
    if not items:
        return
    if hasattr(board, "client") and hasattr(board, "document") and all(_is_kipy_item(it) for it in items):
        try:
            from kipy.proto.common.commands import editor_commands_pb2  # type: ignore
            from kipy.proto.common.types import base_types_pb2  # type: ignore
            from kipy.util import pack_any  # type: ignore

            cmd = editor_commands_pb2.UpdateItems()
            cmd.header.document.CopyFrom(board.document)
            cmd.items.extend(pack_any(item.proto) for item in items)
            resp = board.client.send(cmd, editor_commands_pb2.UpdateItemsResponse)
            bad = [
                x.status.error_message or editor_commands_pb2.ItemStatusCode.Name(x.status.code)
                for x in resp.updated_items
                if x.status.code != editor_commands_pb2.ItemStatusCode.ISC_OK
            ]
            if resp.status != base_types_pb2.ItemRequestStatus.IRS_OK or bad or len(resp.updated_items) != len(cmd.items):
                raise RuntimeError(
                    f"KiCad updated {len(resp.updated_items) - len(bad)} of {len(cmd.items)} items: "
                    f"{'; '.join(bad) or base_types_pb2.ItemRequestStatus.Name(resp.status)}"
                )
            return
        except ImportError:
            pass
    board.update_items(items)


class KiCadIPCBridge:
    """Out-of-process KiCad 10/11 IPC placement controller (supports mock clients for testing)."""

    def __init__(self, socket_path: str | None = None, *, safe_rotation: bool = True, client: Any = None):
        self.socket_path = socket_path
        self.safe_rotation = safe_rotation
        self._client = client

    def _connect(self):
        if self._client is not None:
            return self._client
        sockets = [self.socket_path] if self.socket_path else discover_ipc_sockets()
        if not self.socket_path and len(sockets) > 1:
            raise RuntimeError(
                f"multiple KiCad IPC sockets active ({sockets}); pass --socket or set KICAD_API_SOCKET explicitly"
            )
        if not sockets:
            raise RuntimeError("no KiCad IPC api.sock found; start KiCad with API server enabled or pass --socket")
        try:
            from kipy import KiCad  # type: ignore
        except ImportError as e:
            raise RuntimeError("kicad-python (`kipy`) is required for live KiCad IPC sessions") from e
        self.socket_path = sockets[0]
        self._client = KiCad(socket_path=self.socket_path)
        return self._client

    def _board(self):
        c = self._connect()
        return c.get_board()

    def get_selected_refs(self) -> list[str]:
        b = self._board()
        if hasattr(b, "get_selected_refs"):
            return list(b.get_selected_refs())
        if hasattr(b, "get_selection"):
            try:
                sel = b.get_selection()
            except Exception as e:
                if "headless" in str(e).lower():
                    return []
                raise
            refs = []
            for item in sel:
                ref = _fp_ref(item)
                if ref:
                    refs.append(ref)
            return refs
        return []

    def snapshot_parts(self) -> list[dict[str, Any]]:
        b = self._board()
        if hasattr(b, "snapshot_parts"):
            return list(b.snapshot_parts())
        fps = b.get_footprints() if hasattr(b, "get_footprints") else []
        to_mm = None
        bl_b_cu = None
        try:
            from kipy.proto.board.board_types_pb2 import BoardLayer  # type: ignore
            from kipy.util.units import to_mm as _to_mm  # type: ignore

            to_mm = _to_mm
            bl_b_cu = BoardLayer.BL_B_Cu
        except ImportError:
            pass

        out = []
        for fp in fps:
            ref = _fp_ref(fp)
            pos = getattr(fp, "position", None)
            kipy_fp = _is_kipy_item(fp) or (pos is not None and hasattr(pos, "proto"))
            raw_x = getattr(pos, "x", getattr(fp, "x", 0.0))
            raw_y = getattr(pos, "y", getattr(fp, "y", 0.0))
            if kipy_fp:
                if to_mm is not None:
                    x = float(to_mm(int(raw_x)))
                    y = float(to_mm(int(raw_y)))
                else:
                    x = float(raw_x) / 1_000_000.0
                    y = float(raw_y) / 1_000_000.0
            else:
                x = float(raw_x)
                y = float(raw_y)
            orient = getattr(fp, "orientation", getattr(fp, "rotation", 0.0))
            rot = float(orient.degrees) if hasattr(orient, "degrees") else float(orient)
            lyr = getattr(fp, "layer", "F.Cu")
            if isinstance(lyr, int):
                is_back = lyr == (bl_b_cu if bl_b_cu is not None else 34)
            else:
                is_back = "B.Cu" in str(lyr)
            out.append({"ref": ref, "x": x, "y": y, "rotation": rot, "side": "bottom" if is_back else "top"})
        return out

    def apply_deltas(self, deltas: list[PlacementDelta], *, dry_run: bool = False) -> dict[str, Any]:
        """Push placement deltas into live KiCad inside one undoable commit (or report in dry-run)."""
        warnings = []
        if self.safe_rotation:
            turned = [d.ref for d in deltas if d.drot_deg > 0.01]
            if turned:
                warnings.append(
                    f"safe_rotation: {len(turned)} turned footprint(s) ({', '.join(turned[:8])}); "
                    "verify text orientation under KiCad #26164 on nightly IPC builds"
                )
        if dry_run or not deltas:
            return {"applied": 0, "dry_run": dry_run, "deltas": [asdict(d) for d in deltas], "warnings": warnings}
        b = self._board()
        if hasattr(b, "apply_deltas"):
            res = b.apply_deltas([asdict(d) for d in deltas])
            return {"applied": len(deltas), "dry_run": False, "backend": res, "warnings": warnings}
        commit = b.begin_commit()
        try:
            fps = {_fp_ref(fp): fp for fp in b.get_footprints()}
            updated = []
            flipped = []
            for d in deltas:
                fp = fps.get(d.ref)
                if fp is None:
                    continue
                if d.flipped:
                    flipped.append(fp)
                if _is_kipy_item(fp):
                    from kipy.geometry import Angle, Vector2  # type: ignore
                    from kipy.util.units import from_mm  # type: ignore

                    fp.position = Vector2.from_xy(from_mm(d.x_mm), from_mm(d.y_mm))
                    fp.orientation = Angle.from_degrees(d.rotation_deg)
                else:
                    if hasattr(fp, "position"):
                        fp.position.x = d.x_mm
                        fp.position.y = d.y_mm
                    if hasattr(fp, "orientation"):
                        fp.orientation = d.rotation_deg
                updated.append(fp)
            if flipped and hasattr(b, "flip_items"):
                try:
                    from kipy.proto.board.board_commands_pb2 import BoardFlipDirection  # type: ignore

                    b.flip_items(flipped, BoardFlipDirection.BFD_TOP_BOTTOM)
                except ImportError:
                    b.flip_items(flipped)
            if updated:
                _update_kipy_items(b, updated)
            b.push_commit(commit, f"edaroute ipc refine ({len(updated)} parts)")
            return {"applied": len(updated), "dry_run": False, "warnings": warnings}
        except Exception:
            if hasattr(b, "drop_commit"):
                b.drop_commit(commit)
            raise
