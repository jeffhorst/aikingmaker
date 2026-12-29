"""Arena VTT GM controller for the Kingmaker campaign.

Connects to the local Arena VTT server's localhost-only /api/gm/* endpoints using
the secret token stored in <VTT_ROOT>/data/gm-api.token.

Examples:
    python vtt_ctl.py launch
    python vtt_ctl.py state
    python vtt_ctl.py party import
    python vtt_ctl.py scene create "Thorn River Camp"
    python vtt_ctl.py map upload Night32-Camp-VTT-21x15.png --grid-size 64
    python vtt_ctl.py token add --label Finn --col 4 --row 5 --vision low-light --player-control
    python vtt_ctl.py fog cover-all
    python vtt_ctl.py fog reveal-circle --col 4 --row 5 --radius-ft 30
"""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
VTT_ROOT = Path(os.environ.get("VTT_ROOT", str(ROOT.parent / "vtt"))).resolve()
VTT_SERVER_URL = os.environ.get("VTT_SERVER_URL", "http://127.0.0.1:3001").rstrip("/")
VTT_UI_URL = os.environ.get(
    "VTT_UI_URL",
    "http://localhost:3001" if (VTT_ROOT / "dist" / "index.html").exists() else "http://localhost:5173",
).rstrip("/")
DEFAULT_CAMPAIGN = os.environ.get("VTT_CAMPAIGN", "Kingmaker")
TOKEN_FILE = VTT_ROOT / "data" / "gm-api.token"


class VttError(RuntimeError):
    pass


def _read_gm_token() -> str:
    env_tok = os.environ.get("VTT_GM_TOKEN", "").strip()
    if env_tok:
        return env_tok
    if not TOKEN_FILE.exists():
        raise VttError(
            f"GM token file not found at {TOKEN_FILE}. Start Arena VTT first (python vtt_ctl.py launch)."
        )
    tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not tok:
        raise VttError(f"GM token file {TOKEN_FILE} is empty.")
    return tok


def _server_healthy(timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{VTT_SERVER_URL}/api/health", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ui_healthy(timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"{VTT_UI_URL}/", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def api_request(
    method: str,
    path: str,
    *,
    campaign: str = DEFAULT_CAMPAIGN,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    raw_body: bytes | None = None,
    content_type: str | None = None,
    expect_binary: bool = False,
    timeout: float = 30.0,
) -> Any:
    token = _read_gm_token()
    q: dict[str, str] = {}
    if campaign:
        q["campaign"] = campaign
    if params:
        for k, v in params.items():
            if v is not None:
                q[k] = str(v)
    url = f"{VTT_SERVER_URL}/api/gm{path}"
    if q:
        url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)

    headers = {"X-GM-Token": token}
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif raw_body is not None:
        data = raw_body
        headers["Content-Type"] = content_type or "application/octet-stream"

    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = resp.read()
            if expect_binary:
                return payload, resp.headers.get("Content-Type", "application/octet-stream")
            if not payload:
                return {}
            return json.loads(payload.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")
        try:
            err_json = json.loads(err_text)
            msg = err_json.get("error") or err_text
        except Exception:
            msg = err_text
        raise VttError(f"HTTP {exc.code} on {method} {path}: {msg}") from exc
    except urllib.error.URLError as exc:
        raise VttError(
            f"Cannot reach Arena VTT at {VTT_SERVER_URL}: {exc.reason}. Run 'python vtt_ctl.py launch'."
        ) from exc


def parse_bool(val: str) -> bool:
    low = val.strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"Invalid boolean: {val}")


def _resolve_token(state: dict[str, Any], ident: str) -> dict[str, Any]:
    tokens = state["scene"]["tokens"]
    if ident.isdigit():
        tid = int(ident)
        for tok in tokens:
            if tok["id"] == tid:
                return tok
    low = ident.strip().lower()
    exact = [t for t in tokens if str(t.get("label", "")).lower() == low]
    if len(exact) == 1:
        return exact[0]
    partial = [t for t in tokens if low in str(t.get("label", "")).lower()]
    if len(partial) == 1:
        return partial[0]
    if len(exact) > 1 or len(partial) > 1:
        matches = exact or partial
        raise VttError(
            f"Ambiguous token '{ident}': matches "
            + ", ".join(f"{t['id']}:{t['label']}" for t in matches)
        )
    raise VttError(f"Token not found: '{ident}'")


def _get_player_user_id(campaign: str) -> int | None:
    ensured = api_request("POST", "/ensure-campaign", campaign=campaign, json_body={"name": campaign})
    p = ensured.get("playerUser")
    return int(p["id"]) if p and "id" in p else None


def _get_scene_canvas_size(scene_id: str, campaign: str) -> tuple[int, int]:
    try:
        raw, _ = api_request("GET", f"/scenes/{scene_id}/map", campaign=campaign, expect_binary=True)
        with Image.open(io.BytesIO(raw)) as img:
            return img.size
    except Exception:
        return (2048, 2048)


def _load_or_init_fog_image(
    scene_id: str,
    campaign: str,
    *,
    default_covered: bool = True,
) -> Image.Image:
    w, h = _get_scene_canvas_size(scene_id, campaign)
    try:
        raw, _ = api_request("GET", f"/scenes/{scene_id}/fog", campaign=campaign, expect_binary=True)
        img = Image.open(io.BytesIO(raw)).convert("RGBA")
        if img.size != (w, h):
            img = img.resize((w, h), Image.Resampling.NEAREST)
        return img
    except Exception:
        fill = (0, 0, 0, 255) if default_covered else (0, 0, 0, 0)
        return Image.new("RGBA", (w, h), fill)


def _upload_fog_image(
    scene_id: str,
    campaign: str,
    img: Image.Image,
    *,
    enable_fog: bool = True,
) -> dict[str, Any]:
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    res = api_request(
        "PUT",
        f"/scenes/{scene_id}/fog",
        campaign=campaign,
        raw_body=buf.getvalue(),
        content_type="image/png",
    )
    if enable_fog:
        api_request(
            "PATCH",
            f"/scenes/{scene_id}",
            campaign=campaign,
            json_body={"fog": {"enabled": True}},
        )
    res["width"], res["height"] = img.size
    return res


def _apply_fog_op(
    img: Image.Image,
    grid: dict[str, Any],
    op: dict[str, Any],
) -> Image.Image:
    kind = op.get("op")
    draw = ImageDraw.Draw(img, "RGBA")
    gsize = float(grid.get("size", 64))
    ox = float(grid.get("offsetX", 0))
    oy = float(grid.get("offsetY", 0))
    px_mode = bool(op.get("px", False))

    if kind == "cover-all":
        return Image.new("RGBA", img.size, (0, 0, 0, 255))
    if kind == "reveal-all":
        return Image.new("RGBA", img.size, (0, 0, 0, 0))

    fill = (0, 0, 0, 0) if str(kind).startswith("reveal") else (0, 0, 0, 255)

    if kind in ("reveal-rect", "hide-rect"):
        if px_mode:
            x0, y0 = float(op["x"]), float(op["y"])
            x1, y1 = x0 + float(op["w"]), y0 + float(op["h"])
        else:
            x0 = float(op["col"]) * gsize + ox
            y0 = float(op["row"]) * gsize + oy
            x1 = x0 + float(op["cols"]) * gsize
            y1 = y0 + float(op["rows"]) * gsize
        draw.rectangle([x0, y0, x1, y1], fill=fill)
        return img

    if kind in ("reveal-circle", "hide-circle"):
        if px_mode:
            cx, cy = float(op["x"]), float(op["y"])
            rad = float(op["radius"])
        else:
            cx = (float(op["col"]) + 0.5) * gsize + ox
            cy = (float(op["row"]) + 0.5) * gsize + oy
            if "radiusFt" in op and op["radiusFt"] is not None:
                rad = (float(op["radiusFt"]) / 5.0) * gsize
            else:
                rad = float(op.get("radiusCells", 6)) * gsize
        draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=fill)
        return img

    if kind in ("reveal-poly", "hide-poly"):
        pts_raw = op["points"]
        pts: list[tuple[float, float]] = []
        for p in pts_raw:
            if px_mode:
                pts.append((float(p[0]), float(p[1])))
            else:
                pts.append((float(p[0]) * gsize + ox, float(p[1]) * gsize + oy))
        if len(pts) >= 3:
            draw.polygon(pts, fill=fill)
        return img

    raise VttError(f"Unsupported fog op: {kind}")


def cmd_launch(args: argparse.Namespace) -> None:
    started_now = False
    if not _server_healthy() or not _ui_healthy():
        start_script = VTT_ROOT / "scripts" / "start.mjs"
        if not start_script.exists():
            raise VttError(f"VTT start script not found: {start_script}")
        proc = subprocess.run(
            ["node", str(start_script)],
            cwd=str(VTT_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise VttError(f"Failed to start Arena VTT:\n{proc.stdout}\n{proc.stderr}")
        started_now = True

    deadline = time.time() + 15.0
    while time.time() < deadline:
        if _server_healthy() and TOKEN_FILE.exists():
            break
        time.sleep(0.25)

    if not _server_healthy():
        raise VttError("Arena VTT server did not become healthy in time.")

    ensured = api_request(
        "POST",
        "/ensure-campaign",
        campaign=args.campaign,
        json_body={"name": args.campaign, "playerUsername": args.player_user},
    )

    ui_ready = _ui_healthy()
    open_url = VTT_UI_URL if ui_ready else VTT_SERVER_URL
    if not args.no_browser:
        webbrowser.open(open_url)

    print(
        json.dumps(
            {
                "ok": True,
                "startedNow": started_now,
                "serverUrl": VTT_SERVER_URL,
                "uiUrl": open_url,
                "campaign": ensured["campaign"],
                "gmUser": ensured["gmUser"],
                "playerUser": ensured["playerUser"],
            },
            indent=2,
        )
    )


def cmd_serve(args: argparse.Namespace) -> None:
    """Run and supervise Arena VTT directly in the foreground (ideal for IsDaemon=true agent sessions)."""
    procs: list[subprocess.Popen[Any]] = []
    data_dir = VTT_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Clean up any half-dead previous VTT processes if either port is down
    if not _server_healthy() or not _ui_healthy():
        stop_script = VTT_ROOT / "scripts" / "stop.mjs"
        if stop_script.exists():
            subprocess.run(["node", str(stop_script)], cwd=str(VTT_ROOT), capture_output=True, timeout=15)
        time.sleep(0.4)

    started_now = False
    srv_log = open(data_dir / "server.log", "a", encoding="utf-8")
    vite_log = open(data_dir / "vite.log", "a", encoding="utf-8")
    try:
        if not _server_healthy():
            dist_entry = VTT_ROOT / "dist-server" / "index.js"
            if dist_entry.exists():
                srv_cmd = ["node", str(dist_entry)]
            else:
                tsx_cli = VTT_ROOT / "node_modules" / "tsx" / "dist" / "cli.mjs"
                srv_cmd = ["node", str(tsx_cli), "server/index.ts"]
            procs.append(
                subprocess.Popen(
                    srv_cmd,
                    cwd=str(VTT_ROOT),
                    stdout=srv_log,
                    stderr=subprocess.STDOUT,
                )
            )
            started_now = True

        use_dist_ui = (VTT_ROOT / "dist" / "index.html").exists() and VTT_UI_URL.endswith(":3001")
        if not use_dist_ui and not _ui_healthy():
            vite_cli = VTT_ROOT / "node_modules" / "vite" / "bin" / "vite.js"
            if vite_cli.exists():
                procs.append(
                    subprocess.Popen(
                        ["node", str(vite_cli)],
                        cwd=str(VTT_ROOT),
                        stdout=vite_log,
                        stderr=subprocess.STDOUT,
                    )
                )
                started_now = True

        deadline = time.time() + 15.0
        while time.time() < deadline:
            if _server_healthy() and TOKEN_FILE.exists():
                if use_dist_ui or _ui_healthy() or len(procs) < 2:
                    break
            time.sleep(0.25)

        if not _server_healthy():
            raise VttError("Arena VTT server failed to start; check vtt/data/server.log")

        ensured = api_request(
            "POST",
            "/ensure-campaign",
            campaign=args.campaign,
            json_body={"name": args.campaign, "playerUsername": args.player_user},
        )
        open_url = VTT_UI_URL if (use_dist_ui or _ui_healthy()) else VTT_SERVER_URL
        if not args.no_browser:
            webbrowser.open(open_url)

        print(
            json.dumps(
                {
                    "ok": True,
                    "startedNow": started_now,
                    "supervisedPids": [p.pid for p in procs],
                    "serverUrl": VTT_SERVER_URL,
                    "uiUrl": open_url,
                    "campaign": ensured["campaign"],
                    "gmUser": ensured["gmUser"],
                    "playerUser": ensured["playerUser"],
                },
                indent=2,
            ),
            flush=True,
        )

        while True:
            for p in procs:
                if p.poll() is not None:
                    raise VttError(f"Arena VTT child process {p.pid} exited with code {p.returncode}")
            time.sleep(2.0)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        srv_log.close()
        vite_log.close()


def cmd_stop(_args: argparse.Namespace) -> None:
    stop_script = VTT_ROOT / "scripts" / "stop.mjs"
    proc = subprocess.run(
        ["node", str(stop_script)],
        cwd=str(VTT_ROOT),
        capture_output=True,
        text=True,
        timeout=20,
    )
    print(json.dumps({"ok": proc.returncode == 0, "output": (proc.stdout + proc.stderr).strip()}))


def cmd_state(args: argparse.Namespace) -> None:
    data = api_request(
        "GET",
        "/state",
        campaign=args.campaign,
        params={"sinceEventId": args.since_event, "chatLimit": args.chat_limit},
    )
    if args.json:
        print(json.dumps(data, indent=2))
        return

    sc = data["scene"]
    g = sc["grid"]
    print(f"Campaign #{data['campaignId']} | Active Scene #{sc['id']}: {sc['name']} (v{sc['version']})")
    print(
        f"Grid: size={g['size']}px offset=({g['offsetX']},{g['offsetY']}) visible={g['visible']} | "
        f"Map={sc['hasMap']} | Fog={sc['fog']['enabled']} (mask={sc['hasFog']}) | "
        f"LoS={sc['los']['enabled']} | Lighting={sc['lighting']['enabled']} ({sc['lighting']['ambient']})"
    )

    print(f"\nTokens ({len(sc['tokens'])}):")
    for t in sc["tokens"]:
        flags = []
        if t.get("hidden"):
            flags.append("HIDDEN")
        if t.get("vision"):
            flags.append(f"vision={t['vision']}")
        if t.get("controlledBy"):
            flags.append(f"ctrl={t['controlledBy']}")
        if t.get("characterId"):
            flags.append(f"char={t['characterId']}")
        sq = f" {t['squares']}x{t['squares']}" if t.get("squares", 1) > 1 else ""
        flag_str = f" [{' '.join(flags)}]" if flags else ""
        print(f"  #{t['id']:>3} {t['label']:<18} cell=({t['col']},{t['row']}){sq} px=({round(t['x'])},{round(t['y'])}){flag_str}")

    doors = [w for w in sc["walls"] if w["type"] == "door"]
    walls = [w for w in sc["walls"] if w["type"] == "wall"]
    print(f"\nWalls: {len(walls)} segments | Doors: {len(doors)}")
    for d in doors:
        kind = "SECRET-DOOR" if d.get("secret") else "DOOR"
        state_str = "OPEN" if d.get("open") else "CLOSED"
        if d.get("secret"):
            state_str += ", REVEALED" if d.get("revealed") else ", HIDDEN"
        print(f"  #{d['id']:>3} {kind:<11} ({d['c1']},{d['r1']})->({d['c2']},{d['r2']}) [{state_str}]")

    if sc["lights"]:
        print(f"\nLights ({len(sc['lights'])}):")
        for l in sc["lights"]:
            loc = f"token#{l['attachedTokenId']}" if l.get("attachedTokenId") else f"cell=({l['col']},{l['row']})"
            print(
                f"  #{l['id']:>3} {l['name']:<16} {loc} {l['innerRadiusFt']}/{l['outerRadiusFt']}ft "
                f"kind={l['kind']} enabled={l['enabled']}"
            )

    cb = sc.get("combat") or {}
    if cb.get("entries") or cb.get("started"):
        print(f"\nCombat: started={cb.get('started')} round={cb.get('round')} active={cb.get('activeKey')}")
        for e in cb.get("entries", []):
            marker = "▶" if cb.get("started") and e.get("key") == cb.get("activeKey") else " "
            hp_txt = f" HP {e['hp']}/{e['maxHp']}" if e.get("hp") is not None and e.get("maxHp") is not None else (f" HP {e['hp']}" if e.get("hp") is not None else "")
            cond_txt = f" [{', '.join(e['conditions'])}]" if e.get("conditions") else ""
            hid_txt = " [HIDDEN]" if e.get("hidden") else ""
            print(f"  {marker} init={str(e.get('init')):<4} {e['label']:<18}{hp_txt}{cond_txt}{hid_txt}")

    if data.get("events"):
        print(f"\nRecent Events (latestEventId={data['latestEventId']}):")
        for ev in data["events"][-12:]:
            op = ev["op"]
            print(f"  ev#{ev['eventId']} actor={ev['actorId']} {op.get('type')} {json.dumps({k: v for k, v in op.items() if k != 'type'})}")

    if data.get("chat"):
        print("\nRecent Chat:")
        for c in data["chat"][-6:]:
            roll = f" [{c['rollResult']}]" if c.get("rollResult") else ""
            print(f"  {c['senderName']}: {c['message']}{roll}")


def cmd_events(args: argparse.Namespace) -> None:
    data = api_request(
        "GET",
        "/events",
        campaign=args.campaign,
        params={"sinceEventId": args.since},
    )
    print(json.dumps(data, indent=2))


def cmd_scene(args: argparse.Namespace) -> None:
    sub = args.scene_cmd
    if sub == "list":
        print(json.dumps(api_request("GET", "/scenes", campaign=args.campaign), indent=2))
    elif sub == "create":
        body: dict[str, Any] = {"name": args.name, "activate": not args.no_activate}
        if args.grid_size:
            body["grid"] = {"size": args.grid_size}
        print(json.dumps(api_request("POST", "/scenes", campaign=args.campaign, json_body=body), indent=2))
    elif sub == "activate":
        print(json.dumps(api_request("POST", f"/scenes/{args.id}/activate", campaign=args.campaign), indent=2))
    elif sub == "rename":
        print(
            json.dumps(
                api_request("PATCH", f"/scenes/{args.id}", campaign=args.campaign, json_body={"name": args.name}),
                indent=2,
            )
        )
    elif sub == "delete":
        print(json.dumps(api_request("DELETE", f"/scenes/{args.id}", campaign=args.campaign), indent=2))
    elif sub == "apply":
        bp_path = Path(args.file)
        bp = json.loads(bp_path.read_text(encoding="utf-8"))
        scene_ref = args.scene
        if bp.get("sceneName") and bp.get("createScene"):
            created = api_request(
                "POST",
                "/scenes",
                campaign=args.campaign,
                json_body={"name": bp["sceneName"], "activate": True},
            )
            scene_ref = str(created["scene"]["id"])

        if bp.get("mapPath"):
            mpath = Path(bp["mapPath"])
            if not mpath.is_absolute():
                mpath = (bp_path.parent / mpath).resolve()
            api_request(
                "PUT",
                f"/scenes/{scene_ref}/map",
                campaign=args.campaign,
                raw_body=mpath.read_bytes(),
                content_type="application/octet-stream",
            )

        # Resolve playerControl shorthand on tokens
        if isinstance(bp.get("tokens"), list):
            player_uid: int | None = None
            for tok in bp["tokens"]:
                if isinstance(tok, dict) and tok.pop("playerControl", False):
                    if player_uid is None:
                        player_uid = _get_player_user_id(args.campaign)
                    if player_uid is not None:
                        tok["controlledBy"] = [player_uid]

        apply_payload = {
            k: v
            for k, v in bp.items()
            if k
            in (
                "grid",
                "fog",
                "los",
                "lighting",
                "walls",
                "replaceWalls",
                "tokens",
                "replaceTokens",
                "lights",
                "combat",
            )
        }
        res = api_request(
            "POST",
            f"/scenes/{scene_ref}/apply",
            campaign=args.campaign,
            json_body=apply_payload,
        )

        # Optional fog mask operations in blueprint
        fog_ops = bp.get("fogOps")
        if isinstance(fog_ops, list) and fog_ops:
            sc = res["scene"]
            img = _load_or_init_fog_image(str(sc["id"]), args.campaign, default_covered=True)
            for op in fog_ops:
                img = _apply_fog_op(img, sc["grid"], op)
            _upload_fog_image(str(sc["id"]), args.campaign, img, enable_fog=True)

        print(json.dumps(res, indent=2))


def cmd_map(args: argparse.Namespace) -> None:
    mpath = Path(args.path).resolve()
    if not mpath.exists():
        raise VttError(f"Map file not found: {mpath}")
    raw = mpath.read_bytes()
    dims = None
    try:
        with Image.open(io.BytesIO(raw)) as img:
            dims = {"width": img.size[0], "height": img.size[1]}
    except Exception:
        pass
    res = api_request(
        "PUT",
        f"/scenes/{args.scene}/map",
        campaign=args.campaign,
        raw_body=raw,
        content_type="application/octet-stream",
    )
    grid_patch: dict[str, Any] = {}
    if args.grid_size is not None:
        grid_patch["size"] = args.grid_size
    if args.offset_x is not None:
        grid_patch["offsetX"] = args.offset_x
    if args.offset_y is not None:
        grid_patch["offsetY"] = args.offset_y
    if args.grid_visible is not None:
        grid_patch["visible"] = args.grid_visible
    if grid_patch:
        api_request(
            "PATCH",
            f"/scenes/{args.scene}",
            campaign=args.campaign,
            json_body={"grid": grid_patch},
        )
    if dims:
        res["dimensions"] = dims
        if args.grid_size:
            res["gridCells"] = {
                "cols": round(dims["width"] / args.grid_size, 2),
                "rows": round(dims["height"] / args.grid_size, 2),
            }
    print(json.dumps(res, indent=2))


def cmd_grid(args: argparse.Namespace) -> None:
    patch: dict[str, Any] = {}
    if args.size is not None:
        patch["size"] = args.size
    if args.offset_x is not None:
        patch["offsetX"] = args.offset_x
    if args.offset_y is not None:
        patch["offsetY"] = args.offset_y
    if args.visible is not None:
        patch["visible"] = args.visible
    if args.color is not None:
        patch["color"] = args.color
    if args.opacity is not None:
        patch["opacity"] = args.opacity
    res = api_request("PATCH", f"/scenes/{args.scene}", campaign=args.campaign, json_body={"grid": patch})
    print(json.dumps({"ok": True, "grid": res["scene"]["grid"]}, indent=2))


def cmd_token(args: argparse.Namespace) -> None:
    sub = args.token_cmd
    if sub == "add":
        payload: dict[str, Any] = {"label": args.label, "color": args.color}
        if args.px:
            payload["x"] = args.col
            payload["y"] = args.row
        else:
            payload["col"] = args.col
            payload["row"] = args.row
        if args.squares is not None:
            payload["squares"] = args.squares
        if args.size is not None:
            payload["size"] = args.size
        if args.vision is not None:
            payload["vision"] = args.vision
        if args.hidden:
            payload["hidden"] = True
        if args.character_id is not None:
            payload["characterId"] = args.character_id
        if args.avatar_url is not None:
            payload["avatarUrl"] = args.avatar_url
        if args.player_control:
            puid = _get_player_user_id(args.campaign)
            if puid is not None:
                payload["controlledBy"] = [puid]
        res = api_request("POST", f"/scenes/{args.scene}/tokens", campaign=args.campaign, json_body=payload)
        print(json.dumps(res, indent=2))
        return

    state = api_request("GET", "/state", campaign=args.campaign)
    tok = _resolve_token(state, args.target)
    tid = tok["id"]

    if sub == "delete":
        res = api_request("DELETE", f"/scenes/{args.scene}/tokens/{tid}", campaign=args.campaign)
        print(json.dumps(res, indent=2))
        return

    patch: dict[str, Any] = {}
    if sub == "move":
        if args.px:
            patch["x"] = args.col
            patch["y"] = args.row
        else:
            patch["col"] = args.col
            patch["row"] = args.row
    elif sub == "hide":
        patch["hidden"] = True
    elif sub == "reveal":
        patch["hidden"] = False
    elif sub == "update":
        if args.col is not None and args.row is not None:
            if args.px:
                patch["x"] = args.col
                patch["y"] = args.row
            else:
                patch["col"] = args.col
                patch["row"] = args.row
        if args.label is not None:
            patch["label"] = args.label
        if args.color is not None:
            patch["color"] = args.color
        if args.squares is not None:
            patch["squares"] = args.squares
        if args.vision is not None:
            patch["vision"] = None if args.vision == "none" else args.vision
        if args.hidden is not None:
            patch["hidden"] = args.hidden
        if args.rotation is not None:
            patch["rotation"] = args.rotation
        if args.player_control is not None:
            if args.player_control:
                puid = _get_player_user_id(args.campaign)
                patch["controlledBy"] = [puid] if puid is not None else []
            else:
                patch["controlledBy"] = []

    res = api_request("PATCH", f"/scenes/{args.scene}/tokens/{tid}", campaign=args.campaign, json_body=patch)
    print(json.dumps(res, indent=2))


def cmd_walls(args: argparse.Namespace) -> None:
    sub = args.walls_cmd
    if sub in ("add", "door"):
        item: dict[str, Any] = {"type": "door" if sub == "door" else "wall"}
        if args.px:
            item.update({"x1": args.c1, "y1": args.r1, "x2": args.c2, "y2": args.r2})
        else:
            item.update({"c1": args.c1, "r1": args.r1, "c2": args.c2, "r2": args.r2})
        if sub == "add" and args.group:
            item["groupId"] = args.group
        if sub == "door":
            if args.open:
                item["open"] = True
            if args.secret:
                item["secret"] = True
            if args.revealed:
                item["revealed"] = True
        res = api_request("POST", f"/scenes/{args.scene}/walls", campaign=args.campaign, json_body=item)
        print(json.dumps(res, indent=2))
    elif sub == "set":
        walls_data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        payload = (
            {"walls": walls_data, "replace": args.replace}
            if isinstance(walls_data, list)
            else {**walls_data, "replace": args.replace or bool(walls_data.get("replace"))}
        )
        res = api_request("POST", f"/scenes/{args.scene}/walls", campaign=args.campaign, json_body=payload)
        print(json.dumps(res, indent=2))
    elif sub == "toggle-door":
        res = api_request(
            "PATCH", f"/scenes/{args.scene}/walls/{args.id}", campaign=args.campaign, json_body={"toggle": True}
        )
        print(json.dumps(res, indent=2))
    elif sub == "open-door":
        res = api_request(
            "PATCH", f"/scenes/{args.scene}/walls/{args.id}", campaign=args.campaign, json_body={"open": True}
        )
        print(json.dumps(res, indent=2))
    elif sub == "close-door":
        res = api_request(
            "PATCH", f"/scenes/{args.scene}/walls/{args.id}", campaign=args.campaign, json_body={"open": False}
        )
        print(json.dumps(res, indent=2))
    elif sub == "reveal-door":
        res = api_request(
            "PATCH", f"/scenes/{args.scene}/walls/{args.id}", campaign=args.campaign, json_body={"revealed": True}
        )
        print(json.dumps(res, indent=2))
    elif sub == "delete":
        res = api_request("DELETE", f"/scenes/{args.scene}/walls/{args.id}", campaign=args.campaign)
        print(json.dumps(res, indent=2))
    elif sub == "clear":
        res = api_request("DELETE", f"/scenes/{args.scene}/walls", campaign=args.campaign)
        print(json.dumps(res, indent=2))


def cmd_los(args: argparse.Namespace) -> None:
    patch: dict[str, Any] = {"enabled": args.mode == "on"}
    if args.peek is not None:
        patch["peek"] = args.peek
    res = api_request("PATCH", f"/scenes/{args.scene}", campaign=args.campaign, json_body={"los": patch})
    print(json.dumps({"ok": True, "los": res["scene"]["los"]}, indent=2))


def cmd_lighting(args: argparse.Namespace) -> None:
    patch: dict[str, Any] = {}
    if args.enabled is not None:
        patch["enabled"] = args.enabled
    if args.ambient is not None:
        patch["ambient"] = args.ambient
    if args.zones_file is not None:
        patch["zones"] = json.loads(Path(args.zones_file).read_text(encoding="utf-8"))
    res = api_request("PATCH", f"/scenes/{args.scene}", campaign=args.campaign, json_body={"lighting": patch})
    print(json.dumps({"ok": True, "lighting": res["scene"]["lighting"]}, indent=2))


def cmd_light(args: argparse.Namespace) -> None:
    sub = args.light_cmd
    if sub == "add":
        payload: dict[str, Any] = {
            "name": args.name,
            "kind": args.kind,
            "spellLevel": args.spell_level,
            "innerRadiusFt": args.inner,
            "outerRadiusFt": args.outer,
            "color": args.color,
            "enabled": not args.disabled,
        }
        if args.attach:
            state = api_request("GET", "/state", campaign=args.campaign)
            tok = _resolve_token(state, args.attach)
            payload["attachedTokenId"] = tok["id"]
        elif args.col is not None and args.row is not None:
            if args.px:
                payload["x"] = args.col
                payload["y"] = args.row
            else:
                payload["col"] = args.col
                payload["row"] = args.row
        else:
            raise VttError("Provide either --attach TOKEN or --col C --row R")
        res = api_request("POST", f"/scenes/{args.scene}/lights", campaign=args.campaign, json_body=payload)
        print(json.dumps(res, indent=2))
    elif sub == "remove":
        res = api_request("DELETE", f"/scenes/{args.scene}/lights/{args.id}", campaign=args.campaign)
        print(json.dumps(res, indent=2))
    elif sub == "clear":
        res = api_request("PUT", f"/scenes/{args.scene}/lights", campaign=args.campaign, json_body=[])
        print(json.dumps(res, indent=2))
    elif sub == "set":
        lights = json.loads(Path(args.file).read_text(encoding="utf-8"))
        res = api_request("PUT", f"/scenes/{args.scene}/lights", campaign=args.campaign, json_body=lights)
        print(json.dumps(res, indent=2))


def cmd_fog(args: argparse.Namespace) -> None:
    sub = args.fog_cmd
    if sub in ("on", "off"):
        res = api_request(
            "PATCH",
            f"/scenes/{args.scene}",
            campaign=args.campaign,
            json_body={"fog": {"enabled": sub == "on"}},
        )
        print(json.dumps({"ok": True, "fog": res["scene"]["fog"]}, indent=2))
        return

    state = api_request("GET", "/state", campaign=args.campaign)
    sc = state["scene"]
    grid = sc["grid"]
    scene_ref = str(sc["id"]) if args.scene == "active" else args.scene

    if sub == "cover-all":
        w, h = _get_scene_canvas_size(scene_ref, args.campaign)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 255))
        res = _upload_fog_image(scene_ref, args.campaign, img, enable_fog=not args.no_enable)
        print(json.dumps(res, indent=2))
        return

    if sub == "reveal-all":
        w, h = _get_scene_canvas_size(scene_ref, args.campaign)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        res = _upload_fog_image(scene_ref, args.campaign, img, enable_fog=not args.no_enable)
        print(json.dumps(res, indent=2))
        return

    img = _load_or_init_fog_image(scene_ref, args.campaign, default_covered=True)
    op: dict[str, Any] = {"op": sub, "px": bool(getattr(args, "px", False))}
    if sub in ("reveal-rect", "hide-rect"):
        if args.px:
            op.update({"x": args.col, "y": args.row, "w": args.cols, "h": args.rows})
        else:
            op.update({"col": args.col, "row": args.row, "cols": args.cols, "rows": args.rows})
    elif sub in ("reveal-circle", "hide-circle"):
        if args.px:
            op.update({"x": args.col, "y": args.row, "radius": args.radius_px or args.radius_ft})
        else:
            op.update({"col": args.col, "row": args.row, "radiusFt": args.radius_ft})
    elif sub in ("reveal-poly", "hide-poly"):
        pts = []
        for pair in args.points.replace(";", " ").split():
            xs, ys = pair.split(",")
            pts.append([float(xs), float(ys)])
        op["points"] = pts

    img = _apply_fog_op(img, grid, op)
    res = _upload_fog_image(scene_ref, args.campaign, img, enable_fog=not args.no_enable)
    print(json.dumps(res, indent=2))


def cmd_ping(args: argparse.Namespace) -> None:
    payload: dict[str, Any] = {"label": args.label, "color": args.color}
    if args.px:
        payload["x"] = args.col
        payload["y"] = args.row
    else:
        payload["col"] = args.col
        payload["row"] = args.row
    print(json.dumps(api_request("POST", "/ping", campaign=args.campaign, json_body=payload), indent=2))


def cmd_chat(args: argparse.Namespace) -> None:
    payload = {"senderName": args.sender, "message": args.message, "rollResult": args.roll}
    print(json.dumps(api_request("POST", "/chat", campaign=args.campaign, json_body=payload), indent=2))


def cmd_templates(args: argparse.Namespace) -> None:
    if args.templates_cmd == "clear":
        print(json.dumps(api_request("PUT", "/templates", campaign=args.campaign, json_body=[]), indent=2))
    else:
        data = json.loads(Path(args.file).read_text(encoding="utf-8"))
        print(json.dumps(api_request("PUT", "/templates", campaign=args.campaign, json_body=data), indent=2))


def cmd_party(args: argparse.Namespace) -> None:
    if args.party_cmd == "list":
        data = api_request("GET", "/characters", campaign=args.campaign)
        summary = [
            {
                "id": c["id"],
                "name": c["name"],
                "category": c["category"],
                "ownerId": c["ownerId"],
                "avatarUrl": c["data"].get("avatarUrl"),
                "senses": c["data"].get("senses"),
            }
            for c in data["characters"]
        ]
        print(json.dumps({"campaignId": data["campaignId"], "characters": summary}, indent=2))
        return

    ensured = api_request("POST", "/ensure-campaign", campaign=args.campaign, json_body={"name": args.campaign})
    player_uid = ensured["playerUser"]["id"] if ensured.get("playerUser") else ensured["gmUser"]["id"]
    gm_uid = ensured["gmUser"]["id"]

    files = [
        (Path(args.finn), player_uid, "pc"),
        (Path(args.rose), gm_uid, "pc"),
        (Path(args.lilly), gm_uid, "pc"),
        (Path(args.roscoe), gm_uid, "pc"),
    ]
    imported = []
    for fpath, owner_id, cat in files:
        if not fpath.is_absolute():
            fpath = (ROOT / fpath).resolve()
        if not fpath.exists():
            raise VttError(f"Portfolio file not found: {fpath}")
        res = api_request(
            "POST",
            "/characters/import-herolab",
            campaign=args.campaign,
            params={
                "filename": fpath.name,
                "category": cat,
                "ownerId": owner_id,
                "replaceByName": "true",
            },
            raw_body=fpath.read_bytes(),
            content_type="application/octet-stream",
        )
        for ch in res.get("characters", []):
            imported.append(
                {
                    "id": ch["id"],
                    "name": ch["name"],
                    "category": ch["category"],
                    "ownerId": ch["ownerId"],
                    "file": fpath.name,
                }
            )
    print(json.dumps({"ok": True, "campaign": ensured["campaign"], "imported": imported}, indent=2))


def cmd_bestiary(args: argparse.Namespace) -> None:
    if args.bestiary_cmd == "search":
        res = api_request(
            "GET", "/bestiary/search", campaign=args.campaign, params={"q": args.query, "limit": args.limit}
        )
        print(json.dumps(res, indent=2))
    elif args.bestiary_cmd == "import":
        body: dict[str, Any] = {"category": args.category}
        if args.rule_id is not None:
            body["ruleId"] = args.rule_id
        else:
            body["name"] = args.name
        res = api_request("POST", "/characters/import-bestiary", campaign=args.campaign, json_body=body)
        ch = res["character"]
        print(json.dumps({"ok": True, "id": ch["id"], "name": ch["name"], "category": ch["category"]}, indent=2))


def cmd_combat(args: argparse.Namespace) -> None:
    sub = args.combat_cmd
    if sub == "show":
        print(json.dumps(api_request("GET", f"/scenes/{args.scene}/combat", campaign=args.campaign), indent=2))
    elif sub == "set":
        if args.file:
            payload = json.loads(Path(args.file).read_text(encoding="utf-8"))
        elif args.entries_json:
            raw = json.loads(args.entries_json)
            payload = {"entries": raw} if isinstance(raw, list) else raw
        else:
            raise VttError("Provide --file JSON_PATH or --entries JSON")
        if args.sort:
            payload["sort"] = True
        if args.round is not None:
            payload["round"] = args.round
        if args.started is not None:
            payload["started"] = args.started
        res = api_request("PUT", f"/scenes/{args.scene}/combat", campaign=args.campaign, json_body=payload)
        if args.start:
            res = api_request(
                "POST",
                f"/scenes/{args.scene}/combat/start",
                campaign=args.campaign,
                json_body={"focusCamera": args.focus, "sort": args.sort},
            )
        print(json.dumps(res, indent=2))
    elif sub == "start":
        res = api_request(
            "POST",
            f"/scenes/{args.scene}/combat/start",
            campaign=args.campaign,
            json_body={"focusCamera": args.focus, "sort": not args.no_sort},
        )
        print(json.dumps(res, indent=2))
    elif sub == "next":
        res = api_request(
            "POST",
            f"/scenes/{args.scene}/combat/next",
            campaign=args.campaign,
            json_body={"focusCamera": args.focus},
        )
        print(json.dumps(res, indent=2))
    elif sub == "end":
        res = api_request("POST", f"/scenes/{args.scene}/combat/end", campaign=args.campaign, json_body={})
        print(json.dumps(res, indent=2))


def cmd_camera(args: argparse.Namespace) -> None:
    payload: dict[str, Any] = {"targetRole": args.role}
    if args.token:
        payload["token"] = args.token
    elif args.col is not None and args.row is not None:
        if args.px:
            payload["x"] = args.col
            payload["y"] = args.row
        else:
            payload["col"] = args.col
            payload["row"] = args.row
    else:
        raise VttError("Provide --token ID_OR_LABEL or --col C --row R")
    if args.zoom is not None:
        payload["zoom"] = args.zoom
    print(json.dumps(api_request("POST", "/camera/focus", campaign=args.campaign, json_body=payload), indent=2))


def cmd_atlas_link(args: argparse.Namespace) -> None:
    scene_id: int | None = None if args.scene_id.lower() in ("null", "none", "clear") else int(args.scene_id)
    snippet = "@atlas " + json.dumps({"sites": {args.site_id: {"sceneId": scene_id}}}, separators=(",", ":"))
    print(
        json.dumps(
            {
                "siteId": args.site_id,
                "sceneId": scene_id,
                "vttUrl": f"{VTT_UI_URL}/?scene={scene_id}" if scene_id else None,
                "atlasLine": snippet,
            },
            indent=2,
        )
    )


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Arena VTT GM Controller for Kingmaker")
    p.add_argument("--campaign", default=DEFAULT_CAMPAIGN, help="VTT campaign name (default: Kingmaker)")
    p.add_argument("--scene", default="active", help="Scene ID or 'active'")
    sub = p.add_subparsers(dest="command", required=True)

    # launch / serve / stop
    s_launch = sub.add_parser("launch", help="Start Arena VTT, ensure campaign, open browser")
    s_launch.add_argument("--no-browser", action="store_true")
    s_launch.add_argument("--player-user", default="players")
    s_launch.set_defaults(func=cmd_launch)

    s_serve = sub.add_parser("serve", help="Launch Arena VTT and stay alive in foreground (for daemon tools)")
    s_serve.add_argument("--no-browser", action="store_true")
    s_serve.add_argument("--player-user", default="players")
    s_serve.set_defaults(func=cmd_serve)

    s_stop = sub.add_parser("stop", help="Stop Arena VTT background processes")
    s_stop.set_defaults(func=cmd_stop)

    # state / events
    s_state = sub.add_parser("state", help="Read active scene board state in grid coordinates")
    s_state.add_argument("--since-event", type=int, default=0)
    s_state.add_argument("--chat-limit", type=int, default=10)
    s_state.add_argument("--json", action="store_true")
    s_state.set_defaults(func=cmd_state)

    s_ev = sub.add_parser("events", help="Read recent player/scene events")
    s_ev.add_argument("--since", type=int, default=0)
    s_ev.set_defaults(func=cmd_events)

    # scene
    s_scene = sub.add_parser("scene", help="Manage scenes")
    ss = s_scene.add_subparsers(dest="scene_cmd", required=True)
    ss.add_parser("list")
    sc_create = ss.add_parser("create")
    sc_create.add_argument("name")
    sc_create.add_argument("--no-activate", action="store_true")
    sc_create.add_argument("--grid-size", type=int)
    sc_act = ss.add_parser("activate")
    sc_act.add_argument("id")
    sc_ren = ss.add_parser("rename")
    sc_ren.add_argument("id")
    sc_ren.add_argument("name")
    sc_del = ss.add_parser("delete")
    sc_del.add_argument("id")
    sc_app = ss.add_parser("apply", help="Apply full JSON encounter blueprint atomically")
    sc_app.add_argument("file")
    s_scene.set_defaults(func=cmd_scene)

    # map / grid
    s_map = sub.add_parser("map", help="Upload map image to scene")
    sm = s_map.add_subparsers(dest="map_cmd", required=True)
    sm_up = sm.add_parser("upload")
    sm_up.add_argument("path")
    sm_up.add_argument("--grid-size", type=int)
    sm_up.add_argument("--offset-x", type=float)
    sm_up.add_argument("--offset-y", type=float)
    sm_up.add_argument("--grid-visible", type=parse_bool)
    s_map.set_defaults(func=cmd_map)

    s_grid = sub.add_parser("grid", help="Configure scene grid")
    s_grid.add_argument("--size", type=int)
    s_grid.add_argument("--offset-x", type=float)
    s_grid.add_argument("--offset-y", type=float)
    s_grid.add_argument("--visible", type=parse_bool)
    s_grid.add_argument("--color")
    s_grid.add_argument("--opacity", type=float)
    s_grid.set_defaults(func=cmd_grid)

    # token
    s_tok = sub.add_parser("token", help="Manage scene tokens")
    st = s_tok.add_subparsers(dest="token_cmd", required=True)
    st_add = st.add_parser("add")
    st_add.add_argument("--label", required=True)
    st_add.add_argument("--col", type=float, required=True)
    st_add.add_argument("--row", type=float, required=True)
    st_add.add_argument("--px", action="store_true")
    st_add.add_argument("--squares", type=int)
    st_add.add_argument("--size", type=int)
    st_add.add_argument("--color", default="#10b981")
    st_add.add_argument("--vision", choices=["auto", "normal", "low-light", "darkvision"])
    st_add.add_argument("--character-id", type=int)
    st_add.add_argument("--avatar-url")
    st_add.add_argument("--player-control", action="store_true")
    st_add.add_argument("--hidden", action="store_true")

    st_mv = st.add_parser("move")
    st_mv.add_argument("target", help="Token ID or label")
    st_mv.add_argument("--col", type=float, required=True)
    st_mv.add_argument("--row", type=float, required=True)
    st_mv.add_argument("--px", action="store_true")

    st_up = st.add_parser("update")
    st_up.add_argument("target")
    st_up.add_argument("--col", type=float)
    st_up.add_argument("--row", type=float)
    st_up.add_argument("--px", action="store_true")
    st_up.add_argument("--label")
    st_up.add_argument("--color")
    st_up.add_argument("--squares", type=int)
    st_up.add_argument("--vision", choices=["auto", "normal", "low-light", "darkvision", "none"])
    st_up.add_argument("--hidden", type=parse_bool)
    st_up.add_argument("--rotation", type=float)
    st_up.add_argument("--player-control", type=parse_bool)

    st_hi = st.add_parser("hide")
    st_hi.add_argument("target")
    st_re = st.add_parser("reveal")
    st_re.add_argument("target")
    st_de = st.add_parser("delete")
    st_de.add_argument("target")
    s_tok.set_defaults(func=cmd_token)

    # walls & doors
    s_w = sub.add_parser("walls", help="Manage LoS walls, doors, and secret doors")
    sw = s_w.add_subparsers(dest="walls_cmd", required=True)
    sw_add = sw.add_parser("add")
    sw_add.add_argument("--c1", type=float, required=True)
    sw_add.add_argument("--r1", type=float, required=True)
    sw_add.add_argument("--c2", type=float, required=True)
    sw_add.add_argument("--r2", type=float, required=True)
    sw_add.add_argument("--px", action="store_true")
    sw_add.add_argument("--group")

    sw_door = sw.add_parser("door")
    sw_door.add_argument("--c1", type=float, required=True)
    sw_door.add_argument("--r1", type=float, required=True)
    sw_door.add_argument("--c2", type=float, required=True)
    sw_door.add_argument("--r2", type=float, required=True)
    sw_door.add_argument("--px", action="store_true")
    sw_door.add_argument("--open", action="store_true")
    sw_door.add_argument("--secret", action="store_true")
    sw_door.add_argument("--revealed", action="store_true")

    sw_set = sw.add_parser("set")
    sw_set.add_argument("file")
    sw_set.add_argument("--replace", action="store_true")
    for act in ("toggle-door", "open-door", "close-door", "reveal-door", "delete"):
        a = sw.add_parser(act)
        a.add_argument("id", type=int)
    sw.add_parser("clear")
    s_w.set_defaults(func=cmd_walls)

    # los
    s_los = sub.add_parser("los", help="Enable/disable Line of Sight")
    s_los.add_argument("mode", choices=["on", "off"])
    s_los.add_argument("--peek", type=parse_bool)
    s_los.set_defaults(func=cmd_los)

    # lighting & lights
    s_lgt = sub.add_parser("lighting", help="Configure scene ambient lighting and zones")
    s_lgt.add_argument("--enabled", type=parse_bool)
    s_lgt.add_argument("--ambient", choices=["bright", "normal", "dim", "darkness"])
    s_lgt.add_argument("--zones-file")
    s_lgt.set_defaults(func=cmd_lighting)

    s_li = sub.add_parser("light", help="Manage light/darkness sources")
    sl = s_li.add_subparsers(dest="light_cmd", required=True)
    sl_add = sl.add_parser("add")
    sl_add.add_argument("--name", default="Torch")
    sl_add.add_argument("--attach", help="Token ID or label to attach light to")
    sl_add.add_argument("--col", type=float)
    sl_add.add_argument("--row", type=float)
    sl_add.add_argument("--px", action="store_true")
    sl_add.add_argument("--inner", type=float, default=20.0)
    sl_add.add_argument("--outer", type=float, default=40.0)
    sl_add.add_argument("--color", default="#ffcf70")
    sl_add.add_argument("--kind", choices=["mundane", "light-spell", "darkness-spell"], default="mundane")
    sl_add.add_argument("--spell-level", type=int, default=0)
    sl_add.add_argument("--disabled", action="store_true")
    sl_rm = sl.add_parser("remove")
    sl_rm.add_argument("id", type=int)
    sl.add_parser("clear")
    sl_set = sl.add_parser("set")
    sl_set.add_argument("file")
    s_li.set_defaults(func=cmd_light)

    # fog
    s_fog = sub.add_parser("fog", help="Control Fog of War and raster fog mask")
    sf = s_fog.add_subparsers(dest="fog_cmd", required=True)
    sf.add_parser("on")
    sf.add_parser("off")
    for act in ("cover-all", "reveal-all"):
        a = sf.add_parser(act)
        a.add_argument("--no-enable", action="store_true")
    for act in ("reveal-rect", "hide-rect"):
        a = sf.add_parser(act)
        a.add_argument("--col", type=float, required=True)
        a.add_argument("--row", type=float, required=True)
        a.add_argument("--cols", type=float, required=True)
        a.add_argument("--rows", type=float, required=True)
        a.add_argument("--px", action="store_true")
        a.add_argument("--no-enable", action="store_true")
    for act in ("reveal-circle", "hide-circle"):
        a = sf.add_parser(act)
        a.add_argument("--col", type=float, required=True)
        a.add_argument("--row", type=float, required=True)
        a.add_argument("--radius-ft", type=float, default=30.0)
        a.add_argument("--radius-px", type=float)
        a.add_argument("--px", action="store_true")
        a.add_argument("--no-enable", action="store_true")
    for act in ("reveal-poly", "hide-poly"):
        a = sf.add_parser(act)
        a.add_argument("--points", required=True, help='Space-separated "c,r" pairs, e.g. "2,2 8,2 8,6 2,6"')
        a.add_argument("--px", action="store_true")
        a.add_argument("--no-enable", action="store_true")
    s_fog.set_defaults(func=cmd_fog)

    # ping, chat, templates
    s_ping = sub.add_parser("ping", help="Ping a grid square on the map")
    s_ping.add_argument("--col", type=float, required=True)
    s_ping.add_argument("--row", type=float, required=True)
    s_ping.add_argument("--px", action="store_true")
    s_ping.add_argument("--label", default="GM")
    s_ping.add_argument("--color", default="#facc15")
    s_ping.set_defaults(func=cmd_ping)

    s_chat = sub.add_parser("chat", help="Send a chat message or roll receipt to VTT")
    s_chat.add_argument("message")
    s_chat.add_argument("--sender", default="GM")
    s_chat.add_argument("--roll")
    s_chat.set_defaults(func=cmd_chat)

    s_tpl = sub.add_parser("templates", help="Sync or clear AoE templates")
    stpl = s_tpl.add_subparsers(dest="templates_cmd", required=True)
    stpl.add_parser("clear")
    stpl_s = stpl.add_parser("set")
    stpl_s.add_argument("file")
    s_tpl.set_defaults(func=cmd_templates)

    # party & bestiary
    s_pty = sub.add_parser("party", help="Import or list Kingmaker party characters")
    sp = s_pty.add_subparsers(dest="party_cmd", required=True)
    sp.add_parser("list")
    sp_imp = sp.add_parser("import")
    sp_imp.add_argument("--finn", default="finn4.por")
    sp_imp.add_argument("--rose", default="Rose.por")
    sp_imp.add_argument("--lilly", default="Lilly.por")
    sp_imp.add_argument("--roscoe", default="Roscoe.por")
    s_pty.set_defaults(func=cmd_party)

    s_best = sub.add_parser("bestiary", help="Search or import PF1e bestiary monsters")
    sb = s_best.add_subparsers(dest="bestiary_cmd", required=True)
    sb_s = sb.add_parser("search")
    sb_s.add_argument("query")
    sb_s.add_argument("--limit", type=int, default=10)
    sb_i = sb.add_parser("import")
    sb_i.add_argument("name", nargs="?")
    sb_i.add_argument("--rule-id", type=int)
    sb_i.add_argument("--category", choices=["mob", "npc"], default="mob")
    s_best.set_defaults(func=cmd_bestiary)

    # combat tracker
    s_cb = sub.add_parser("combat", help="Manage server-synced Combat Tracker")
    scb = s_cb.add_subparsers(dest="combat_cmd", required=True)
    scb.add_parser("show")
    scb_set = scb.add_parser("set")
    scb_set.add_argument("--file", help="Path to combat JSON payload")
    scb_set.add_argument("--entries", dest="entries_json", help="Inline JSON array/object of entries")
    scb_set.add_argument("--sort", action="store_true")
    scb_set.add_argument("--round", type=int)
    scb_set.add_argument("--started", type=parse_bool)
    scb_set.add_argument("--start", action="store_true", help="Immediately start combat after setting")
    scb_set.add_argument("--focus", action="store_true", help="Focus camera on active combatant")
    scb_st = scb.add_parser("start")
    scb_st.add_argument("--focus", action="store_true")
    scb_st.add_argument("--no-sort", action="store_true")
    scb_nx = scb.add_parser("next")
    scb_nx.add_argument("--focus", action="store_true")
    scb.add_parser("end")
    s_cb.set_defaults(func=cmd_combat)

    # camera focus
    s_cam = sub.add_parser("camera", help="Focus player/GM VTT camera")
    scam = s_cam.add_subparsers(dest="cam_cmd", required=True)
    scam_f = scam.add_parser("focus")
    scam_f.add_argument("--token", help="Token ID or label")
    scam_f.add_argument("--col", type=float)
    scam_f.add_argument("--row", type=float)
    scam_f.add_argument("--px", action="store_true")
    scam_f.add_argument("--zoom", type=float)
    scam_f.add_argument("--role", choices=["all", "player", "gm"], default="all")
    s_cam.set_defaults(func=cmd_camera)

    # atlas sceneId helper
    s_atl = sub.add_parser("atlas-link", help="Generate validated @atlas line linking a site to a VTT sceneId")
    s_atl.add_argument("site_id")
    s_atl.add_argument("scene_id", help="Positive integer sceneId, or 'null' to unlink")
    s_atl.set_defaults(func=cmd_atlas_link)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except VttError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
