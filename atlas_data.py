"""Player atlas projection. No adventure source or private state is loaded."""
import json
import re
from pathlib import Path

BASE = Path(__file__).parent / "atlas" / "greenbelt.json"
PREFIX = "@atlas "
TEXT = {"name","terrain","people","resources","upgrades","notes","claim","icon","rumors","threats","objectives"}

STATUSES = {"Known", "Started", "Recurring", "Unresolved", "Completed", "Failed", "Abandoned", "On hold"}

def update_quests(quests, changes, sites):
    if not isinstance(changes, dict):
        raise ValueError("Invalid quest updates")
    for key, patch in changes.items():
        if not re.fullmatch("[a-z][a-z0-9-]*", key) or not isinstance(patch, dict):
            raise ValueError("Invalid quest")
        quest = quests.get(key, {}) | patch
        if (set(quest) - {"title","status","note","site"}
                or not all(isinstance(v, str) for v in quest.values())
                or not quest.get("title","").strip() or not quest.get("note","").strip()
                or quest.get("status") not in STATUSES
                or (quest.get("site") and quest["site"] not in sites)):
            raise ValueError("Invalid quest fields")
        quests[key] = quest

def project(lines):
    data = json.loads(BASE.read_text(encoding="utf-8-sig"))
    sites = data["sites"]
    data["quests"] = {}
    update_quests(data["quests"], json.loads(BASE.with_name("quests.json").read_text(encoding="utf-8-sig")), sites)
    for line in lines:
        if not line.startswith(PREFIX):
            continue
        change = json.loads(line[len(PREFIX):])
        if not isinstance(change, dict) or not change or change.keys() - {"here","position","sites","quests"}:
            raise ValueError("Invalid atlas update")
        for key, patch in change.get("sites", {}).items():
            if not re.fullmatch("[a-z][a-z0-9-]*",key) or not isinstance(patch,dict):
                raise ValueError("Invalid site")
            site = sites.setdefault(key, {"events":[],"icon":"post","surveyed":False})
            for field, value in patch.items():
                if field == "event" and isinstance(value,str):
                    site["events"].append(value)
                elif (field in TEXT and isinstance(value,str)
                      or field in ("q","r") and type(value) is int
                      or field == "surveyed" and type(value) is bool
                      or field == "sceneId" and (value is None or type(value) is int and value>0)):
                    site[field] = value
                else:
                    raise ValueError("Invalid atlas field")
            if not {"q","r","name","terrain"} <= site.keys() or not site["name"].strip():
                raise ValueError("Incomplete site")
        update_quests(data["quests"], change.get("quests", {}), sites)
        if "here" in change:
            key = change["here"]
            if key not in sites:
                raise ValueError("Unknown party location")
            if key != data["here"]:
                data["route"].append(key)
                data["here"] = key
                data["position"] = sites[key]["name"]
        if "position" in change:
            if not isinstance(change["position"],str):
                raise ValueError("Invalid position")
            data["position"] = change["position"]
        if len({(s["q"],s["r"]) for s in sites.values()}) != len(sites):
            raise ValueError("Use one atlas record per hex")
    return data
