"""Standalone MCP (Model Context Protocol) server for Arena VTT + Kingmaker Map Extractor.

Zero external MCP SDK dependency — speaks standard MCP JSON-RPC 2.0 over stdio
(supporting newline-delimited JSON as well as Content-Length framing).

Run directly via your MCP client config (see mcp-vtt-config.example.json):
    python C:/Users/horst/Documents/aikingmaker/vtt_mcp.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Any

from PIL import Image

import extract_map
import vtt_ctl

SERVER_INFO = {
    "name": "kingmaker-arena-vtt",
    "version": "2.0.0",
}
PROTOCOL_VERSION = "2024-11-05"


def _camp(args: dict[str, Any]) -> str:
    return str(args.get("campaign") or vtt_ctl.DEFAULT_CAMPAIGN)


def _scene(args: dict[str, Any]) -> str:
    return str(args.get("scene") or "active")


def _tool_vtt_launch(args: dict[str, Any]) -> Any:
    campaign = _camp(args)
    no_browser = bool(args.get("noBrowser", False))
    player_user = str(args.get("playerUser") or "players")
    started_now = False

    if not vtt_ctl._server_healthy() or not vtt_ctl._ui_healthy():
        start_script = vtt_ctl.VTT_ROOT / "scripts" / "start.mjs"
        proc = subprocess.run(
            ["node", str(start_script)],
            cwd=str(vtt_ctl.VTT_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            raise vtt_ctl.VttError(f"Failed to start Arena VTT: {proc.stdout}\n{proc.stderr}")
        started_now = True

    deadline = time.time() + 15.0
    while time.time() < deadline:
        if vtt_ctl._server_healthy() and vtt_ctl.TOKEN_FILE.exists():
            break
        time.sleep(0.25)

    ensured = vtt_ctl.api_request(
        "POST",
        "/ensure-campaign",
        campaign=campaign,
        json_body={"name": campaign, "playerUsername": player_user},
    )
    open_url = vtt_ctl.VTT_UI_URL if vtt_ctl._ui_healthy() else vtt_ctl.VTT_SERVER_URL
    if not no_browser:
        webbrowser.open(open_url)
    return {
        "ok": True,
        "startedNow": started_now,
        "serverUrl": vtt_ctl.VTT_SERVER_URL,
        "uiUrl": open_url,
        "campaign": ensured["campaign"],
        "gmUser": ensured["gmUser"],
        "playerUser": ensured["playerUser"],
    }


def _tool_vtt_get_state(args: dict[str, Any]) -> Any:
    return vtt_ctl.api_request(
        "GET",
        "/state",
        campaign=_camp(args),
        params={
            "sinceEventId": args.get("sinceEventId", 0),
            "chatLimit": args.get("chatLimit", 12),
        },
    )


def _tool_vtt_get_events(args: dict[str, Any]) -> Any:
    return vtt_ctl.api_request(
        "GET",
        "/events",
        campaign=_camp(args),
        params={"sinceEventId": args.get("sinceEventId", 0)},
    )


def _tool_vtt_list_scenes(args: dict[str, Any]) -> Any:
    return vtt_ctl.api_request("GET", "/scenes", campaign=_camp(args))


def _tool_vtt_manage_scene(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    if action == "create":
        body: dict[str, Any] = {
            "name": str(args.get("name") or f"Scene {int(time.time())}"),
            "activate": bool(args.get("activate", True)),
        }
        if args.get("gridSize"):
            body["grid"] = {"size": int(args["gridSize"])}
        return vtt_ctl.api_request("POST", "/scenes", campaign=camp, json_body=body)
    sid = str(args["sceneId"])
    if action == "activate":
        return vtt_ctl.api_request("POST", f"/scenes/{sid}/activate", campaign=camp)
    if action == "rename":
        return vtt_ctl.api_request(
            "PATCH", f"/scenes/{sid}", campaign=camp, json_body={"name": str(args["name"])}
        )
    if action == "delete":
        return vtt_ctl.api_request("DELETE", f"/scenes/{sid}", campaign=camp)
    raise vtt_ctl.VttError(f"Unknown scene action: {action}")


def _tool_vtt_apply_blueprint(args: dict[str, Any]) -> Any:
    camp = _camp(args)
    bp = dict(args["blueprint"])
    scene_ref = _scene(args)

    if bp.get("sceneName") and bp.get("createScene"):
        created = vtt_ctl.api_request(
            "POST",
            "/scenes",
            campaign=camp,
            json_body={"name": bp["sceneName"], "activate": True},
        )
        scene_ref = str(created["scene"]["id"])

    if bp.get("mapPath"):
        mpath = Path(str(bp["mapPath"]))
        if not mpath.is_absolute():
            mpath = (vtt_ctl.ROOT / mpath).resolve()
        vtt_ctl.api_request(
            "PUT",
            f"/scenes/{scene_ref}/map",
            campaign=camp,
            raw_body=mpath.read_bytes(),
            content_type="application/octet-stream",
        )

    if isinstance(bp.get("tokens"), list):
        puid: int | None = None
        for tok in bp["tokens"]:
            if isinstance(tok, dict) and tok.pop("playerControl", False):
                if puid is None:
                    puid = vtt_ctl._get_player_user_id(camp)
                if puid is not None:
                    tok["controlledBy"] = [puid]

    apply_keys = (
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
    res = vtt_ctl.api_request(
        "POST",
        f"/scenes/{scene_ref}/apply",
        campaign=camp,
        json_body={k: bp[k] for k in apply_keys if k in bp},
    )

    fog_ops = bp.get("fogOps")
    if isinstance(fog_ops, list) and fog_ops:
        sc = res["scene"]
        img = vtt_ctl._load_or_init_fog_image(str(sc["id"]), camp, default_covered=True)
        for op in fog_ops:
            img = vtt_ctl._apply_fog_op(img, sc["grid"], op)
        vtt_ctl._upload_fog_image(str(sc["id"]), camp, img, enable_fog=True)
    return res


def _tool_vtt_upload_map(args: dict[str, Any]) -> Any:
    camp = _camp(args)
    sc = _scene(args)
    mpath = Path(str(args["path"]))
    if not mpath.is_absolute():
        mpath = (vtt_ctl.ROOT / mpath).resolve()
    raw = mpath.read_bytes()
    res = vtt_ctl.api_request(
        "PUT",
        f"/scenes/{sc}/map",
        campaign=camp,
        raw_body=raw,
        content_type="application/octet-stream",
    )
    grid_patch = {
        k: args[k2]
        for k, k2 in (
            ("size", "gridSize"),
            ("offsetX", "offsetX"),
            ("offsetY", "offsetY"),
            ("visible", "gridVisible"),
        )
        if k2 in args and args[k2] is not None
    }
    if grid_patch:
        vtt_ctl.api_request("PATCH", f"/scenes/{sc}", campaign=camp, json_body={"grid": grid_patch})
    return res


def _tool_vtt_configure_scene(args: dict[str, Any]) -> Any:
    body = {k: args[k] for k in ("grid", "fog", "los", "lighting", "camera", "name") if k in args}
    return vtt_ctl.api_request("PATCH", f"/scenes/{_scene(args)}", campaign=_camp(args), json_body=body)


def _tool_vtt_manage_tokens(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    sc = _scene(args)
    if action == "add":
        toks = args.get("tokens")
        if isinstance(toks, list):
            puid: int | None = None
            cleaned = []
            for t in toks:
                item = dict(t)
                if item.pop("playerControl", False):
                    if puid is None:
                        puid = vtt_ctl._get_player_user_id(camp)
                    if puid is not None:
                        item["controlledBy"] = [puid]
                cleaned.append(item)
            return vtt_ctl.api_request("POST", f"/scenes/{sc}/tokens", campaign=camp, json_body=cleaned)
        item = dict(args.get("token") or {})
        if item.pop("playerControl", False):
            puid = vtt_ctl._get_player_user_id(camp)
            if puid is not None:
                item["controlledBy"] = [puid]
        return vtt_ctl.api_request("POST", f"/scenes/{sc}/tokens", campaign=camp, json_body=item)

    state = vtt_ctl.api_request("GET", "/state", campaign=camp)
    tok = vtt_ctl._resolve_token(state, str(args["target"]))
    tid = tok["id"]
    if action == "delete":
        return vtt_ctl.api_request("DELETE", f"/scenes/{sc}/tokens/{tid}", campaign=camp)
    patch = dict(args.get("patch") or {})
    if action == "hide":
        patch["hidden"] = True
    elif action == "reveal":
        patch["hidden"] = False
    if "playerControl" in patch:
        pc = bool(patch.pop("playerControl"))
        puid = vtt_ctl._get_player_user_id(camp) if pc else None
        patch["controlledBy"] = [puid] if puid is not None else []
    return vtt_ctl.api_request("PATCH", f"/scenes/{sc}/tokens/{tid}", campaign=camp, json_body=patch)


def _tool_vtt_manage_walls(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    sc = _scene(args)
    if action in ("add", "replace"):
        walls = args.get("walls")
        if not isinstance(walls, list):
            walls = [args["wall"]]
        return vtt_ctl.api_request(
            "POST",
            f"/scenes/{sc}/walls",
            campaign=camp,
            json_body={"walls": walls, "replace": action == "replace"},
        )
    if action == "clear":
        return vtt_ctl.api_request("DELETE", f"/scenes/{sc}/walls", campaign=camp)
    wid = int(args["wallId"])
    if action == "delete":
        return vtt_ctl.api_request("DELETE", f"/scenes/{sc}/walls/{wid}", campaign=camp)
    patch: dict[str, Any] = dict(args.get("patch") or {})
    if action == "toggle-door":
        patch["toggle"] = True
    elif action == "open-door":
        patch["open"] = True
    elif action == "close-door":
        patch["open"] = False
    elif action == "reveal-door":
        patch["revealed"] = True
    return vtt_ctl.api_request("PATCH", f"/scenes/{sc}/walls/{wid}", campaign=camp, json_body=patch)


def _tool_vtt_manage_lights(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    sc = _scene(args)
    if action == "add":
        light = dict(args["light"])
        if light.get("attach"):
            state = vtt_ctl.api_request("GET", "/state", campaign=camp)
            tok = vtt_ctl._resolve_token(state, str(light.pop("attach")))
            light["attachedTokenId"] = tok["id"]
        return vtt_ctl.api_request("POST", f"/scenes/{sc}/lights", campaign=camp, json_body=light)
    if action == "set":
        return vtt_ctl.api_request("PUT", f"/scenes/{sc}/lights", campaign=camp, json_body=args.get("lights", []))
    if action == "clear":
        return vtt_ctl.api_request("PUT", f"/scenes/{sc}/lights", campaign=camp, json_body=[])
    if action == "remove":
        return vtt_ctl.api_request("DELETE", f"/scenes/{sc}/lights/{int(args['lightId'])}", campaign=camp)
    raise vtt_ctl.VttError(f"Unknown light action: {action}")


def _tool_vtt_update_fog(args: dict[str, Any]) -> Any:
    camp = _camp(args)
    sc_arg = _scene(args)
    if "enabled" in args and not args.get("ops"):
        return vtt_ctl.api_request(
            "PATCH", f"/scenes/{sc_arg}", campaign=camp, json_body={"fog": {"enabled": bool(args["enabled"])}}
        )
    state = vtt_ctl.api_request("GET", "/state", campaign=camp)
    sc = state["scene"]
    sid = str(sc["id"]) if sc_arg == "active" else sc_arg
    ops = list(args.get("ops") or [])
    if not ops:
        raise vtt_ctl.VttError("Provide ops array or enabled boolean")
    if ops[0].get("op") == "cover-all":
        w, h = vtt_ctl._get_scene_canvas_size(sid, camp)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 255))
        ops = ops[1:]
    elif ops[0].get("op") == "reveal-all":
        w, h = vtt_ctl._get_scene_canvas_size(sid, camp)
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ops = ops[1:]
    else:
        img = vtt_ctl._load_or_init_fog_image(sid, camp, default_covered=True)
    for op in ops:
        img = vtt_ctl._apply_fog_op(img, sc["grid"], op)
    enable_fog = bool(args.get("enabled", True))
    return vtt_ctl._upload_fog_image(sid, camp, img, enable_fog=enable_fog)


def _tool_vtt_manage_combat(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    sc = _scene(args)
    if action == "show":
        return vtt_ctl.api_request("GET", f"/scenes/{sc}/combat", campaign=camp)
    if action == "set":
        res = vtt_ctl.api_request("PUT", f"/scenes/{sc}/combat", campaign=camp, json_body=args["combat"])
        if args.get("start"):
            res = vtt_ctl.api_request(
                "POST",
                f"/scenes/{sc}/combat/start",
                campaign=camp,
                json_body={"focusCamera": bool(args.get("focusCamera", False))},
            )
        return res
    if action == "start":
        return vtt_ctl.api_request(
            "POST",
            f"/scenes/{sc}/combat/start",
            campaign=camp,
            json_body={"focusCamera": bool(args.get("focusCamera", False)), "sort": bool(args.get("sort", True))},
        )
    if action == "next":
        return vtt_ctl.api_request(
            "POST",
            f"/scenes/{sc}/combat/next",
            campaign=camp,
            json_body={"focusCamera": bool(args.get("focusCamera", False))},
        )
    if action == "end":
        return vtt_ctl.api_request("POST", f"/scenes/{sc}/combat/end", campaign=camp, json_body={})
    raise vtt_ctl.VttError(f"Unknown combat action: {action}")


def _tool_vtt_focus_camera(args: dict[str, Any]) -> Any:
    body = {k: args[k] for k in ("token", "col", "row", "x", "y", "zoom", "targetRole") if k in args}
    return vtt_ctl.api_request("POST", "/camera/focus", campaign=_camp(args), json_body=body)


def _tool_vtt_ping_and_chat(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    if action == "ping":
        body = {k: args[k] for k in ("col", "row", "x", "y", "label", "color") if k in args}
        return vtt_ctl.api_request("POST", "/ping", campaign=camp, json_body=body)
    if action == "chat":
        return vtt_ctl.api_request(
            "POST",
            "/chat",
            campaign=camp,
            json_body={
                "senderName": str(args.get("sender") or "GM"),
                "message": str(args["message"]),
                "rollResult": args.get("rollResult"),
            },
        )
    if action == "templates":
        return vtt_ctl.api_request("PUT", "/templates", campaign=camp, json_body=args.get("templates", []))
    raise vtt_ctl.VttError(f"Unknown action: {action}")


def _tool_vtt_party_and_bestiary(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    camp = _camp(args)
    if action == "list-characters":
        return vtt_ctl.api_request("GET", "/characters", campaign=camp)
    if action == "search-bestiary":
        return vtt_ctl.api_request(
            "GET",
            "/bestiary/search",
            campaign=camp,
            params={"q": str(args["query"]), "limit": int(args.get("limit", 10))},
        )
    if action == "import-bestiary":
        body: dict[str, Any] = {"category": str(args.get("category") or "mob")}
        if args.get("ruleId") is not None:
            body["ruleId"] = int(args["ruleId"])
        else:
            body["name"] = str(args["name"])
        return vtt_ctl.api_request("POST", "/characters/import-bestiary", campaign=camp, json_body=body)
    if action == "atlas-link":
        sid = args.get("sceneId")
        snippet = "@atlas " + json.dumps({"sites": {str(args["siteId"]): {"sceneId": sid}}}, separators=(",", ":"))
        return {
            "siteId": args["siteId"],
            "sceneId": sid,
            "vttUrl": f"{vtt_ctl.VTT_UI_URL}/?scene={sid}" if sid else None,
            "atlasLine": snippet,
        }
    raise vtt_ctl.VttError(f"Unknown action: {action}")


def _tool_km_list_pdf_maps(args: dict[str, Any]) -> Any:
    if not args.get("volume"):
        vols = extract_map.discover_volumes()
        return {"volumes": {k: str(v) for k, v in vols.items()}}
    return extract_map.list_pdf_maps(
        str(args["volume"]),
        page=int(args["page"]) if args.get("page") is not None else None,
        min_size=int(args.get("minSize", 450)),
        search=str(args["search"]) if args.get("search") else None,
    )


def _tool_km_extract_map(args: dict[str, Any]) -> Any:
    crop = tuple(args["crop"]) if isinstance(args.get("crop"), list) and len(args["crop"]) == 4 else None
    res = extract_map.extract_pdf_map(
        str(args["volume"]),
        int(args["page"]),
        xref=int(args["xref"]) if args.get("xref") is not None else None,
        mode=str(args.get("mode") or "xobject"),
        dpi=int(args.get("dpi", 150)),
        crop=crop,  # type: ignore[arg-type]
        out_name=str(args["outName"]) if args.get("outName") else None,
        calibrate=bool(args.get("calibrate", True)),
    )
    if args.get("upload"):
        camp = _camp(args)
        sc = _scene(args)
        out_path = Path(res["outputPath"])
        up = vtt_ctl.api_request(
            "PUT",
            f"/scenes/{sc}/map",
            campaign=camp,
            raw_body=out_path.read_bytes(),
            content_type="image/png",
        )
        g = res.get("grid") or {}
        if g.get("detected") and g.get("gridSize"):
            vtt_ctl.api_request(
                "PATCH",
                f"/scenes/{sc}",
                campaign=camp,
                json_body={
                    "grid": {
                        "size": g["gridSize"],
                        "offsetX": g.get("offsetX", 0),
                        "offsetY": g.get("offsetY", 0),
                    }
                },
            )
        res["vttUpload"] = up
    return res


def _tool_km_calibrate_grid(args: dict[str, Any]) -> Any:
    return extract_map.detect_grid(
        Path(str(args["imagePath"])).resolve(),
        min_cell=int(args.get("minCell", 16)),
        max_cell=int(args.get("maxCell", 256)),
    )


def _tool_km_mask_map_labels(args: dict[str, Any]) -> Any:
    rects = [(int(r[0]), int(r[1]), int(r[2]), int(r[3])) for r in args["rects"]]
    return extract_map.mask_image_regions(
        Path(str(args["imagePath"])).resolve(),
        rects,
        method=str(args.get("method") or "inpaint"),
        out_path=Path(str(args["outPath"])).resolve() if args.get("outPath") else None,
    )


def _tool_km_blueprints(args: dict[str, Any]) -> Any:
    action = str(args["action"])
    if action == "list":
        return extract_map.list_blueprints()
    name = str(args["name"])
    if action == "save":
        return extract_map.save_blueprint(name, dict(args["blueprint"]))
    if action == "load":
        return extract_map.load_blueprint(name)
    if action == "apply":
        bp = extract_map.load_blueprint(name)
        return _tool_vtt_apply_blueprint({"blueprint": bp, "campaign": _camp(args), "scene": _scene(args)})
    raise vtt_ctl.VttError(f"Unknown blueprint action: {action}")


TOOLS: list[dict[str, Any]] = [
    {
        "name": "vtt_launch",
        "description": "Start Arena VTT if needed, ensure the Kingmaker campaign and player/GM memberships exist, and optionally open the browser.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string", "default": "Kingmaker"},
                "noBrowser": {"type": "boolean", "default": False},
                "playerUser": {"type": "string", "default": "players"},
            },
        },
        "handler": _tool_vtt_launch,
    },
    {
        "name": "vtt_get_state",
        "description": "Read full authoritative VTT board state (tokens in grid col/row + px, walls/doors/secret doors, lights, lighting, fog, LoS, combat tracker, chat, recent player events).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "sinceEventId": {"type": "integer", "default": 0},
                "chatLimit": {"type": "integer", "default": 12},
            },
        },
        "handler": _tool_vtt_get_state,
    },
    {
        "name": "vtt_get_events",
        "description": "Poll recent player and scene events (token moves, door toggles, chat, pings) since an event ID.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "sinceEventId": {"type": "integer", "default": 0},
            },
        },
        "handler": _tool_vtt_get_events,
    },
    {
        "name": "vtt_list_scenes",
        "description": "List all scenes in the Arena VTT campaign.",
        "inputSchema": {
            "type": "object",
            "properties": {"campaign": {"type": "string"}},
        },
        "handler": _tool_vtt_list_scenes,
    },
    {
        "name": "vtt_manage_scene",
        "description": "Create, activate, rename, or delete a VTT scene.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["create", "activate", "rename", "delete"]},
                "campaign": {"type": "string"},
                "sceneId": {"type": "integer"},
                "name": {"type": "string"},
                "activate": {"type": "boolean", "default": True},
                "gridSize": {"type": "integer"},
            },
        },
        "handler": _tool_vtt_manage_scene,
    },
    {
        "name": "vtt_apply_blueprint",
        "description": "Atomically configure an entire encounter scene (optional createScene/mapPath, grid, los, fog, fogOps, lighting, walls, tokens, lights, combat).",
        "inputSchema": {
            "type": "object",
            "required": ["blueprint"],
            "properties": {
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "blueprint": {"type": "object"},
            },
        },
        "handler": _tool_vtt_apply_blueprint,
    },
    {
        "name": "vtt_upload_map",
        "description": "Upload a player-safe map image (PNG/JPEG/WebP/WebM) to a VTT scene and optionally align the grid.",
        "inputSchema": {
            "type": "object",
            "required": ["path"],
            "properties": {
                "path": {"type": "string"},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "gridSize": {"type": "integer"},
                "offsetX": {"type": "number"},
                "offsetY": {"type": "number"},
                "gridVisible": {"type": "boolean"},
            },
        },
        "handler": _tool_vtt_upload_map,
    },
    {
        "name": "vtt_configure_scene",
        "description": "Update scene grid, LoS, fog settings, or ambient lighting + ambient zones.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "name": {"type": "string"},
                "grid": {"type": "object"},
                "fog": {"type": "object"},
                "los": {"type": "object"},
                "lighting": {"type": "object"},
                "camera": {"type": "object"},
            },
        },
        "handler": _tool_vtt_configure_scene,
    },
    {
        "name": "vtt_manage_tokens",
        "description": "Add, move/update, hide, reveal, or delete tokens on the active scene (supports grid col/row, playerControl, vision, hidden, characterId).",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["add", "update", "hide", "reveal", "delete"]},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "token": {"type": "object"},
                "tokens": {"type": "array", "items": {"type": "object"}},
                "target": {"type": "string", "description": "Token ID or label for update/hide/reveal/delete"},
                "patch": {"type": "object"},
            },
        },
        "handler": _tool_vtt_manage_tokens,
    },
    {
        "name": "vtt_manage_walls",
        "description": "Add/replace LoS walls, doors, and secret doors (grid c1,r1,c2,r2 or pixel x1,y1,x2,y2), open/close/toggle/reveal doors, or clear walls.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["add", "replace", "toggle-door", "open-door", "close-door", "reveal-door", "delete", "clear"],
                },
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "wall": {"type": "object"},
                "walls": {"type": "array", "items": {"type": "object"}},
                "wallId": {"type": "integer"},
                "patch": {"type": "object"},
            },
        },
        "handler": _tool_vtt_manage_walls,
    },
    {
        "name": "vtt_manage_lights",
        "description": "Add, replace, remove, or clear static or token-attached light/darkness sources.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["add", "set", "remove", "clear"]},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "light": {"type": "object"},
                "lights": {"type": "array", "items": {"type": "object"}},
                "lightId": {"type": "integer"},
            },
        },
        "handler": _tool_vtt_manage_lights,
    },
    {
        "name": "vtt_update_fog",
        "description": "Enable/disable fog of war and apply raster mask ops (cover-all, reveal-all, reveal-rect, reveal-circle, reveal-poly, hide-rect, hide-circle, hide-poly).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "enabled": {"type": "boolean"},
                "ops": {"type": "array", "items": {"type": "object"}},
            },
        },
        "handler": _tool_vtt_update_fog,
    },
    {
        "name": "vtt_manage_combat",
        "description": "Control Arena VTT's server-synced Combat Tracker (show, set, start, next turn, end).",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["show", "set", "start", "next", "end"]},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
                "combat": {"type": "object"},
                "start": {"type": "boolean"},
                "sort": {"type": "boolean", "default": True},
                "focusCamera": {"type": "boolean", "default": False},
            },
        },
        "handler": _tool_vtt_manage_combat,
    },
    {
        "name": "vtt_focus_camera",
        "description": "Pan/zoom player or GM camera directly onto a token or grid square.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "campaign": {"type": "string"},
                "token": {"type": "string"},
                "col": {"type": "number"},
                "row": {"type": "number"},
                "x": {"type": "number"},
                "y": {"type": "number"},
                "zoom": {"type": "number"},
                "targetRole": {"type": "string", "enum": ["all", "player", "gm"], "default": "all"},
            },
        },
        "handler": _tool_vtt_focus_camera,
    },
    {
        "name": "vtt_ping_and_chat",
        "description": "Ping a grid square, post a chat/roll message to VTT, or sync/clear AoE templates.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["ping", "chat", "templates"]},
                "campaign": {"type": "string"},
                "col": {"type": "number"},
                "row": {"type": "number"},
                "label": {"type": "string"},
                "color": {"type": "string"},
                "sender": {"type": "string"},
                "message": {"type": "string"},
                "rollResult": {"type": "string"},
                "templates": {"type": "array", "items": {"type": "object"}},
            },
        },
        "handler": _tool_vtt_ping_and_chat,
    },
    {
        "name": "vtt_party_and_bestiary",
        "description": "List campaign characters, search/import PF1e bestiary monsters, or generate an @atlas sceneId link.",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list-characters", "search-bestiary", "import-bestiary", "atlas-link"],
                },
                "campaign": {"type": "string"},
                "query": {"type": "string"},
                "limit": {"type": "integer", "default": 10},
                "ruleId": {"type": "integer"},
                "name": {"type": "string"},
                "category": {"type": "string", "enum": ["mob", "npc"], "default": "mob"},
                "siteId": {"type": "string"},
                "sceneId": {"type": ["integer", "null"]},
            },
        },
        "handler": _tool_vtt_party_and_bestiary,
    },
    {
        "name": "km_list_pdf_maps",
        "description": "List Kingmaker AP PDFs (folio, 9031..9036) or inspect embedded map image candidates on matching pages (private GM lookup, metadata only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "volume": {"type": "string"},
                "page": {"type": "integer"},
                "minSize": {"type": "integer", "default": 450},
                "search": {"type": "string"},
            },
        },
        "handler": _tool_km_list_pdf_maps,
    },
    {
        "name": "km_extract_map",
        "description": "Extract a map image from a Kingmaker PDF into the private GM cache (preferring raw unkeyed XObject raster beneath vector keys), auto-calibrate grid, and optionally upload to VTT.",
        "inputSchema": {
            "type": "object",
            "required": ["volume", "page"],
            "properties": {
                "volume": {"type": "string"},
                "page": {"type": "integer"},
                "xref": {"type": "integer"},
                "mode": {"type": "string", "enum": ["xobject", "render"], "default": "xobject"},
                "dpi": {"type": "integer", "default": 150},
                "crop": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "outName": {"type": "string"},
                "calibrate": {"type": "boolean", "default": True},
                "upload": {"type": "boolean", "default": False},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
            },
        },
        "handler": _tool_km_extract_map,
    },
    {
        "name": "km_calibrate_grid",
        "description": "Auto-detect square grid size and sub-pixel offsets on any local map image using autocorrelation.",
        "inputSchema": {
            "type": "object",
            "required": ["imagePath"],
            "properties": {
                "imagePath": {"type": "string"},
                "minCell": {"type": "integer", "default": 16},
                "maxCell": {"type": "integer", "default": 256},
            },
        },
        "handler": _tool_km_calibrate_grid,
    },
    {
        "name": "km_mask_map_labels",
        "description": "Inpaint or blur baked-in key labels/markers on a map image before uploading to the player VTT.",
        "inputSchema": {
            "type": "object",
            "required": ["imagePath", "rects"],
            "properties": {
                "imagePath": {"type": "string"},
                "rects": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                },
                "method": {"type": "string", "enum": ["inpaint", "blur"], "default": "inpaint"},
                "outPath": {"type": "string"},
            },
        },
        "handler": _tool_km_mask_map_labels,
    },
    {
        "name": "km_blueprints",
        "description": "List, save, load, or apply private reusable Kingmaker encounter blueprints (map + grid + walls + lights + tokens + fog).",
        "inputSchema": {
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["list", "save", "load", "apply"]},
                "name": {"type": "string"},
                "blueprint": {"type": "object"},
                "campaign": {"type": "string"},
                "scene": {"type": "string", "default": "active"},
            },
        },
        "handler": _tool_km_blueprints,
    },
]

TOOL_MAP = {t["name"]: t for t in TOOLS}


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}

    if method == "initialize":
        client_ver = params.get("protocolVersion") or PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": client_ver,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }

    if method in ("notifications/initialized", "notifications/cancelled"):
        return None

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        public_tools = [
            {
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            }
            for t in TOOLS
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": public_tools}}

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        tool = TOOL_MAP.get(name)
        if not tool:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            res = tool["handler"](arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _read_message(stream) -> tuple[dict[str, Any] | None, str]:
    """Read either newline-delimited JSON or Content-Length framed JSON-RPC."""
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None, "jsonl"
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        if line.startswith("{"):
            return json.loads(line), "jsonl"
        if line.lower().startswith("content-length:"):
            length = int(line.split(":", 1)[1].strip())
            # Consume remaining headers until blank line
            while True:
                hdr = stream.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stream.read(length)
            return json.loads(body.decode("utf-8")), "framed"


def _write_message(stream, payload: dict[str, Any], mode: str) -> None:
    encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    if mode == "framed":
        header = f"Content-Length: {len(encoded)}\r\n\r\n".encode("ascii")
        stream.write(header + encoded)
    else:
        stream.write(encoded + b"\n")
    stream.flush()


def main() -> int:
    stdin = sys.stdin.buffer
    stdout = sys.stdout.buffer
    while True:
        try:
            msg, mode = _read_message(stdin)
        except Exception as exc:
            sys.stderr.write(f"[vtt_mcp] parse error: {exc}\n")
            sys.stderr.flush()
            continue
        if msg is None:
            return 0
        reply = handle_rpc(msg)
        if reply is not None:
            _write_message(stdout, reply, mode)


if __name__ == "__main__":
    raise SystemExit(main())
