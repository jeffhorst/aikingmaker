"""Private Kingmaker PDF/Map Folio extractor, OpenCV grid calibrator, and blueprint cache.

Stores extracted maps and GM scene blueprints OUTSIDE the shared campaign folder
(default: <VTT_ROOT>/data/kingmaker-gm-cache) so unpublished adventure material
stays strictly private and out of player-facing files.

Examples:
    python extract_map.py volumes
    python extract_map.py list --volume folio
    python extract_map.py list --volume 9031 --search "Oleg"
    python extract_map.py extract --volume 9031 --page 18 --out oleg-post --calibrate
    python extract_map.py calibrate Night32-Camp-VTT-21x15.png
    python extract_map.py mask raw.png --rects "120,80,28,28" --out clean.png
    python extract_map.py blueprint save oleg-post bp.json
    python extract_map.py blueprint apply oleg-post
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pymupdf
from PIL import Image

ROOT = Path(__file__).resolve().parent
VTT_ROOT = Path(os.environ.get("VTT_ROOT", str(ROOT.parent / "vtt"))).resolve()
DEFAULT_PDF_DIR = Path(
    os.environ.get(
        "KINGMAKER_PDF_DIR",
        r"G:\My Drive\Gaming\Pathfinder\Adventure Paths\PF31-36 KingMaker",
    )
)
CACHE_DIR = Path(
    os.environ.get(
        "KINGMAKER_GM_CACHE",
        str(VTT_ROOT / "data" / "kingmaker-gm-cache"),
    )
).resolve()
MAPS_DIR = CACHE_DIR / "maps"
BLUEPRINTS_DIR = CACHE_DIR / "blueprints"


class MapExtractError(RuntimeError):
    pass


def _ensure_cache_dirs() -> None:
    MAPS_DIR.mkdir(parents=True, exist_ok=True)
    BLUEPRINTS_DIR.mkdir(parents=True, exist_ok=True)


def discover_volumes(pdf_dir: Path = DEFAULT_PDF_DIR) -> dict[str, Path]:
    if not pdf_dir.exists():
        raise MapExtractError(f"Kingmaker PDF directory not found: {pdf_dir}")
    vols: dict[str, Path] = {}
    for p in sorted(pdf_dir.glob("*.pdf")):
        low = p.name.lower()
        m = re.search(r"pzo(903[1-6])", low)
        if m:
            vols[m.group(1)] = p
        elif "map folio" in low:
            vols["folio"] = p
        elif "player" in low:
            vols["guide"] = p
        else:
            slug = re.sub(r"[^a-z0-9]+", "-", p.stem.lower()).strip("-")
            vols[slug] = p
    return vols


def resolve_volume(volume: str, pdf_dir: Path = DEFAULT_PDF_DIR) -> tuple[str, Path]:
    vols = discover_volumes(pdf_dir)
    key = volume.strip().lower().replace("pzo", "")
    if key in vols:
        return key, vols[key]
    for k, p in vols.items():
        if key in k or key in p.name.lower():
            return k, p
    raise MapExtractError(
        f"Unknown volume '{volume}'. Available: {', '.join(sorted(vols.keys()))}"
    )


def _fold_phase(profile: np.ndarray, period: float) -> tuple[float, float]:
    bins = max(1, int(np.ceil(period)))
    idx = np.arange(len(profile), dtype=np.float64)
    pos = np.mod(idx, period)
    b0 = np.floor(pos).astype(np.int64) % bins
    b1 = (b0 + 1) % bins
    frac = pos - np.floor(pos)

    phase = np.zeros(bins, dtype=np.float64)
    counts = np.zeros(bins, dtype=np.float64)
    np.add.at(phase, b0, profile * (1.0 - frac))
    np.add.at(counts, b0, 1.0 - frac)
    np.add.at(phase, b1, profile * frac)
    np.add.at(counts, b1, frac)

    valid = counts > 0
    phase[valid] /= counts[valid]
    mean = float(phase.mean())

    smoothed = 0.25 * np.roll(phase, 1) + 0.5 * phase + 0.25 * np.roll(phase, -1)
    best_o = int(np.argmax(smoothed))
    best_val = float(smoothed[best_o])

    prev_v = float(phase[(best_o - 1) % bins])
    curr_v = float(phase[best_o])
    next_v = float(phase[(best_o + 1) % bins])
    denom = prev_v - 2.0 * curr_v + next_v
    sub_offset = float(best_o)
    if abs(denom) > 1e-9:
        delta = (0.5 * (prev_v - next_v)) / denom
        if abs(delta) <= 1.0:
            sub_offset = (best_o + delta) % period

    peak_score = (best_val / mean) if mean > 1e-9 else 0.0
    return round(sub_offset, 2), peak_score


def detect_grid(
    image_path: Path,
    *,
    min_cell: int = 16,
    max_cell: int = 256,
) -> dict[str, Any]:
    """Detect square grid period and sub-pixel offset via autocorrelation + phase folding."""
    img = cv2.imread(str(image_path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise MapExtractError(f"Could not read image: {image_path}")
    orig_h, orig_w = img.shape[:2]
    if orig_w < 64 or orig_h < 64:
        raise MapExtractError(f"Image too small for grid detection: {orig_w}x{orig_h}")

    max_dim = 2048
    scale = min(1.0, max_dim / max(orig_w, orig_h))
    w = max(64, int(round(orig_w * scale)))
    h = max(64, int(round(orig_h * scale)))
    work = cv2.resize(img, (w, h), interpolation=cv2.INTER_AREA) if scale < 1.0 else img
    lum = work.astype(np.float64)

    # Thin-line response profiles matching Arena VTT's gridDetect algorithm
    col_profile = np.zeros(w, dtype=np.float64)
    col_profile[2:-2] = np.abs(lum[:, 2:-2] - 0.5 * (lum[:, :-4] + lum[:, 4:])).mean(axis=0)

    row_profile = np.zeros(h, dtype=np.float64)
    row_profile[2:-2] = np.abs(lum[2:-2, :] - 0.5 * (lum[:-4, :] + lum[4:, :])).mean(axis=1)

    cx = col_profile - col_profile.mean()
    cy = row_profile - row_profile.mean()
    vx = float((cx * cx).mean())
    vy = float((cy * cy).mean())

    min_p = max(16, int(round(min_cell * scale)))
    max_p = min(int(round(max_cell * scale)), min(w, h) // 3)
    if (vx < 1e-4 and vy < 1e-4) or max_p <= min_p:
        return {
            "image": str(image_path),
            "width": int(orig_w),
            "height": int(orig_h),
            "gridSize": 64,
            "offsetX": 0.0,
            "offsetY": 0.0,
            "cols": round(orig_w / 64.0, 2),
            "rows": round(orig_h / 64.0, 2),
            "confidence": 0.0,
            "detected": False,
        }

    scores = np.full(max_p + 1, -1.0, dtype=np.float64)
    for p in range(min_p, max_p + 1):
        corr_x = float(np.dot(cx[:-p], cx[p:]) / ((w - p) * vx)) if vx > 1e-4 else 0.0
        corr_y = float(np.dot(cy[:-p], cy[p:]) / ((h - p) * vy)) if vy > 1e-4 else 0.0
        scores[p] = 0.5 * (corr_x + corr_y)

    max_score = float(scores[min_p:].max())
    if max_score < 0.12:
        return {
            "image": str(image_path),
            "width": int(orig_w),
            "height": int(orig_h),
            "gridSize": 64,
            "offsetX": 0.0,
            "offsetY": 0.0,
            "cols": round(orig_w / 64.0, 2),
            "rows": round(orig_h / 64.0, 2),
            "confidence": round(max(0.0, max_score), 3),
            "detected": False,
        }

    # Prefer smallest strong local peak (prevents 2x/3x harmonic lock)
    coarse_p = min_p
    threshold = max_score * 0.72
    for p in range(min_p, max_p + 1):
        prev_s = scores[p - 1] if p > min_p else -1e9
        next_s = scores[p + 1] if p < max_p else -1e9
        if scores[p] >= prev_s and scores[p] >= next_s and scores[p] >= threshold:
            coarse_p = p
            break

    best_p = float(coarse_p)
    best_sharp = -1e9
    best_ox = 0.0
    best_oy = 0.0
    for step in range(-30, 31):
        cand_p = coarse_p + step * 0.05
        if cand_p < min_p or cand_p > max_p:
            continue
        ox, sx = _fold_phase(col_profile, cand_p)
        oy, sy = _fold_phase(row_profile, cand_p)
        if sx + sy > best_sharp:
            best_sharp = sx + sy
            best_p = cand_p
            best_ox = ox
            best_oy = oy

    inv_scale = 1.0 / scale
    final_size = round(best_p * inv_scale, 2)
    return {
        "image": str(image_path),
        "width": int(orig_w),
        "height": int(orig_h),
        "gridSize": int(round(final_size)),
        "exactGridSize": final_size,
        "offsetX": round(best_ox * inv_scale, 2),
        "offsetY": round(best_oy * inv_scale, 2),
        "cols": round(orig_w / final_size, 2),
        "rows": round(orig_h / final_size, 2),
        "confidence": round(max(0.0, min(1.0, max_score)), 3),
        "detected": True,
    }


def list_pdf_maps(
    volume: str,
    *,
    page: int | None = None,
    min_size: int = 450,
    search: str | None = None,
    pdf_dir: Path = DEFAULT_PDF_DIR,
) -> dict[str, Any]:
    vol_key, pdf_path = resolve_volume(volume, pdf_dir)
    doc = pymupdf.open(str(pdf_path))
    try:
        if page is not None:
            pages_to_scan = [page] if 1 <= page <= len(doc) else []
        else:
            pages_to_scan = list(range(1, len(doc) + 1))

        term = search.strip().lower() if search else None
        candidates: list[dict[str, Any]] = []
        seen_xrefs: set[tuple[int, int]] = set()

        for pno in pages_to_scan:
            pg = doc[pno - 1]
            pg_text = pg.get_text("text") or ""
            if term and term not in pg_text.lower():
                continue
            text_len = len(pg_text.strip())
            for im in pg.get_images(full=True):
                xref = int(im[0])
                if (pno, xref) in seen_xrefs:
                    continue
                seen_xrefs.add((pno, xref))
                try:
                    meta = doc.extract_image(xref)
                except Exception:
                    continue
                w = int(meta["width"])
                h = int(meta["height"])
                if w < min_size or h < min_size:
                    continue
                # Skip tiny/narrow decorative bars
                aspect = round(w / max(1, h), 3)
                candidates.append(
                    {
                        "volume": vol_key,
                        "page": pno,
                        "xref": xref,
                        "width": w,
                        "height": h,
                        "ext": meta.get("ext", "png"),
                        "aspect": aspect,
                        "hasVectorTextOverlay": text_len > 20,
                    }
                )
        return {
            "volume": vol_key,
            "file": pdf_path.name,
            "totalPages": len(doc),
            "candidates": candidates,
        }
    finally:
        doc.close()


def extract_pdf_map(
    volume: str,
    page: int,
    *,
    xref: int | None = None,
    mode: str = "xobject",
    dpi: int = 150,
    crop: tuple[int, int, int, int] | None = None,
    out_name: str | None = None,
    calibrate: bool = True,
    pdf_dir: Path = DEFAULT_PDF_DIR,
) -> dict[str, Any]:
    _ensure_cache_dirs()
    vol_key, pdf_path = resolve_volume(volume, pdf_dir)
    doc = pymupdf.open(str(pdf_path))
    try:
        if page < 1 or page > len(doc):
            raise MapExtractError(f"Page {page} out of range (1..{len(doc)})")
        pg = doc[page - 1]
        has_vector_overlay = len((pg.get_text("text") or "").strip()) > 20
        chosen_xref = xref

        if mode == "xobject":
            if chosen_xref is None:
                best_area = 0
                for im in pg.get_images(full=True):
                    x = int(im[0])
                    try:
                        m = doc.extract_image(x)
                    except Exception:
                        continue
                    area = int(m["width"]) * int(m["height"])
                    if area > best_area:
                        best_area = area
                        chosen_xref = x
                if chosen_xref is None:
                    raise MapExtractError(
                        f"No embedded raster image found on {vol_key} page {page}; try --mode render"
                    )
            meta = doc.extract_image(chosen_xref)
            img = Image.open(io.BytesIO(meta["image"])).convert("RGB")
            likely_unkeyed = has_vector_overlay
        elif mode == "render":
            pix = pg.get_pixmap(dpi=dpi, alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            likely_unkeyed = False
        else:
            raise MapExtractError(f"Unsupported mode: {mode}")

        if crop is not None:
            cx, cy, cw, ch = crop
            img = img.crop((cx, cy, cx + cw, cy + ch))

        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", out_name or f"{vol_key}-p{page}").strip("-")
        out_path = MAPS_DIR / f"{slug}.png"
        img.save(out_path, format="PNG", optimize=True)

        result: dict[str, Any] = {
            "ok": True,
            "volume": vol_key,
            "page": page,
            "mode": mode,
            "xref": chosen_xref,
            "outputPath": str(out_path),
            "width": img.size[0],
            "height": img.size[1],
            "likelyUnkeyedXObject": likely_unkeyed,
            "spoilerWarning": (
                "Verify visually before player upload if any labels are baked into the raster image."
                if not likely_unkeyed
                else "Extracted raw raster XObject beneath PDF text overlay; verify before player upload."
            ),
        }
        if calibrate:
            result["grid"] = detect_grid(out_path)
        return result
    finally:
        doc.close()


def mask_image_regions(
    image_path: Path,
    rects: list[tuple[int, int, int, int]],
    *,
    method: str = "inpaint",
    out_path: Path | None = None,
) -> dict[str, Any]:
    _ensure_cache_dirs()
    img = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if img is None:
        raise MapExtractError(f"Could not read image: {image_path}")
    h, w = img.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    for x, y, rw, rh in rects:
        x0 = max(0, min(w, x))
        y0 = max(0, min(h, y))
        x1 = max(0, min(w, x + rw))
        y1 = max(0, min(h, y + rh))
        if x1 > x0 and y1 > y0:
            mask[y0:y1, x0:x1] = 255

    if method == "inpaint":
        out_img = cv2.inpaint(img, mask, 5, cv2.INPAINT_TELEA)
    elif method == "blur":
        blurred = cv2.GaussianBlur(img, (21, 21), 0)
        out_img = np.where(mask[:, :, None] > 0, blurred, img)
    else:
        raise MapExtractError(f"Unknown mask method: {method}")

    target = out_path or image_path.with_name(f"{image_path.stem}-clean.png")
    cv2.imwrite(str(target), out_img)
    return {
        "ok": True,
        "inputPath": str(image_path),
        "outputPath": str(target),
        "maskedRegions": len(rects),
        "method": method,
    }


def _blueprint_path(name: str) -> Path:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", name.strip().lower()).strip("-")
    if not slug:
        raise MapExtractError("Invalid blueprint name")
    return BLUEPRINTS_DIR / f"{slug}.json"


def save_blueprint(name: str, data: dict[str, Any]) -> dict[str, Any]:
    _ensure_cache_dirs()
    path = _blueprint_path(name)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return {"ok": True, "name": path.stem, "path": str(path)}


def list_blueprints() -> dict[str, Any]:
    _ensure_cache_dirs()
    items = []
    for p in sorted(BLUEPRINTS_DIR.glob("*.json")):
        try:
            bp = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            bp = {}
        items.append(
            {
                "name": p.stem,
                "path": str(p),
                "sceneName": bp.get("sceneName"),
                "hasMap": bool(bp.get("mapPath")),
                "walls": len(bp.get("walls", [])) if isinstance(bp.get("walls"), list) else 0,
                "lights": len(bp.get("lights", [])) if isinstance(bp.get("lights"), list) else 0,
            }
        )
    return {"cacheDir": str(BLUEPRINTS_DIR), "blueprints": items}


def load_blueprint(name: str) -> dict[str, Any]:
    path = _blueprint_path(name)
    if not path.exists():
        raise MapExtractError(f"Blueprint not found: {name} ({path})")
    return json.loads(path.read_text(encoding="utf-8"))


def _parse_crop(raw: str | None) -> tuple[int, int, int, int] | None:
    if not raw:
        return None
    parts = [int(v.strip()) for v in raw.split(",")]
    if len(parts) != 4:
        raise MapExtractError("Crop must be x,y,w,h")
    return (parts[0], parts[1], parts[2], parts[3])


def _parse_rects(raw: str) -> list[tuple[int, int, int, int]]:
    out = []
    for chunk in raw.replace(";", " ").split():
        parts = [int(v.strip()) for v in chunk.split(",")]
        if len(parts) != 4:
            raise MapExtractError(f"Invalid rect '{chunk}', expected x,y,w,h")
        out.append((parts[0], parts[1], parts[2], parts[3]))
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Kingmaker PDF Map Extractor, Grid Calibrator & Blueprint Cache")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("volumes", help="List available Kingmaker source PDFs")

    s_list = sub.add_parser("list", help="List embedded map candidates in a Kingmaker PDF")
    s_list.add_argument("--volume", required=True, help="Volume code: folio, 9031..9036, guide")
    s_list.add_argument("--page", type=int)
    s_list.add_argument("--min-size", type=int, default=450)
    s_list.add_argument("--search", help="Private page text filter (returns page/image metadata only)")

    s_ext = sub.add_parser("extract", help="Extract a map image from a Kingmaker PDF into private cache")
    s_ext.add_argument("--volume", required=True)
    s_ext.add_argument("--page", type=int, required=True)
    s_ext.add_argument("--xref", type=int)
    s_ext.add_argument("--mode", choices=["xobject", "render"], default="xobject")
    s_ext.add_argument("--dpi", type=int, default=150)
    s_ext.add_argument("--crop", help="x,y,w,h crop in pixels")
    s_ext.add_argument("--out", help="Output filename slug inside private cache")
    s_ext.add_argument("--no-calibrate", action="store_true")
    s_ext.add_argument("--upload", action="store_true", help="Immediately upload extracted map to active VTT scene")
    s_ext.add_argument("--scene", default="active")
    s_ext.add_argument("--campaign", default="Kingmaker")

    s_cal = sub.add_parser("calibrate", help="Auto-detect square grid size & offset on any map image")
    s_cal.add_argument("image")
    s_cal.add_argument("--min-cell", type=int, default=24)
    s_cal.add_argument("--max-cell", type=int, default=160)

    s_mask = sub.add_parser("mask", help="Inpaint or blur baked-in key labels on a map image")
    s_mask.add_argument("image")
    s_mask.add_argument("--rects", required=True, help='Space-separated "x,y,w,h" rectangles')
    s_mask.add_argument("--method", choices=["inpaint", "blur"], default="inpaint")
    s_mask.add_argument("--out")

    s_bp = sub.add_parser("blueprint", help="Manage private reusable VTT scene blueprints")
    sbp = s_bp.add_subparsers(dest="bp_cmd", required=True)
    sbp.add_parser("list")
    sbp_sv = sbp.add_parser("save")
    sbp_sv.add_argument("name")
    sbp_sv.add_argument("file")
    sbp_sh = sbp.add_parser("show")
    sbp_sh.add_argument("name")
    sbp_ap = sbp.add_parser("apply")
    sbp_ap.add_argument("name")
    sbp_ap.add_argument("--scene", default="active")
    sbp_ap.add_argument("--campaign", default="Kingmaker")

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "volumes":
            vols = discover_volumes()
            print(
                json.dumps(
                    {
                        "pdfDir": str(DEFAULT_PDF_DIR),
                        "cacheDir": str(CACHE_DIR),
                        "volumes": {k: str(v) for k, v in vols.items()},
                    },
                    indent=2,
                )
            )
            return 0

        if args.cmd == "list":
            print(
                json.dumps(
                    list_pdf_maps(
                        args.volume,
                        page=args.page,
                        min_size=args.min_size,
                        search=args.search,
                    ),
                    indent=2,
                )
            )
            return 0

        if args.cmd == "extract":
            res = extract_pdf_map(
                args.volume,
                args.page,
                xref=args.xref,
                mode=args.mode,
                dpi=args.dpi,
                crop=_parse_crop(args.crop),
                out_name=args.out,
                calibrate=not args.no_calibrate,
            )
            if args.upload:
                import vtt_ctl

                grid = res.get("grid") or {}
                out_path = Path(res["outputPath"])
                up = vtt_ctl.api_request(
                    "PUT",
                    f"/scenes/{args.scene}/map",
                    campaign=args.campaign,
                    raw_body=out_path.read_bytes(),
                    content_type="image/png",
                )
                if grid.get("gridSize"):
                    vtt_ctl.api_request(
                        "PATCH",
                        f"/scenes/{args.scene}",
                        campaign=args.campaign,
                        json_body={
                            "grid": {
                                "size": grid["gridSize"],
                                "offsetX": grid.get("offsetX", 0),
                                "offsetY": grid.get("offsetY", 0),
                            }
                        },
                    )
                res["vttUpload"] = up
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "calibrate":
            print(
                json.dumps(
                    detect_grid(
                        Path(args.image).resolve(),
                        min_cell=args.min_cell,
                        max_cell=args.max_cell,
                    ),
                    indent=2,
                )
            )
            return 0

        if args.cmd == "mask":
            res = mask_image_regions(
                Path(args.image).resolve(),
                _parse_rects(args.rects),
                method=args.method,
                out_path=Path(args.out).resolve() if args.out else None,
            )
            print(json.dumps(res, indent=2))
            return 0

        if args.cmd == "blueprint":
            if args.bp_cmd == "list":
                print(json.dumps(list_blueprints(), indent=2))
            elif args.bp_cmd == "save":
                data = json.loads(Path(args.file).read_text(encoding="utf-8"))
                print(json.dumps(save_blueprint(args.name, data), indent=2))
            elif args.bp_cmd == "show":
                print(json.dumps(load_blueprint(args.name), indent=2))
            elif args.bp_cmd == "apply":
                import vtt_ctl

                bp_path = _blueprint_path(args.name)
                if not bp_path.exists():
                    raise MapExtractError(f"Blueprint not found: {args.name}")
                rc = vtt_ctl.main(
                    ["--campaign", args.campaign, "--scene", args.scene, "scene", "apply", str(bp_path)]
                )
                return rc
            return 0

    except MapExtractError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
