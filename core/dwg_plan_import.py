"""
United Panel DWG/DXF plan import.

Converts DWG → DXF via bundled LibreDWG (dwg2dxf), then parses ENTITIES for
wall-layer LINE / LWPOLYLINE geometry. LibreDWG DXF often fails under ezdxf
(recover), so we use a tolerant group-code parser instead of a full DXF load.

Returns the same preview shape as pdf_plan_import.extract_plan_from_pdf_bytes
so persist_plan_import can be reused.
"""
from __future__ import annotations

import io
import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Layers that typically carry panel / partition wall faces in UP CAD.
WALL_LAYER_EXACT = {
    "W",
    "WALL",
    "COOLROOM PARTITION",
    "AC-PIR100mm",
    "AC 75mm PIR PANEL",
    "AC 200 PIR PANEL",
    "AC 50 PIR PANEL",
}
# Short hatch / panel-tick strokes — not structural walls.
HATCH_TICK_LAYERS = {"W"}
WALL_LAYER_RE = re.compile(
    r"(PIR\s*\d*\s*mm|PIR\s*PANEL|\bPANEL\b|\bWALL\b|PARTITION|COOLROOM|COLDROOM|CHILLER|FREEZER)",
    re.IGNORECASE,
)
# Annotation, fixtures, and sheet furniture — never turned into walls.
JUNK_LAYER_RE = re.compile(
    r"(DEFPOINTS|VIEWPORT|\bHATCH\b|\bDIM\b|\bTEXT\b|\bCENTER\b|\bAXIS\b|\bGRID\b|"
    r"\bTITLE\b|\bTITTLE\b|\bBORDER\b|\bVIEW\b|\bWINDOW\b|\bDOOR\b|\bFITTING\b|"
    r"\bDRAIN\b|\bBOLT\b|\bROOF\b|\bSCREW\b|\bSTAIR\b|\bRAIL\b|\bPARKING\b|\bROAD\b|"
    r"\bNOTE\b|\bCOMMENT\b|\bLEADER\b|\bFURNITURE\b|\bTREE\b|\bPLANT\b|\bLEVEL\b|\bSECT\b)",
    re.IGNORECASE,
)

# Double-line face gap ranges (mm) by layer hint. Fallback uses STANDARD_THICKNESSES.
LAYER_PAIR_RANGE: dict[str, tuple[float, float]] = {
    "AC-PIR100mm": (80, 130),
    "AC 75mm PIR PANEL": (55, 95),
    "AC 200 PIR PANEL": (160, 240),
    "AC 50 PIR PANEL": (40, 120),
    "W": (50, 95),
    "COOLROOM PARTITION": (90, 160),
}
STANDARD_THICKNESSES = (50, 75, 100, 125, 150, 200)
DEFAULT_PAIR_RANGE = (45, 220)
DOUBLE_STROKE_RANGE = (15.0, 45.0)
MIN_FACE_LEN_MM = 80.0
MIN_WALL_LEN_MM = 200.0
MIN_KEEP_UNPAIRED_MM = 250.0
MAX_COORD_MM = 1.0e8
MAX_SEG_LEN_MM = 5_000_000.0
ORIGIN_MARGIN_MM = 500.0
SPIKE_MIN_LEN_MM = 20000.0
SPIKE_MAX_INSIDE_FRAC = 0.4


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def find_dwg2dxf() -> Path | None:
    """Locate dwg2dxf: env DWG2DXF, PATH, or tools/libredwg next to the repo."""
    env = (os.environ.get("DWG2DXF") or "").strip()
    if env:
        p = Path(env)
        if p.is_file():
            return p
    which = shutil.which("dwg2dxf") or shutil.which("dwg2dxf.exe")
    if which:
        return Path(which)
    bundled = _repo_root() / "tools" / "libredwg" / "dwg2dxf.exe"
    if bundled.is_file():
        return bundled
    bundled_unix = _repo_root() / "tools" / "libredwg" / "dwg2dxf"
    if bundled_unix.is_file():
        return bundled_unix
    return None


def _thickness_from_layer(layer: str) -> float | None:
    m = re.search(r"(\d{2,3})\s*mm", layer, re.IGNORECASE)
    if m:
        return float(m.group(1))
    m = re.search(r"PIR\s*(\d{2,3})", layer, re.IGNORECASE)
    if m:
        return float(m.group(1))
    if re.search(r"\b200\b", layer):
        return 200.0
    if re.search(r"\b75\b", layer):
        return 75.0
    if re.search(r"\b50\b", layer):
        return 50.0
    if re.search(r"\b100\b", layer):
        return 100.0
    return None


def _pair_range_for_layer(layer: str) -> tuple[float, float]:
    if layer in LAYER_PAIR_RANGE:
        return LAYER_PAIR_RANGE[layer]
    t = _thickness_from_layer(layer)
    if t is not None:
        return (max(40.0, t * 0.7), t * 1.35)
    return DEFAULT_PAIR_RANGE


def _is_junk_layer(layer: str) -> bool:
    name = (layer or "").strip()
    if not name:
        return True
    return bool(JUNK_LAYER_RE.search(name))


def _is_wall_layer(layer: str) -> bool:
    name = (layer or "").strip()
    if not name or _is_junk_layer(name):
        return False
    if name in WALL_LAYER_EXACT or name.upper() in {x.upper() for x in WALL_LAYER_EXACT}:
        return True
    return bool(WALL_LAYER_RE.search(name))


def _height_from_layer(layer: str) -> float | None:
    """Room height written into a layer name, e.g. '3600mm HT'."""
    match = re.search(r"(\d{3,5})\s*mm\s*H(?:T|EIGHT)?\b", layer or "", re.IGNORECASE)
    if not match:
        return None
    height = float(match.group(1))
    if 1500.0 <= height <= 20000.0:
        return height
    return None


def _unit_scale(span: float, insunits: int | None) -> float:
    """
    Convert source drawing units to millimetres.

    United Panel sheets are almost always already in millimetres, even when the
    DXF header says inches. Only scale when the drawing is too small to be mm.
    """
    if span >= 1500.0:
        return 1.0
    code = int(insunits or 0)
    if code == 1:  # inches
        return 25.4
    if code == 2:  # feet
        return 304.8
    if code == 5:  # centimetres
        return 10.0
    if code == 4:  # millimetres
        return 1.0
    if code == 6 or span < 500.0:  # metres, or a small unitless plan
        return 1000.0
    return 1.0


def _is_single_line_layer(layer: str) -> bool:
    """Layers that already store centerlines (not double-line faces)."""
    return (layer or "").strip().upper() == "WALL"


def convert_dwg_to_dxf(dwg_bytes: bytes, *, as_version: str = "r2000") -> bytes:
    """
    Convert DWG bytes to DXF via LibreDWG dwg2dxf.
    Raises RuntimeError if the converter is missing or conversion fails.
    """
    dwg2dxf = find_dwg2dxf()
    if dwg2dxf is None:
        raise RuntimeError(
            "DWG converter not found. Install LibreDWG dwg2dxf, or place it at "
            "tools/libredwg/dwg2dxf.exe, or set DWG2DXF to the executable path."
        )

    with tempfile.TemporaryDirectory(prefix="up_dwg_") as tmp:
        tmp_path = Path(tmp)
        dwg_path = tmp_path / "input.dwg"
        dxf_path = tmp_path / "input.dxf"
        dwg_path.write_bytes(dwg_bytes)
        cmd = [
            str(dwg2dxf),
            "-y",
            f"--as={as_version}",
            "-o",
            str(dxf_path),
            str(dwg_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(tmp_path),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("DWG→DXF conversion timed out.") from exc
        except OSError as exc:
            raise RuntimeError(f"Failed to run dwg2dxf: {exc}") from exc

        if not dxf_path.is_file() or dxf_path.stat().st_size < 64:
            # Some builds write beside the DWG with a fixed name
            alt = dwg_path.with_suffix(".dxf")
            if alt.is_file() and alt.stat().st_size >= 64:
                dxf_path = alt
            else:
                err = (proc.stderr or proc.stdout or "").strip()[:500]
                raise RuntimeError(
                    f"DWG→DXF conversion failed (exit {proc.returncode}). {err}"
                )
        return dxf_path.read_bytes()


def _entities_section(dxf_text: str) -> str:
    # LibreDWG pads group codes with spaces: "  0", "  2", etc.
    m = re.search(r"\n\s*0\nSECTION\n\s*2\nENTITIES\n", dxf_text)
    if not m:
        raise ValueError("DXF has no ENTITIES section.")
    start = m.end()
    end_m = re.search(r"\n\s*0\nENDSEC\n", dxf_text[start:])
    end = start + end_m.start() if end_m else len(dxf_text)
    return dxf_text[start:end]


# A new entity is group code 0 followed by a name. A coordinate or flag whose
# value is 0 must NOT split the entity — that bug dropped most AutoCAD walls.
_ENTITY_HEAD = re.compile(
    r"\n[ \t]*0\n([A-Za-z0-9_$.-]*[A-Za-z][A-Za-z0-9_$.-]*)\n"
)


def _iter_entity_blocks(section: str):
    source = "\n" + section
    matches = list(_ENTITY_HEAD.finditer(source))
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
        yield match.group(1).upper(), source[match.end() : end]


def _group_dict(block: str) -> dict[str, str]:
    # Last value wins for duplicate codes (fine for layer/coords we need).
    return dict(re.findall(r"\n\s*(\d+)\n([^\n]*)", "\n" + block))


def _make_segment(layer: str, x1: float, y1: float, x2: float, y2: float) -> dict | None:
    if not all(math.isfinite(v) for v in (x1, y1, x2, y2)):
        return None
    if max(abs(x1), abs(y1), abs(x2), abs(y2)) > MAX_COORD_MM:
        return None
    length = math.hypot(x2 - x1, y2 - y1)
    # Length is still in drawing units here. Drop only numeric noise;
    # the millimetre cutoff is applied after unit scaling.
    if length < 1e-4 or length > MAX_SEG_LEN_MM:
        return None
    return {
        "layer": (layer or "0").strip() or "0",
        "x1": x1,
        "y1": y1,
        "x2": x2,
        "y2": y2,
        "len": length,
        "mx": (x1 + x2) / 2,
        "my": (y1 + y2) / 2,
    }


def _paperspace(group: dict[str, str]) -> bool:
    try:
        return int(float(group.get("67", "0"))) == 1
    except ValueError:
        return False


def _parse_wall_segments(dxf_text: str) -> list[dict]:
    """LINE / LWPOLYLINE edges from the ENTITIES section (all layers)."""
    section = _entities_section(dxf_text)
    segs: list[dict] = []

    for etype, block in _iter_entity_blocks(section):
        if etype not in ("LINE", "LWPOLYLINE"):
            continue
        group = _group_dict(block)
        if _paperspace(group):
            continue
        layer = group.get("8", "0")
        if etype == "LINE":
            try:
                segment = _make_segment(
                    layer,
                    float(group["10"]),
                    float(group["20"]),
                    float(group["11"]),
                    float(group["21"]),
                )
            except (KeyError, ValueError):
                continue
            if segment:
                segs.append(segment)
            continue

        xs = [float(x) for x in re.findall(r"\n\s*10\n([^\n]*)", "\n" + block)]
        ys = [float(y) for y in re.findall(r"\n\s*20\n([^\n]*)", "\n" + block)]
        if len(xs) != len(ys) or len(xs) < 2:
            continue
        try:
            closed = int(float(group.get("70", "0"))) & 1
        except ValueError:
            closed = 0
        points = list(zip(xs, ys))
        count = len(points)
        edge_count = count if closed else count - 1
        for index in range(edge_count):
            x1, y1 = points[index]
            x2, y2 = points[(index + 1) % count]
            segment = _make_segment(layer, x1, y1, x2, y2)
            if segment:
                segs.append(segment)
    return segs


def _insunits_from_text(dxf_text: str) -> int:
    match = re.search(r"\$INSUNITS\s*\n\s*70\n\s*(-?\d+)", dxf_text)
    if not match:
        return 0
    try:
        return int(match.group(1))
    except ValueError:
        return 0


def _segments_via_ezdxf(dxf_bytes: bytes) -> tuple[list[dict], int]:
    """
    Read model-space lines with ezdxf, including geometry stored in blocks.

    Layer 0 inside a block inherits the insert layer, which is how panel
    outlines are usually drawn.
    """
    import ezdxf
    from ezdxf import recover

    logging.getLogger("ezdxf").setLevel(logging.ERROR)
    doc, _auditor = recover.read(io.BytesIO(dxf_bytes))
    try:
        insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    except (TypeError, ValueError):
        insunits = 0

    def walk(entity, inherited: str | None, depth: int):
        try:
            layer = (entity.dxf.layer or "0").strip() or "0"
        except Exception:
            layer = inherited or "0"
        if layer == "0" and inherited:
            layer = inherited
        if entity.dxftype() == "INSERT" and depth < 5:
            if _is_junk_layer(layer):
                return
            try:
                children = list(entity.virtual_entities())
            except Exception:
                return
            for child in children:
                yield from walk(child, layer, depth + 1)
            return
        yield entity, layer

    segs: list[dict] = []
    for entity in doc.modelspace():
        for child, layer in walk(entity, None, 0):
            kind = child.dxftype()
            try:
                if kind == "LINE":
                    segment = _make_segment(
                        layer,
                        child.dxf.start.x,
                        child.dxf.start.y,
                        child.dxf.end.x,
                        child.dxf.end.y,
                    )
                    if segment:
                        segs.append(segment)
                elif kind == "LWPOLYLINE":
                    points = [(p[0], p[1]) for p in child.get_points("xy")]
                    closed = bool(child.closed)
                    count = len(points)
                    if count < 2:
                        continue
                    edge_count = count if closed else count - 1
                    for index in range(edge_count):
                        x1, y1 = points[index]
                        x2, y2 = points[(index + 1) % count]
                        segment = _make_segment(layer, x1, y1, x2, y2)
                        if segment:
                            segs.append(segment)
                elif kind == "POLYLINE":
                    points = [(v.dxf.location.x, v.dxf.location.y) for v in child.vertices]
                    closed = bool(child.is_closed)
                    count = len(points)
                    if count < 2:
                        continue
                    edge_count = count if closed else count - 1
                    for index in range(edge_count):
                        x1, y1 = points[index]
                        x2, y2 = points[(index + 1) % count]
                        segment = _make_segment(layer, x1, y1, x2, y2)
                        if segment:
                            segs.append(segment)
            except Exception:
                continue
    return segs, insunits


def _select_plan_segments(segs: list[dict]) -> tuple[list[dict], str]:
    """Prefer named wall/panel layers. Fall back to every non-annotation layer."""
    wall = [s for s in segs if _is_wall_layer(s.get("layer") or "")]
    if len(wall) >= 4:
        return wall, "wall layers"
    usable = [s for s in segs if not _is_junk_layer(s.get("layer") or "")]
    if len(usable) >= 4:
        return usable, "drawing lines (no dedicated wall layer)"
    if len(segs) >= 4:
        return segs, "all lines"
    return wall or usable or segs, "wall layers"


def _spatial_regions(segs: list[dict], cell: float = 5000.0) -> list[list[dict]]:
    if not segs:
        return []
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, s in enumerate(segs):
        # Stamp every cell the line crosses. Midpoint-only buckets split a
        # long wall away from the walls that meet its ends.
        length = s["len"] or 1.0
        steps = max(1, int(length / (cell * 0.5)))
        for step in range(steps + 1):
            t = step / steps
            x = s["x1"] + (s["x2"] - s["x1"]) * t
            y = s["y1"] + (s["y2"] - s["y1"]) * t
            buckets[(int(x // cell), int(y // cell))].append(i)
    cells = set(buckets)
    seen: set[tuple[int, int]] = set()
    regions: list[list[dict]] = []
    for c0 in cells:
        if c0 in seen:
            continue
        stack = [c0]
        seen.add(c0)
        members: list[int] = []
        while stack:
            c = stack.pop()
            members.extend(buckets[c])
            cx, cy = c
            for nb in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if nb in cells and nb not in seen:
                    seen.add(nb)
                    stack.append(nb)
        regions.append([segs[i] for i in dict.fromkeys(members)])
    regions.sort(key=len, reverse=True)
    return regions


def _unit_dir(x1: float, y1: float, x2: float, y2: float) -> tuple[float, float, float]:
    length = math.hypot(x2 - x1, y2 - y1) or 1.0
    return (x2 - x1) / length, (y2 - y1) / length, length


def _pair_parallel_faces(
    faces: list[dict],
    min_perp: float,
    max_perp: float,
    min_len: float = MIN_WALL_LEN_MM,
    min_overlap: float = 0.35,
) -> tuple[list[dict], list[dict]]:
    """Pair parallel faces into centerlines. Returns (walls, unused faces)."""
    used: set[int] = set()
    walls: list[dict] = []
    for i, a in enumerate(faces):
        if i in used:
            continue
        aux, auy, alen = _unit_dir(a["x1"], a["y1"], a["x2"], a["y2"])
        candidates = []
        for j, b in enumerate(faces):
            if j <= i or j in used:
                continue
            bux, buy, blen = _unit_dir(b["x1"], b["y1"], b["x2"], b["y2"])
            if abs(aux * buy - auy * bux) > 0.12 or abs(aux * bux + auy * buy) < 0.96:
                continue
            perp = abs((b["mx"] - a["mx"]) * (-auy) + (b["my"] - a["my"]) * aux)
            if perp < min_perp or perp > max_perp:
                continue
            ar = sorted([a["x1"] * aux + a["y1"] * auy, a["x2"] * aux + a["y2"] * auy])
            br = sorted([b["x1"] * aux + b["y1"] * auy, b["x2"] * aux + b["y2"] * auy])
            overlap = max(0.0, min(ar[1], br[1]) - max(ar[0], br[0]))
            if overlap < min(alen, blen) * min_overlap:
                continue
            candidates.append((perp, -overlap, j, ar, br))
        if not candidates:
            continue
        candidates.sort()
        perp, _, j, ar, br = candidates[0]
        used.add(i)
        used.add(j)
        other = faces[j]
        a_len = ar[1] - ar[0]
        b_len = br[1] - br[0]
        horizontal = abs(a["x2"] - a["x1"]) >= abs(a["y2"] - a["y1"])
        # A 45° end makes one face longer. Keep that face's length. When the
        # two faces match, keep the lower one so a run of walls can share it.
        if abs(a_len - b_len) <= 30.0:
            if horizontal:
                use_a = a["my"] <= other["my"]
            else:
                use_a = a["mx"] <= other["mx"]
        else:
            use_a = a_len > b_len
        chosen = a if use_a else other
        span = ar if use_a else br
        if span[1] - span[0] < min_len:
            continue
        cx = (a["mx"] + other["mx"]) / 2
        cy = (a["my"] + other["my"]) / 2
        c_along = cx * aux + cy * auy
        x1 = cx + (span[0] - c_along) * aux
        y1 = cy + (span[0] - c_along) * auy
        x2 = cx + (span[1] - c_along) * aux
        y2 = cy + (span[1] - c_along) * auy
        walls.append(
            {
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
                "len": span[1] - span[0],
                "thick": perp,
                "layer": a.get("layer") or other.get("layer") or "",
                # The plan draws the saved line as one face. Remember which
                # CAD line that face is, instead of the middle of the gap.
                "face_at": chosen["my"] if horizontal else chosen["mx"],
                "face_axis": "H" if horizontal else "V",
            }
        )
    leftovers = [faces[i] for i in range(len(faces)) if i not in used]
    return walls, leftovers


def _axis_of(w: dict) -> str:
    return "H" if abs(w["x2"] - w["x1"]) >= abs(w["y2"] - w["y1"]) else "V"


def _merge_collinear_walls(
    walls: list[dict],
    *,
    gap: float = 300.0,
    perp_tol: float = 60.0,
) -> list[dict]:
    if not walls:
        return []
    items = [dict(w) for w in walls]
    used = [False] * len(items)
    out: list[dict] = []

    for i, a in enumerate(items):
        if used[i]:
            continue
        axis = _axis_of(a)
        group = [a]
        used[i] = True
        changed = True
        while changed:
            changed = False
            if axis == "H":
                gy = sum((g["y1"] + g["y2"]) / 2 for g in group) / len(group)
                glo = min(min(g["x1"], g["x2"]) for g in group)
                ghi = max(max(g["x1"], g["x2"]) for g in group)
            else:
                gx = sum((g["x1"] + g["x2"]) / 2 for g in group) / len(group)
                glo = min(min(g["y1"], g["y2"]) for g in group)
                ghi = max(max(g["y1"], g["y2"]) for g in group)
            for j, b in enumerate(items):
                if used[j] or _axis_of(b) != axis:
                    continue
                # A 75 mm wall that continues into a 150 mm wall is a joint, not one wall.
                if abs(float(b.get("thick") or 100) - float(a.get("thick") or 100)) > 40.0:
                    continue
                if axis == "H":
                    if abs(((b["y1"] + b["y2"]) / 2) - gy) > perp_tol:
                        continue
                    blo, bhi = min(b["x1"], b["x2"]), max(b["x1"], b["x2"])
                else:
                    if abs(((b["x1"] + b["x2"]) / 2) - gx) > perp_tol:
                        continue
                    blo, bhi = min(b["y1"], b["y2"]), max(b["y1"], b["y2"])
                if blo > ghi + gap or bhi < glo - gap:
                    continue
                group.append(b)
                used[j] = True
                changed = True

        thick = sum(float(g.get("thick") or 100) for g in group) / len(group)
        layer = group[0].get("layer") or ""
        # A long run is paired piece by piece. One piece's longer face can be
        # the other piece's shorter face, so the coordinates differ by a
        # thickness. Keep the face that covers the most length.
        face_groups: list[list[float]] = []
        for piece in group:
            if piece.get("face_at") is None or piece.get("face_axis") != axis:
                continue
            coord = float(piece["face_at"])
            placed = False
            for cluster in face_groups:
                if abs(coord - cluster[0]) <= 25.0:
                    count = cluster[2] + 1.0
                    cluster[0] = (cluster[0] * cluster[2] + coord) / count
                    cluster[1] += float(piece.get("len") or 0.0)
                    cluster[2] = count
                    placed = True
                    break
            if not placed:
                face_groups.append([coord, float(piece.get("len") or 0.0), 1.0])
        face_at = None
        if face_groups:
            face_groups.sort(key=lambda cluster: cluster[1], reverse=True)
            face_at = face_groups[0][0]
        if axis == "H":
            y = sum((g["y1"] + g["y2"]) / 2 for g in group) / len(group)
            lo = min(min(g["x1"], g["x2"]) for g in group)
            hi = max(max(g["x1"], g["x2"]) for g in group)
            out.append(
                {
                    "x1": lo,
                    "y1": y,
                    "x2": hi,
                    "y2": y,
                    "len": hi - lo,
                    "thick": thick,
                    "layer": layer,
                    "face_at": face_at,
                    "face_axis": "H" if face_at is not None else None,
                }
            )
        else:
            x = sum((g["x1"] + g["x2"]) / 2 for g in group) / len(group)
            lo = min(min(g["y1"], g["y2"]) for g in group)
            hi = max(max(g["y1"], g["y2"]) for g in group)
            out.append(
                {
                    "x1": x,
                    "y1": lo,
                    "x2": x,
                    "y2": hi,
                    "len": hi - lo,
                    "thick": thick,
                    "layer": layer,
                    "face_at": face_at,
                    "face_axis": "V" if face_at is not None else None,
                }
            )
    return [w for w in out if w["len"] >= MIN_WALL_LEN_MM]


def _snap_thickness(value: float) -> float:
    return float(min(STANDARD_THICKNESSES, key=lambda t: abs(t - value)))


def _bbox(items: list[dict]) -> tuple[float, float, float, float]:
    xs = [c for s in items for c in (s["x1"], s["x2"])]
    ys = [c for s in items for c in (s["y1"], s["y2"])]
    return min(xs), min(ys), max(xs), max(ys)


def _point_segment_distance(px: float, py: float, wall: dict) -> float:
    x1, y1 = float(wall["x1"]), float(wall["y1"])
    x2, y2 = float(wall["x2"]), float(wall["y2"])
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq < 1.0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _drop_loose_spurs(walls: list[dict]) -> list[dict]:
    """Drop a short stroke that leaves a wall and ends in mid air.

    Door leaves on the panel layer are drawn that way: one end on the jamb,
    the other end free. A column square and a channel return meet another
    wall at both ends, so they stay.
    """
    if len(walls) < 2:
        return walls
    kept: list[dict] = []
    dropped = 0
    for index, wall in enumerate(walls):
        length = float(wall.get("len") or 0.0)
        if length >= 1800.0:
            kept.append(wall)
            continue
        touches_longer = False
        free_ends = 0
        for px, py in ((wall["x1"], wall["y1"]), (wall["x2"], wall["y2"])):
            hit_longer = False
            hit_any = False
            for other_index, other in enumerate(walls):
                if other_index == index:
                    continue
                reach = max(float(wall.get("thick") or 100), float(other.get("thick") or 100)) * 0.75 + 40.0
                if _point_segment_distance(px, py, other) > reach:
                    continue
                hit_any = True
                if float(other.get("len") or 0.0) >= length + 400.0:
                    hit_longer = True
            if hit_longer:
                touches_longer = True
            elif not hit_any:
                free_ends += 1
        if touches_longer and free_ends >= 1:
            dropped += 1
            continue
        kept.append(wall)
    if dropped:
        logger.info("DWG import: drop %s loose door spur(s)", dropped)
    return kept


def _drop_outside_spikes(walls: list[dict]) -> list[dict]:
    """Drop long walls that mostly sit outside the rest of the plan (section marks / braces)."""
    if len(walls) < 3:
        return walls
    kept: list[dict] = []
    pad = 1500.0
    for i, w in enumerate(walls):
        others = [o for j, o in enumerate(walls) if j != i]
        if not others or w["len"] < SPIKE_MIN_LEN_MM:
            kept.append(w)
            continue
        x0, y0, x1, y1 = _bbox(others)
        x0 -= pad
        y0 -= pad
        x1 += pad
        y1 += pad
        samples = 24
        inside = 0
        for k in range(samples + 1):
            t = k / samples
            x = w["x1"] + (w["x2"] - w["x1"]) * t
            y = w["y1"] + (w["y2"] - w["y1"]) * t
            if x0 <= x <= x1 and y0 <= y <= y1:
                inside += 1
        if inside / (samples + 1) < SPIKE_MAX_INSIDE_FRAC:
            logger.info(
                "DWG import: drop outside spike %.0f mm on %s",
                w["len"],
                w.get("layer") or "?",
            )
            continue
        kept.append(w)
    return kept


def _walls_from_region(segs: list[dict]) -> list[dict]:
    structural = [
        s for s in segs if (s.get("layer") or "").strip() not in HATCH_TICK_LAYERS
    ]
    # If the drawing only has tick-layer geometry, fall back to it.
    use_segs = structural if structural else segs

    by_layer: dict[str, list[dict]] = defaultdict(list)
    for s in use_segs:
        by_layer[s["layer"]].append(s)

    walls: list[dict] = []
    for layer, faces in by_layer.items():
        layer_thick = _thickness_from_layer(layer) or 100.0
        if _is_single_line_layer(layer):
            for s in faces:
                if s["len"] < MIN_WALL_LEN_MM:
                    continue
                walls.append(
                    {
                        "x1": s["x1"],
                        "y1": s["y1"],
                        "x2": s["x2"],
                        "y2": s["y2"],
                        "len": s["len"],
                        "thick": layer_thick,
                        "layer": layer,
                    }
                )
            continue

        # Prefer long face runs. Skip the short edges that only show panel thickness
        # (a 200 mm panel has 200 mm end caps that must not become walls).
        cap_cut = max(MIN_WALL_LEN_MM, layer_thick * 1.25 + 30.0)
        long_faces = [f for f in faces if f["len"] >= cap_cut]
        use_faces = long_faces if len(long_faces) >= 4 else faces
        mn, mx = _pair_range_for_layer(layer)
        paired, leftover = _pair_parallel_faces(use_faces, mn, mx)
        if not paired and use_faces is not faces:
            paired, leftover = _pair_parallel_faces(faces, mn, mx)
        if not paired:
            paired, leftover = _pair_parallel_faces(use_faces, *DEFAULT_PAIR_RANGE)

        # Double-drawn strokes (15–45 mm) collapse to one centerline.
        stroked, leftover = _pair_parallel_faces(
            leftover, *DOUBLE_STROKE_RANGE, min_len=400
        )
        for w in stroked:
            # Two strokes of one line, not the two faces of a panel.
            w["thick"] = layer_thick
            w.pop("face_at", None)
            w.pop("face_axis", None)

        walls.extend(paired)
        walls.extend(stroked)
        for a in leftover:
            if a["len"] < max(MIN_KEEP_UNPAIRED_MM, cap_cut):
                continue
            walls.append(
                {
                    "x1": a["x1"],
                    "y1": a["y1"],
                    "x2": a["x2"],
                    "y2": a["y2"],
                    "len": a["len"],
                    "thick": layer_thick,
                    "layer": layer,
                }
            )

    merged = _merge_collinear_walls(walls)
    merged = _drop_loose_spurs(merged)
    return _drop_outside_spikes(merged)


def _seat_shared_faces(walls: list[dict]) -> list[dict]:
    """Store the CAD face a run shares, not the middle of each thickness.

    The plan draws the saved line as one face and the second face a full
    thickness away. A 75 mm wall and a 150 mm wall that share one CAD line
    have middles 37 mm apart, so those drawn lines step. Move both onto the
    shared face and remember which side the thickness occupies.
    """
    face_tol = 25.0
    join_gap = 500.0
    count = len(walls)
    parent = list(range(count))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(left: int, right: int) -> None:
        root_left, root_right = find(left), find(right)
        if root_left != root_right:
            parent[root_right] = root_left

    info: list[tuple | None] = []
    for wall in walls:
        dx = abs(float(wall["end_x"]) - float(wall["start_x"]))
        dy = abs(float(wall["end_y"]) - float(wall["start_y"]))
        length = math.hypot(dx, dy)
        thick = float(wall.get("thickness_mm") or 100.0)
        if length < 1200.0 or thick <= 0:
            info.append(None)
            continue
        if dy <= max(20.0, dx * 0.02):
            center = (float(wall["start_y"]) + float(wall["end_y"])) / 2.0
            lo = min(float(wall["start_x"]), float(wall["end_x"]))
            hi = max(float(wall["start_x"]), float(wall["end_x"]))
            info.append(("H", lo, hi, center - thick / 2.0, center + thick / 2.0, center))
        elif dx <= max(20.0, dy * 0.02):
            center = (float(wall["start_x"]) + float(wall["end_x"])) / 2.0
            lo = min(float(wall["start_y"]), float(wall["end_y"]))
            hi = max(float(wall["start_y"]), float(wall["end_y"]))
            info.append(("V", lo, hi, center - thick / 2.0, center + thick / 2.0, center))
        else:
            info.append(None)

    matches: list[tuple[int, int, float]] = []
    for i in range(count):
        first = info[i]
        if not first:
            continue
        for j in range(i + 1, count):
            second = info[j]
            if not second or first[0] != second[0]:
                continue
            gap = max(0.0, max(first[1], second[1]) - min(first[2], second[2]))
            overlap = min(first[2], second[2]) - max(first[1], second[1])
            if gap > join_gap or overlap > 300.0:
                continue
            pairs = []
            for face_a in (first[3], first[4]):
                for face_b in (second[3], second[4]):
                    pairs.append((abs(face_a - face_b), (face_a + face_b) / 2.0))
            pairs.sort()
            if pairs[0][0] > face_tol:
                continue
            for dist, coord in pairs:
                if dist <= face_tol:
                    matches.append((i, j, coord))
            union(i, j)

    groups: dict[int, list[int]] = defaultdict(list)
    for index in range(count):
        if info[index]:
            groups[find(index)].append(index)
    coords_for: dict[int, list[float]] = defaultdict(list)
    for i, _j, coord in matches:
        coords_for[find(i)].append(coord)

    for root, members in groups.items():
        coords = coords_for.get(root) or []
        if not coords:
            continue
        clusters: list[list[float]] = []
        for coord in coords:
            placed = False
            for cluster in clusters:
                if abs(coord - (sum(cluster) / len(cluster))) <= face_tol:
                    cluster.append(coord)
                    placed = True
                    break
            if not placed:
                clusters.append([coord])

        def _score(cluster: list[float]) -> tuple:
            target = sum(cluster) / len(cluster)
            hits = 0
            for index in members:
                faces = (info[index][3], info[index][4])
                if min(abs(face - target) for face in faces) <= face_tol:
                    hits += 1
            return (hits, -target)

        clusters.sort(key=_score, reverse=True)
        target = sum(clusters[0]) / len(clusters[0])
        for index in members:
            meta = info[index]
            if min(abs(face - target) for face in (meta[3], meta[4])) > face_tol:
                continue
            wall = walls[index]
            seated = int(round(target))
            # Horizontal walls run left to right, so side -1 is +Y.
            # Vertical walls run top to bottom, so side -1 is -X.
            if meta[0] == "H":
                wall["start_y"] = wall["end_y"] = seated
                wall["face_side"] = -1 if meta[5] > target else -2
            else:
                wall["start_x"] = wall["end_x"] = seated
                wall["face_side"] = -2 if meta[5] > target else -1
    return walls


def _seat_own_faces(walls: list[dict]) -> list[dict]:
    """Move a paired wall onto the CAD face it was measured from.

    Shared-face runs are already seated. Every other double-line wall is
    still a centerline, and the plan would draw one line down that middle.
    """
    for wall in walls:
        if wall.get("face_side") in (-1, -2):
            continue
        face_at = wall.get("face_at")
        if face_at is None:
            continue
        dx = abs(float(wall["end_x"]) - float(wall["start_x"]))
        dy = abs(float(wall["end_y"]) - float(wall["start_y"]))
        thick = float(wall.get("thickness_mm") or 100.0)
        if dy <= max(20.0, dx * 0.02):
            center = (float(wall["start_y"]) + float(wall["end_y"])) / 2.0
            if abs(thick - 2.0 * abs(float(face_at) - center)) > 40.0:
                continue
            wall["start_y"] = wall["end_y"] = int(round(float(face_at)))
            # Stored face is above the old middle, so the panel hangs below it.
            wall["face_side"] = -2 if float(face_at) > center else -1
        elif dx <= max(20.0, dy * 0.02):
            center = (float(wall["start_x"]) + float(wall["end_x"])) / 2.0
            if abs(thick - 2.0 * abs(float(face_at) - center)) > 40.0:
                continue
            wall["start_x"] = wall["end_x"] = int(round(float(face_at)))
            # Stored face is to the right of the old middle, so the panel hangs left.
            wall["face_side"] = -1 if float(face_at) > center else -2
    return walls


def _seat_corner_thickness(walls: list[dict]) -> list[dict]:
    """Point a single-line wall's thickness into the corner it meets.

    A channel drawn as three lines meets end to end. Keeping each line and
    sending the panel to the inside of that corner draws the channel the
    sheet shows.
    """
    def side_toward(wall: dict, ox: float, oy: float) -> int:
        x1, y1 = float(wall["start_x"]), float(wall["start_y"])
        x2, y2 = float(wall["end_x"]), float(wall["end_y"])
        if abs(x2 - x1) >= abs(y2 - y1):
            return -1 if oy > (y1 + y2) / 2.0 else -2
        return -1 if ox < (x1 + x2) / 2.0 else -2

    for wall in walls:
        if wall.get("face_side") in (-1, -2):
            continue
        votes: list[int] = []
        ends = (
            (float(wall["start_x"]), float(wall["start_y"])),
            (float(wall["end_x"]), float(wall["end_y"])),
        )
        for px, py in ends:
            for other in walls:
                if other is wall:
                    continue
                other_ends = (
                    (float(other["start_x"]), float(other["start_y"])),
                    (float(other["end_x"]), float(other["end_y"])),
                )
                if not any(math.hypot(px - ox, py - oy) <= 80.0 for ox, oy in other_ends):
                    continue
                mx = (float(other["start_x"]) + float(other["end_x"])) / 2.0
                my = (float(other["start_y"]) + float(other["end_y"])) / 2.0
                votes.append(side_toward(wall, mx, my))
        if votes and all(vote == votes[0] for vote in votes):
            wall["face_side"] = votes[0]
    return walls


def _wall_face_lines(wall: dict) -> list[tuple[str, float, float, float]]:
    """The two face lines of a wall: (axis, coordinate, along_lo, along_hi)."""
    thick = float(wall.get("thickness_mm") or 100.0)
    x1, y1 = float(wall["start_x"]), float(wall["start_y"])
    x2, y2 = float(wall["end_x"]), float(wall["end_y"])
    side = wall.get("face_side")
    if abs(x2 - x1) >= abs(y2 - y1):
        y = (y1 + y2) / 2.0
        lo, hi = min(x1, x2), max(x1, x2)
        if side == -1:
            coords = (y, y + thick)
        elif side == -2:
            coords = (y, y - thick)
        else:
            coords = (y - thick / 2.0, y + thick / 2.0)
        return [("H", coord, lo, hi) for coord in coords]
    x = (x1 + x2) / 2.0
    lo, hi = min(y1, y2), max(y1, y2)
    if side == -1:
        coords = (x, x - thick)
    elif side == -2:
        coords = (x, x + thick)
    else:
        coords = (x - thick / 2.0, x + thick / 2.0)
    return [("V", coord, lo, hi) for coord in coords]


def _point_on_face(
    px: float,
    py: float,
    face: tuple[str, float, float, float],
    tol: float = 40.0,
    along_pad: float = 40.0,
) -> bool:
    kind, coord, lo, hi = face
    if kind == "H":
        return abs(py - coord) <= tol and lo - along_pad <= px <= hi + along_pad
    return abs(px - coord) <= tol and lo - along_pad <= py <= hi + along_pad


def _cad_miter_pairs(walls: list[dict], segments: list[dict]) -> set[tuple[int, int]]:
    """
    Pairs joined by a 45° cut line in the CAD.

    United Panel sheets draw that cut as a short diagonal from the outer
    corner to the inner corner, with equal run and rise of about one
    thickness. A wall that simply stops on another face has no such line.
    """
    faces = [_wall_face_lines(wall) for wall in walls]
    miters: set[tuple[int, int]] = set()
    for seg in segments:
        dx = abs(float(seg["x2"]) - float(seg["x1"]))
        dy = abs(float(seg["y2"]) - float(seg["y1"]))
        if dx < 40.0 or dy < 40.0 or dx > 320.0 or dy > 320.0:
            continue
        if abs(dx - dy) > max(12.0, 0.2 * dx):
            continue
        ends = ((float(seg["x1"]), float(seg["y1"])), (float(seg["x2"]), float(seg["y2"])))
        touched: list[set[int]] = []
        for px, py in ends:
            hits = set()
            for index, wall_faces in enumerate(faces):
                thick = float(walls[index].get("thickness_mm") or 100.0)
                # The outer corner sits half a thickness past the saved end.
                along_pad = thick * 0.75 + 30.0
                if any(_point_on_face(px, py, face, along_pad=along_pad) for face in wall_faces):
                    hits.add(index)
            touched.append(hits)
        both = touched[0] & touched[1]
        if len(both) < 2:
            continue
        chosen = sorted(both)
        for i in range(len(chosen)):
            for j in range(i + 1, len(chosen)):
                miters.add((chosen[i], chosen[j]))
    return miters


def _apply_cad_joint_types(
    walls: list[dict],
    segments: list[dict],
    intersections: list[dict],
) -> list[dict]:
    """Use the CAD cut lines. A diagonal means a 45° cut; anything else butts."""
    miters = _cad_miter_pairs(walls, segments)
    for joint in intersections:
        i = joint.get("wall_1_index")
        j = joint.get("wall_2_index")
        if not isinstance(i, int) or not isinstance(j, int):
            continue
        if i < 0 or j < 0 or i >= len(walls) or j >= len(walls):
            continue
        a, b = walls[i], walls[j]
        same_way = abs(float(a["end_x"]) - float(a["start_x"])) >= abs(float(a["end_y"]) - float(a["start_y"]))
        same_way = same_way == (
            abs(float(b["end_x"]) - float(b["start_x"])) >= abs(float(b["end_y"]) - float(b["start_y"]))
        )
        if same_way:
            joint["joining_method"] = "butt_in"
            continue
        pair = (i, j) if i < j else (j, i)
        joint["joining_method"] = "45_cut" if pair in miters else "butt_in"
        joint["deduct_joining_thickness"] = False
    return intersections


def _normalize_walls(walls: list[dict]) -> tuple[list[dict], dict[str, float]]:
    if not walls:
        return [], {"min_x": 0, "min_y": 0, "max_x": 0, "max_y": 0}

    xs = [c for w in walls for c in (w["x1"], w["x2"])]
    ys = [c for w in walls for c in (w["y1"], w["y2"])]
    min_x, min_y = min(xs), min(ys)
    ox, oy = min_x - ORIGIN_MARGIN_MM, min_y - ORIGIN_MARGIN_MM

    out = []
    for w in walls:
        x1, y1 = w["x1"] - ox, w["y1"] - oy
        x2, y2 = w["x2"] - ox, w["y2"] - oy
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 1.0:
            continue
        # Straighten walls that are already axis-aligned. Leave real diagonals.
        tol = max(20.0, length * 0.03)
        if abs(dy) <= tol and abs(dx) >= abs(dy):
            y = (y1 + y2) / 2.0
            y1 = y2 = y
        elif abs(dx) <= tol and abs(dy) > abs(dx):
            x = (x1 + x2) / 2.0
            x1 = x2 = x
        length = math.hypot(x2 - x1, y2 - y1)
        if length < MIN_WALL_LEN_MM:
            continue
        layer = w.get("layer") or ""
        face_at = w.get("face_at")
        face_axis = w.get("face_axis")
        if face_at is not None and face_axis == "H":
            face_at = float(face_at) - oy
        elif face_at is not None and face_axis == "V":
            face_at = float(face_at) - ox
        else:
            face_at = None
        out.append(
            {
                "start_x": round(x1),
                "start_y": round(y1),
                "end_x": round(x2),
                "end_y": round(y2),
                "length_mm": round(length),
                "source_length_mm": round(w["len"]),
                "thickness_mm": _snap_thickness(float(w.get("thick") or 100)),
                "height": _height_from_layer(layer),
                "layer": layer,
                "face_at": face_at,
            }
        )

    max_x = max(max(w["start_x"], w["end_x"]) for w in out)
    max_y = max(max(w["start_y"], w["end_y"]) for w in out)
    return out, {
        "min_x": ORIGIN_MARGIN_MM,
        "min_y": ORIGIN_MARGIN_MM,
        "max_x": float(max_x),
        "max_y": float(max_y),
        "origin_shift_x": ox,
        "origin_shift_y": oy,
    }


def _mode_thickness(walls: list[dict], default: float = 100.0) -> float:
    if not walls:
        return default
    counts = Counter(int(w.get("thickness_mm") or default) for w in walls)
    return float(counts.most_common(1)[0][0])


def _scale_segments(segs: list[dict], scale: float) -> list[dict]:
    if abs(scale - 1.0) < 1e-9:
        return segs
    scaled = []
    for src in segs:
        segment = _make_segment(
            src["layer"],
            src["x1"] * scale,
            src["y1"] * scale,
            src["x2"] * scale,
            src["y2"] * scale,
        )
        if segment:
            scaled.append(segment)
    return scaled


def _load_drawing_segments(dxf_bytes: bytes) -> tuple[list[dict], int, str]:
    """Return (segments, insunits, reader name). ezdxf first, text parser fallback."""
    try:
        segs, insunits = _segments_via_ezdxf(dxf_bytes)
        if segs:
            return segs, insunits, "ezdxf"
    except Exception as exc:
        logger.info("DXF ezdxf reader failed (%s); using text parser.", exc)

    try:
        text = dxf_bytes.decode("utf-8")
    except UnicodeDecodeError:
        text = dxf_bytes.decode("latin-1", errors="replace")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return _parse_wall_segments(text), _insunits_from_text(text), "text"


def _segments_as_centerlines(segs: list[dict]) -> list[dict]:
    """Use each line as a wall when face-pairing finds nothing."""
    walls = []
    for segment in segs:
        if segment["len"] < MIN_WALL_LEN_MM:
            continue
        layer = segment.get("layer") or ""
        walls.append(
            {
                "x1": segment["x1"],
                "y1": segment["y1"],
                "x2": segment["x2"],
                "y2": segment["y2"],
                "len": segment["len"],
                "thick": _thickness_from_layer(layer) or 100.0,
                "layer": layer,
            }
        )
    if not walls:
        return []
    return _drop_outside_spikes(_merge_collinear_walls(walls))


def find_dwgread() -> Path | None:
    """Locate dwgread: env DWGREAD, PATH, or tools/libredwg next to the repo."""
    env = (os.environ.get("DWGREAD") or "").strip()
    if env:
        p = Path(env)
        if p.is_file():
            return p
    which = shutil.which("dwgread") or shutil.which("dwgread.exe")
    if which:
        return Path(which)
    for name in ("dwgread.exe", "dwgread"):
        bundled = _repo_root() / "tools" / "libredwg" / name
        if bundled.is_file():
            return bundled
    return None


def _handle_id(value) -> int | None:
    if isinstance(value, list) and value and isinstance(value[-1], int):
        return value[-1]
    return None


def _handle_refs(value) -> list:
    if not isinstance(value, list) or not value:
        return []
    if isinstance(value[0], list):
        return value
    return [value]


_MTEXT_CTRL = re.compile(r"\\[A-Za-z][^;\\]*;|\\[PpLlOo~]|[{}]")
_EXT_HT_RE = re.compile(r"EXT\.?\s*H[TN]\.?\s*(\d{3,6})\s*mm", re.IGNORECASE)
_DIM_LAYER_RE = re.compile(r"dims?", re.IGNORECASE)
# A dimension line this long, with a parallel face one panel away, is a wall.
_BURIED_WALL_MIN_MM = 8000.0


def _plain_cad_text(raw: str) -> str:
    text = (raw or "").replace("%%D", "°").replace("%%d", "°").replace("%%P", "±")
    text = text.replace("\\P", "\n")
    text = _MTEXT_CTRL.sub("", text)
    lines = [re.sub(r"\s+", " ", line).strip(" -") for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _xf_insert(ins_pt, scale, rotation, base) -> tuple[float, float, float, float, float, float]:
    """Map block-local point to parent space: rotate(scale(p - base)) + insert."""
    sx = float(scale[0] if scale else 1.0)
    sy = float(scale[1] if scale and len(scale) > 1 else sx)
    rot = float(rotation or 0.0)
    ca, sa = math.cos(rot), math.sin(rot)
    m11, m12 = ca * sx, -sa * sy
    m21, m22 = sa * sx, ca * sy
    bx = float(base[0] if base else 0.0)
    by = float(base[1] if base else 0.0)
    ox = m11 * bx + m12 * by
    oy = m21 * bx + m22 * by
    ix = float(ins_pt[0] if ins_pt else 0.0)
    iy = float(ins_pt[1] if ins_pt else 0.0)
    return (m11, m12, m21, m22, ix - ox, iy - oy)


def _xf_compose(parent, child):
    a, b, c, d, tx, ty = child
    A, B, C, D, TX, TY = parent
    return (
        A * a + B * c,
        A * b + B * d,
        C * a + D * c,
        C * b + D * d,
        A * tx + B * ty + TX,
        C * tx + D * ty + TY,
    )


def _xf_apply(x: float, y: float, xf) -> tuple[float, float]:
    m11, m12, m21, m22, tx, ty = xf
    return m11 * x + m12 * y + tx, m21 * x + m22 * y + ty


def _dwg_to_libredwg_json(dwg_bytes: bytes) -> dict:
    """
    Read a DWG with LibreDWG dwgread JSON.

    dwg2dxf drops block geometry on some AutoCAD 2018 files (empty ENTITIES).
    The JSON dump still has the lines, inserts, and room labels.
    """
    dwgread = find_dwgread()
    if dwgread is None:
        raise RuntimeError(
            "DWG reader not found. Place dwgread.exe at tools/libredwg/dwgread.exe "
            "or set DWGREAD to the executable path."
        )
    with tempfile.TemporaryDirectory(prefix="up_dwgjson_") as tmp:
        tmp_path = Path(tmp)
        dwg_path = tmp_path / "input.dwg"
        json_path = tmp_path / "input.json"
        dwg_path.write_bytes(dwg_bytes)
        try:
            proc = subprocess.run(
                [str(dwgread), "-O", "JSON", "-o", str(json_path), str(dwg_path)],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(tmp_path),
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("DWG read timed out.") from exc
        except OSError as exc:
            raise RuntimeError(f"Failed to run dwgread: {exc}") from exc
        if not json_path.is_file() or json_path.stat().st_size < 64:
            err = (proc.stderr or proc.stdout or "").strip()[:500]
            raise RuntimeError(f"DWG read failed (exit {proc.returncode}). {err}")
        return json.loads(json_path.read_text(encoding="utf-8", errors="replace"))


def _segments_from_libredwg_doc(doc: dict) -> tuple[list[dict], int, list[dict]]:
    """Explode model space. Returns (segs, insunits, labels)."""
    objs = doc.get("OBJECTS") or []
    by_handle: dict[int, dict] = {}
    layers: dict[int, str] = {}
    for obj in objs:
        hid = _handle_id(obj.get("handle"))
        if hid is not None:
            by_handle[hid] = obj
        if obj.get("object") == "LAYER":
            lid = _handle_id(obj.get("handle"))
            if lid is not None:
                layers[lid] = (obj.get("name") or "0").strip() or "0"

    def layer_of(entity, inherited: str | None) -> str:
        lid = _handle_id(entity.get("layer"))
        name = layers.get(lid, "0") if lid is not None else "0"
        if name == "0" and inherited:
            return inherited
        return name

    identity = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    segs: list[dict] = []
    labels: list[dict] = []

    def walk(block: dict, xf, inherited: str | None, depth: int):
        if depth > 6:
            return
        for ref in _handle_refs(block.get("entities")):
            entity = by_handle.get(_handle_id(ref) or -1)
            if not entity or entity.get("invisible"):
                continue
            kind = entity.get("entity")
            layer = layer_of(entity, inherited)
            if kind == "INSERT":
                child = by_handle.get(_handle_id(entity.get("block_header")) or -1)
                if not child or child.get("object") != "BLOCK_HEADER":
                    continue
                child_xf = _xf_compose(
                    xf,
                    _xf_insert(
                        entity.get("ins_pt"),
                        entity.get("scale"),
                        entity.get("rotation"),
                        child.get("base_pt"),
                    ),
                )
                walk(child, child_xf, layer, depth + 1)
                continue
            if kind == "LINE":
                start, end = entity.get("start"), entity.get("end")
                if not start or not end:
                    continue
                x1, y1 = _xf_apply(float(start[0]), float(start[1]), xf)
                x2, y2 = _xf_apply(float(end[0]), float(end[1]), xf)
                segment = _make_segment(layer, x1, y1, x2, y2)
                if segment:
                    segs.append(segment)
                continue
            if kind == "LWPOLYLINE":
                points = entity.get("points") or []
                if len(points) < 2:
                    continue
                bulges = entity.get("bulges") or []
                closed = int(entity.get("flag") or 0) & 1
                count = len(points)
                edge_count = count if closed else count - 1
                for index in range(edge_count):
                    bulge = float(bulges[index]) if index < len(bulges) else 0.0
                    if abs(bulge) > 0.05:
                        continue
                    p1, p2 = points[index], points[(index + 1) % count]
                    x1, y1 = _xf_apply(float(p1[0]), float(p1[1]), xf)
                    x2, y2 = _xf_apply(float(p2[0]), float(p2[1]), xf)
                    segment = _make_segment(layer, x1, y1, x2, y2)
                    if segment:
                        segs.append(segment)
                continue
            if kind in ("TEXT", "MTEXT"):
                raw = entity.get("text") or entity.get("text_value") or ""
                plain = _plain_cad_text(str(raw))
                match = _EXT_HT_RE.search(plain)
                if not match:
                    continue
                ins = entity.get("ins_pt") or entity.get("text_midpt")
                if not ins:
                    continue
                ix, iy = float(ins[0]), float(ins[1])
                # MTEXT attachment 1 is top-left. The room name sits in the
                # middle of the text box, not on the insert point.
                try:
                    att = int(entity.get("attachment") or 5)
                except (TypeError, ValueError):
                    att = 5
                box_w = float(entity.get("extents_width") or 0.0)
                box_h = float(entity.get("extents_height") or 0.0)
                if box_w > 0 and box_h > 0 and kind == "MTEXT":
                    col = (att - 1) % 3
                    row = (att - 1) // 3
                    ix += (0.5 - col) * box_w
                    iy += (row - 0.5) * box_h
                x, y = _xf_apply(ix, iy, xf)
                name = plain.split("\n", 1)[0].strip()[:80] or "Room"
                labels.append(
                    {
                        "x": x,
                        "y": y,
                        "name": name,
                        "height": float(match.group(1)),
                    }
                )

    model = next(
        (
            obj
            for obj in objs
            if obj.get("object") == "BLOCK_HEADER" and obj.get("name") == "*Model_Space"
        ),
        None,
    )
    if model is not None:
        walk(model, identity, None, 0)
    try:
        insunits = int((doc.get("HEADER") or {}).get("INSUNITS") or 0)
    except (TypeError, ValueError):
        insunits = 0
    return segs, insunits, labels


def _segments_from_dwg_bytes(dwg_bytes: bytes) -> tuple[list[dict], int, list[dict]]:
    return _segments_from_libredwg_doc(_dwg_to_libredwg_json(dwg_bytes))


def _promote_buried_wall_faces(segs: list[dict]) -> list[dict]:
    """
    Some sheets draw the room itself on a layer named Dim.

    A run of 8 m or more with a parallel face 100–200 mm away is a panel wall.
    Dimension lines and the small wall-type bubbles have no such partner, so
    they stay off the plan.
    """
    long_dim: list[tuple[int, dict]] = []
    for index, seg in enumerate(segs):
        layer = (seg.get("layer") or "").strip()
        if not _DIM_LAYER_RE.fullmatch(layer):
            continue
        if seg["len"] < _BURIED_WALL_MIN_MM:
            continue
        long_dim.append((index, seg))
    if len(long_dim) < 2:
        return segs

    gap_for: dict[int, float] = {}
    for a in range(len(long_dim)):
        index_a, seg_a = long_dim[a]
        aux, auy, alen = _unit_dir(seg_a["x1"], seg_a["y1"], seg_a["x2"], seg_a["y2"])
        ar = sorted(
            (
                seg_a["x1"] * aux + seg_a["y1"] * auy,
                seg_a["x2"] * aux + seg_a["y2"] * auy,
            )
        )
        for b in range(a + 1, len(long_dim)):
            index_b, seg_b = long_dim[b]
            bux, buy, blen = _unit_dir(seg_b["x1"], seg_b["y1"], seg_b["x2"], seg_b["y2"])
            if abs(aux * buy - auy * bux) > 0.08 or abs(aux * bux + auy * buy) < 0.98:
                continue
            perp = abs((seg_b["mx"] - seg_a["mx"]) * (-auy) + (seg_b["my"] - seg_a["my"]) * aux)
            if perp < 100.0 or perp > 200.0:
                continue
            br = sorted(
                (
                    seg_b["x1"] * aux + seg_b["y1"] * auy,
                    seg_b["x2"] * aux + seg_b["y2"] * auy,
                )
            )
            overlap = max(0.0, min(ar[1], br[1]) - max(ar[0], br[0]))
            if overlap < min(alen, blen) * 0.5:
                continue
            gap_for[index_a] = perp
            gap_for[index_b] = perp
    if not gap_for:
        return segs

    out = list(segs)
    for index, gap in gap_for.items():
        copied = dict(out[index])
        copied["layer"] = f"PIR {int(_snap_thickness(gap))}mm"
        out[index] = copied
    logger.info("DWG import: read %s dimension-layer lines as panel walls", len(gap_for))
    return out


def _mirror_y_for_canvas(segs: list[dict], labels: list[dict]) -> list[dict]:
    """
    AutoCAD +Y is up. This plan canvas draws +Y downward, so a raw DWG
    appears upside down. Mirror Y so the sheet matches the CAD view.
    """
    ys = [c for seg in segs for c in (seg["y1"], seg["y2"])]
    if not ys:
        return segs
    low, high = min(ys), max(ys)

    def flip(y: float) -> float:
        return (low + high) - y

    mirrored = []
    for seg in segs:
        y1, y2 = flip(seg["y1"]), flip(seg["y2"])
        copied = dict(seg)
        copied["y1"] = y1
        copied["y2"] = y2
        copied["my"] = (y1 + y2) / 2.0
        mirrored.append(copied)
    for label in labels:
        label["y"] = flip(float(label["y"]))
    return mirrored


def _axis_kind(wall: dict) -> str | None:
    dx = abs(float(wall["end_x"]) - float(wall["start_x"]))
    dy = abs(float(wall["end_y"]) - float(wall["start_y"]))
    if max(dx, dy) < 1.0:
        return None
    if dy <= max(20.0, dx * 0.02):
        return "H"
    if dx <= max(20.0, dy * 0.02):
        return "V"
    return None


def _stored_face_coords(wall: dict, kind: str) -> tuple[float, ...]:
    """Perpendicular coordinates of the faces the plan will draw."""
    thick = float(wall.get("thickness_mm") or 100.0)
    side = wall.get("face_side")
    if kind == "H":
        base = (float(wall["start_y"]) + float(wall["end_y"])) / 2.0
        if side == -1:
            return (base, base + thick)
        if side == -2:
            return (base, base - thick)
        return (base,)
    base = (float(wall["start_x"]) + float(wall["end_x"])) / 2.0
    if side == -1:
        return (base, base - thick)
    if side == -2:
        return (base, base + thick)
    return (base,)


def _close_axis_joints(walls: list[dict], pad: float = 40.0) -> list[dict]:
    """
    Extend or trim axis-aligned wall ends onto the crossing wall's face.

    A mitered corner already ends on the outer face. Leave that end there.
    An end that stops a panel short of the face it meets is moved onto that
    face, not onto the middle of the crossing wall.
    """
    if len(walls) < 2:
        return walls
    work = []
    for wall in walls:
        item = dict(wall)
        item["start_x"] = float(wall["start_x"])
        item["start_y"] = float(wall["start_y"])
        item["end_x"] = float(wall["end_x"])
        item["end_y"] = float(wall["end_y"])
        work.append(item)

    def straighten(wall: dict, kind: str):
        if kind == "H":
            y = (wall["start_y"] + wall["end_y"]) / 2.0
            wall["start_y"] = wall["end_y"] = y
        else:
            x = (wall["start_x"] + wall["end_x"]) / 2.0
            wall["start_x"] = wall["end_x"] = x

    for _ in range(4):
        kinds = [_axis_kind(w) for w in work]
        for wall, kind in zip(work, kinds):
            if kind:
                straighten(wall, kind)
        for index, wall in enumerate(work):
            kind = kinds[index]
            if not kind:
                continue
            # Column squares are short. Leave them so they are not stretched onto a wall.
            if math.hypot(wall["end_x"] - wall["start_x"], wall["end_y"] - wall["start_y"]) < 1200.0:
                continue
            thick = float(wall.get("thickness_mm") or 100.0)
            for which in ("start", "end"):
                px = wall["start_x"] if which == "start" else wall["end_x"]
                py = wall["start_y"] if which == "start" else wall["end_y"]
                if _endpoint_already_joined(px, py, kind, work, kinds, index):
                    continue
                best = None
                for other_index, other in enumerate(work):
                    other_kind = kinds[other_index]
                    if other_index == index or other_kind is None or other_kind == kind:
                        continue
                    other_thick = float(other.get("thickness_mm") or 100.0)
                    # An end can stop one panel short of the face it should meet.
                    tol = max(thick, other_thick) + pad
                    faces = _stored_face_coords(other, other_kind)
                    if kind == "H":
                        target = min(faces, key=lambda face: abs(face - px))
                        delta = target - px
                        lo, hi = sorted((other["start_y"], other["end_y"]))
                        if py < lo - tol or py > hi + tol:
                            continue
                    else:
                        target = min(faces, key=lambda face: abs(face - py))
                        delta = target - py
                        lo, hi = sorted((other["start_x"], other["end_x"]))
                        if px < lo - tol or px > hi + tol:
                            continue
                    if abs(delta) < 8.0 or abs(delta) > tol:
                        continue
                    if best is None or abs(delta) < abs(best):
                        best = delta
                if best is None:
                    continue
                if which == "start":
                    if kind == "H":
                        wall["start_x"] += best
                    else:
                        wall["start_y"] += best
                elif kind == "H":
                    wall["end_x"] += best
                else:
                    wall["end_y"] += best

    out = []
    for wall in work:
        kind = _axis_kind(wall)
        if kind:
            straighten(wall, kind)
        length = math.hypot(wall["end_x"] - wall["start_x"], wall["end_y"] - wall["start_y"])
        if length < MIN_WALL_LEN_MM:
            continue
        wall["start_x"] = round(wall["start_x"])
        wall["start_y"] = round(wall["start_y"])
        wall["end_x"] = round(wall["end_x"])
        wall["end_y"] = round(wall["end_y"])
        wall["length_mm"] = round(length)
        out.append(wall)
    return out


def _endpoint_already_joined(px, py, kind, work, kinds, index) -> bool:
    """True when this end already lies on a crossing wall. Leave it there."""
    for other_index, other in enumerate(work):
        other_kind = kinds[other_index]
        if other_index == index or other_kind in (None, kind):
            continue
        if kind == "H":
            if min(abs(face - px) for face in _stored_face_coords(other, other_kind)) > 8.0:
                continue
            lo, hi = sorted((other["start_y"], other["end_y"]))
            if lo - 8.0 <= py <= hi + 8.0:
                return True
        else:
            if min(abs(face - py) for face in _stored_face_coords(other, other_kind)) > 8.0:
                continue
            lo, hi = sorted((other["start_x"], other["end_x"]))
            if lo - 8.0 <= px <= hi + 8.0:
                return True
    return False


def _rooms_from_labels(
    walls: list[dict],
    labels: list[dict],
    shift_x: float,
    shift_y: float,
) -> list[dict]:
    """
    Set each wall's height from the nearest EXT. HT. note.

    Cast left, right, up, and down from the note to the nearest wall. A wall
    inside several of those rectangles takes the note closest to it.
    """
    from .pdf_plan_import import _walls_touching_poly

    long_walls = [w for w in walls if float(w.get("length_mm") or 0) >= 1200.0]
    found: list[dict] = []
    seen: set[tuple] = set()
    for label in labels:
        x = float(label["x"]) - shift_x
        y = float(label["y"]) - shift_y
        left = right = down = up = None
        for wall in long_walls:
            x1, y1 = float(wall["start_x"]), float(wall["start_y"])
            x2, y2 = float(wall["end_x"]), float(wall["end_y"])
            if abs(y2 - y1) <= abs(x2 - x1):
                wy = (y1 + y2) / 2.0
                xa, xb = sorted((x1, x2))
                if x < xa - 80 or x > xb + 80:
                    continue
                if wy >= y and (up is None or wy < up):
                    up = wy
                if wy <= y and (down is None or wy > down):
                    down = wy
            else:
                wx = (x1 + x2) / 2.0
                ya, yb = sorted((y1, y2))
                if y < ya - 80 or y > yb + 80:
                    continue
                if wx >= x and (right is None or wx < right):
                    right = wx
                if wx <= x and (left is None or wx > left):
                    left = wx
        if None in (left, right, down, up):
            continue
        if right - left < 500 or up - down < 500:
            continue
        # A ray that travels farther than a real room missed the dividing wall.
        if max(x - left, right - x, y - down, up - y) > 56000:
            continue
        height = float(label.get("height") or 2500.0)
        key = tuple(round(v / 250.0) * 250 for v in (left, down, right, up, height))
        if key in seen:
            continue
        seen.add(key)
        found.append(
            {
                "height": height,
                "x": x,
                "y": y,
                "poly": [
                    {"x": round(left, 1), "y": round(down, 1)},
                    {"x": round(right, 1), "y": round(down, 1)},
                    {"x": round(right, 1), "y": round(up, 1)},
                    {"x": round(left, 1), "y": round(up, 1)},
                ],
            }
        )

    for room in found:
        room["walls"] = set(_walls_touching_poly(walls, room["poly"], tol=160))
    for index, wall in enumerate(walls):
        mx = (float(wall["start_x"]) + float(wall["end_x"])) / 2.0
        my = (float(wall["start_y"]) + float(wall["end_y"])) / 2.0
        best = None
        best_dist = None
        for room in found:
            if index not in room["walls"]:
                continue
            dist = math.hypot(mx - room["x"], my - room["y"])
            if best_dist is None or dist < best_dist:
                best = room
                best_dist = dist
        if best is None:
            continue
        current = float(wall.get("height") or 0.0)
        if best["height"] > current:
            wall["height"] = best["height"]
    return []


def _plan_from_segments(
    raw_segs: list[dict],
    insunits: int,
    reader: str,
    region_index: int,
    labels: list[dict] | None = None,
) -> dict[str, Any]:
    """Build the import preview from drawing-unit segments."""
    labels = list(labels or [])
    probe, source_kind = _select_plan_segments(raw_segs)
    scale = 1.0
    if probe:
        xs = [c for s in probe for c in (s["x1"], s["x2"])]
        ys = [c for s in probe for c in (s["y1"], s["y2"])]
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        scale = _unit_scale(span, insunits)
    if scale != 1.0:
        raw_segs = _scale_segments(raw_segs, scale)
        for label in labels:
            label["x"] = float(label["x"]) * scale
            label["y"] = float(label["y"]) * scale
    raw_segs = _promote_buried_wall_faces(raw_segs)
    raw_segs = _mirror_y_for_canvas(raw_segs, labels)
    segs, source_kind = _select_plan_segments(raw_segs)
    segs = [s for s in segs if s["len"] >= MIN_FACE_LEN_MM]
    if not segs:
        raise ValueError(
            "No wall lines found in this DWG/DXF. "
            "Put the panel walls on a layer such as WALL, PIR PANEL, or PARTITION."
        )

    regions = _spatial_regions(segs)
    if not regions:
        raise ValueError("Could not cluster wall geometry into a plan region.")

    built: list[tuple[list[dict], list[dict], dict]] = []
    for reg in regions:
        walls = _walls_from_region(reg)
        if not walls:
            walls = _segments_as_centerlines(reg)
        xs = [c for s in reg for c in (s["x1"], s["x2"])]
        ys = [c for s in reg for c in (s["y1"], s["y2"])]
        summary = {
            "segment_count": len(reg),
            "span_x": round(max(xs) - min(xs)),
            "span_y": round(max(ys) - min(ys)),
            "wall_count": len(walls),
            "layers": dict(Counter(s["layer"] for s in reg)),
        }
        built.append((reg, walls, summary))

    def _region_rank(item) -> tuple:
        walls = item[1]
        summary = item[2]
        count = summary["wall_count"]
        length = sum(w["len"] for w in walls)
        minor = min(summary["span_x"], summary["span_y"])
        major = max(summary["span_x"], summary["span_y"])
        # A floor plan has walls in both directions. A lone 80m line does not.
        plan_like = count >= 4 and minor >= 2000 and major >= 3000
        return (1 if plan_like else 0, count, length)

    # Rank the building plan above elevations, title blocks, and single long lines.
    built.sort(key=_region_rank, reverse=True)
    regions = [item[0] for item in built]
    region_walls = [item[1] for item in built]
    region_summaries = [
        {**item[2], "index": index} for index, item in enumerate(built)
    ]

    idx = max(0, min(int(region_index), len(regions) - 1))
    raw_walls = region_walls[idx]
    if not raw_walls:
        raw_walls = _segments_as_centerlines(regions[idx])
    if not raw_walls:
        raise ValueError(
            "The file has lines, but none of them are long enough to draw as walls."
        )

    xs = [c for w in raw_walls for c in (w["x1"], w["x2"])]
    ys = [c for w in raw_walls for c in (w["y1"], w["y2"])]
    ox = min(xs) - ORIGIN_MARGIN_MM
    oy = min(ys) - ORIGIN_MARGIN_MM
    shifted_faces = []
    for seg in raw_segs:
        copied = dict(seg)
        copied["x1"] = seg["x1"] - ox
        copied["y1"] = seg["y1"] - oy
        copied["x2"] = seg["x2"] - ox
        copied["y2"] = seg["y2"] - oy
        shifted_faces.append(copied)

    walls, _bounds = _normalize_walls(raw_walls)
    walls = _seat_shared_faces(walls)
    walls = _seat_own_faces(walls)
    walls = _close_axis_joints(walls)
    walls = _seat_corner_thickness(walls)
    if not walls:
        raise ValueError(
            "The file has lines, but none of them are long enough to draw as walls."
        )
    # EXT. HT. notes set the surrounding walls. Rooms are not created.
    _rooms_from_labels(walls, labels, ox, oy)
    for wall in walls:
        if not wall.get("height"):
            wall["height"] = 2500.0
    height_mm = max(float(w["height"]) for w in walls)
    thickness = _mode_thickness(walls)

    from .pdf_plan_import import _infer_intersections

    try:
        intersections = _infer_intersections(walls, join_tol_mm=120)
        intersections = _apply_cad_joint_types(walls, shifted_faces, intersections)
    except Exception:
        logger.exception("DWG import: intersection inference failed")
        intersections = []
    rooms: list[dict] = []
    labeled_heights = [float(w["height"]) for w in walls if w.get("height")]
    if labeled_heights:
        height_mm = max(labeled_heights)
    max_x = max(max(w["start_x"], w["end_x"]) for w in walls)
    max_y = max(max(w["start_y"], w["end_y"]) for w in walls)
    notes = [
        f"Walls read from the DWG/DXF ({source_kind}, {reader}) and drawn as centerlines.",
        f"Using plan region {idx} of {len(regions)} "
        f"({region_summaries[idx]['span_x']}×{region_summaries[idx]['span_y']} mm, "
        f"{len(walls)} walls).",
    ]
    if len(regions) > 1:
        notes.append(
            "Multiple plan clusters detected — pass region_index to import a different building."
        )
    notes.append("Rooms are not created on import. Add them in the project.")

    return {
        "dialect": "ups_dwg",
        "cluster": f"region_{idx}",
        "page_index": 0,
        "page_count": 1,
        "scale_mm_per_pt": 1.0,
        "overall_width_mm": round(max_x),
        "height_mm": height_mm,
        "thickness_mm": thickness,
        "walls": walls,
        "doors": [],
        "rooms": rooms,
        "intersections": intersections,
        "panel_hints": [],
        "dimensions": {"wall": [], "panel": []},
        "regions": region_summaries,
        "region_index": idx,
        "layer_counts": dict(Counter(s["layer"] for s in regions[idx])),
        "notes": notes,
        "project_meta": {
            "width": float(max_x or 1000),
            "length": float(max_y or 1000),
            "height": height_mm,
            "wall_thickness": thickness,
            "job_no": None,
        },
    }


def extract_plan_from_dxf_bytes(
    dxf_bytes: bytes,
    *,
    region_index: int = 0,
) -> dict[str, Any]:
    """Extract editable wall plan preview from DXF bytes."""
    raw_segs, insunits, reader = _load_drawing_segments(dxf_bytes)
    return _plan_from_segments(raw_segs, insunits, reader, region_index)


def extract_plan_from_cad_bytes(
    data: bytes,
    *,
    filename: str = "",
    region_index: int = 0,
) -> dict[str, Any]:
    """
    Entry point for .dwg / .dxf uploads.
    DXF is parsed directly. DWG is converted to DXF, and when that conversion
    drops the geometry (some AutoCAD 2018 files), the lines are read from
    LibreDWG's JSON dump instead.
    """
    name = (filename or "").lower()
    head = data[:64].lstrip().lower()
    looks_dxf = head.startswith(b"0") or b"section" in head or b"autocad" in head
    if name.endswith(".dxf") or (not name.endswith(".dwg") and looks_dxf):
        return extract_plan_from_dxf_bytes(data, region_index=region_index)

    segs: list[dict] = []
    insunits = 0
    reader = "dxf"
    labels: list[dict] = []
    try:
        dxf_bytes = convert_dwg_to_dxf(data)
        segs, insunits, reader = _load_drawing_segments(dxf_bytes)
    except Exception as exc:
        logger.info("DWG DXF conversion unusable (%s); reading with dwgread.", exc)
        segs = []
    if len(segs) < 4:
        segs, insunits, labels = _segments_from_dwg_bytes(data)
        reader = "libredwg-json"
    return _plan_from_segments(segs, insunits, reader, region_index, labels)


def extract_plan_from_upload_bytes(
    data: bytes,
    *,
    filename: str = "",
    page_index: int = 0,
    region_index: int = 0,
) -> dict[str, Any]:
    """Read a DWG or DXF upload. PDF is not accepted."""
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        raise ValueError("PDF import is not supported. Use a DWG or DXF file.")
    if name.endswith((".dwg", ".dxf")):
        return extract_plan_from_cad_bytes(
            data, filename=name, region_index=region_index
        )
    raise ValueError("Unsupported file type. Use DWG or DXF.")
