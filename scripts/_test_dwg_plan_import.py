"""Smoke test for DWG/DXF plan import, including a synthetic AutoCAD DXF."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.dwg_plan_import import extract_plan_from_cad_bytes, extract_plan_from_dxf_bytes


def _line(layer: str, x1, y1, x2, y2) -> str:
    # Group 62 value 0 used to split the entity and drop the wall.
    return (
        f"0\nLINE\n8\n{layer}\n62\n     0\n"
        f"10\n{x1}\n20\n{y1}\n11\n{x2}\n21\n{y2}\n"
    )


def synthetic_dxf() -> bytes:
    """100mm double-line rectangle, 10m x 6m, plus a dimension line to ignore."""
    parts = ["0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n", "0\nSECTION\n2\nENTITIES\n"]
    outer = [(0, 0, 10000, 0), (10000, 0, 10000, 6000), (10000, 6000, 0, 6000), (0, 6000, 0, 0)]
    inner = [(0, 100, 10000, 100), (9900, 0, 9900, 6000), (10000, 5900, 0, 5900), (100, 0, 100, 6000)]
    for x1, y1, x2, y2 in outer + inner:
        parts.append(_line("AC-PIR100mm", x1, y1, x2, y2))
    parts.append(_line("DIM", 0, -500, 10000, -500))
    parts.append("0\nENDSEC\n0\nEOF\n")
    return "".join(parts).encode()


def main():
    preview = extract_plan_from_dxf_bytes(synthetic_dxf())
    walls = preview["walls"]
    print(f"synthetic: {len(walls)} walls, thick={preview['thickness_mm']}")
    if len(walls) < 4:
        raise SystemExit(f"synthetic import produced {len(walls)} walls, expected 4")
    if abs(preview["thickness_mm"] - 100) > 1:
        raise SystemExit(f"expected 100mm walls, got {preview['thickness_mm']}")
    dxf = ROOT / "scripts" / "_pdf_samples" / "bpl_v04_r2000.dxf"
    dwg = Path(
        r"C:\Users\brian\OneDrive\Desktop\United Panel\Jeff's Project\V04.BPL (Change Height).dwg"
    )
    if dxf.is_file():
        preview = extract_plan_from_dxf_bytes(dxf.read_bytes(), region_index=0)
        print(
            f"DXF: {len(preview['walls'])} walls, "
            f"{preview['thickness_mm']} mm, "
            f"{preview['project_meta']['width']:.0f}x{preview['project_meta']['length']:.0f}"
        )
    if dwg.is_file():
        preview = extract_plan_from_cad_bytes(
            dwg.read_bytes(), filename=dwg.name, region_index=0
        )
        print(
            f"DWG: {len(preview['walls'])} walls, dialect={preview['dialect']}, "
            f"regions={len(preview.get('regions') or [])}"
        )


if __name__ == "__main__":
    main()
