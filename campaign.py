"""Kingmaker public checkpoints. Python 3.11+ standard library. One writer at a time."""
import argparse
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parent
SAVES = ROOT / "Saves"
PEOPLE = ("Finn", "Rose", "Roscoe", "Lilly")
FIELDS = {"time", "scene", "pending", "party", "resources", "rolls", "combat",
          "map", "kingdom", "memories", "preferences", "journal", "staff"}
POOLS = {"hp", "conditions", "pools", "load"}
MODES = ("Royal Council", "Executive", "Direct Management")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def words(x):
    return type(x) is str and bool(x.strip())


def guard(record):
    require(type(record) is dict and set(record) == FIELDS, "Wrong public checkpoint fields")
    for k in ("time", "scene", "pending", "staff"):
        require(words(record[k]), "Missing required text")
    for k in ("resources", "rolls", "map", "memories", "preferences", "journal"):
        require(type(record[k]) is list and all(words(line) for line in record[k]), "Use public text lists")
    if any(line.startswith("@atlas ") for line in record["map"]):
        from atlas_data import project
        project(record["map"])
    party = record["party"]
    require(type(party) is dict and set(party) == set(PEOPLE), "Expected four party members")
    for member in party.values():
        require(type(member) is dict and set(member) == POOLS and type(member["hp"]) is int
                and all(words(member[k]) for k in POOLS - {"hp"}), "Invalid character record")
    combat = record["combat"]
    require(combat is None or (type(combat) is dict and set(combat) == {"round", "actor", "status"}
            and type(combat["round"]) is int and combat["round"] >= 0 and words(combat["actor"])
            and words(combat["status"])), "Invalid combat cursor")
    govt = record["kingdom"]
    require(type(govt) is dict and set(govt) == {"mode", "month", "phase", "bp", "ledger"}
            and govt["mode"] in MODES and words(govt["phase"]) and words(govt["ledger"])
            and (govt["month"] is None or words(govt["month"]))
            and (govt["bp"] is None or type(govt["bp"]) is int), "Invalid kingdom cursor")


def template():
    return dict(time="Before play", scene="Session zero", pending="Confirm first decision", staff="No contact",
                party={n:dict(hp=h, conditions="None", pools="See initial portfolios", load="As imported")
                       for n,h in zip(PEOPLE, (14,18,26,20))}, resources=[], rolls=[], combat=None,
                map=[], memories=[], preferences=[], journal=[],
                kingdom=dict(mode=MODES[0], month=None, phase="Not founded", bp=None, ledger="None"))


def canonical(data):
    guard(data)
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def head(folder):
    versions = sorted(p.name for p in folder.glob("turn-*.sqlite*"))
    require(all(v == f"turn-{n:08}.sqlite" for n, v in enumerate(versions, 1)),
            "Incomplete or conflicting checkpoint sequence. Reconcile before continuing.")
    return len(versions)


def file_at(folder, n):
    return folder / f"turn-{n:08}.sqlite"


def unpack(path, n):
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(path.read_bytes())
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        rows = db.execute("select revision, operation, payload from checkpoint").fetchall()
        require(len(rows)==1 and rows[0][0]==n, "Checkpoint identity mismatch")
        rev, op, raw = rows[0]
        guard(json.loads(raw))
        return op, raw
    finally:
        db.close()


def resume(folder):
    n = head(folder)
    if not n:
        return {"revision":0, "state":None}
    op, raw = unpack(file_at(folder,n), n)
    return {"revision":n, "operation":op, "state":json.loads(raw)}


def commit(folder, expected, op, data):
    require(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",op), "Use a neutral operation ID")
    raw = canonical(data)
    folder.mkdir(exist_ok=True)
    n = head(folder)
    for i in range(n,0,-1):
        prev, stored = unpack(file_at(folder,i),i)
        if prev == op:
            require(stored == raw and expected==i-1, "Operation ID conflict")
            return dict(saved=i, current=n, replay=True)
    require(expected == n, "Stale revision. Read latest before proceeding.")
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("create table checkpoint(revision integer primary key, operation text, payload text)")
        conn.execute("insert into checkpoint values(?,?,?)",(n+1,op,raw))
        conn.commit()
        buf = conn.serialize()
    finally:
        conn.close()
    target = file_at(folder,n+1)
    # Exclusive creation. A failed partial write blocks progress until repaired.
    with target.open("xb") as out:
        out.write(buf)
        out.flush()
        os.fsync(out.fileno())
    require(unpack(target,n+1)==(op,raw),"Readback mismatch")
    return dict(saved=n+1,current=n+1,replay=False)


def check_party(folder):
    result = {}
    for name in PEOPLE:
        path = folder / ("finn.por" if name=="Finn" else name+".por")
        with zipfile.ZipFile(path) as z:
            index=ET.fromstring(z.read("index.xml"))
            entries=index.findall("./characters/character")
            require(len(entries)==1 and entries[0].get("name")==name, "Review changed portfolio roster")
            ref=entries[0].find("./statblocks/statblock[@format='xml']")
            block=ET.fromstring(z.read(ref.get("folder")+"/"+ref.get("filename")))
            char=block.find(".//character")
            require(char.get("name")==name, "Inconsistent character index")
            result[name]=dict(summary=entries[0].get("summary"),load=char.find("encumbrance").get("carried"),
                              listed_hp=char.find("health").get("hitpoints"),current_hp=char.find("health").get("currenthp"),
                              damage=char.find("health").get("damage"))
    result["Roscoe"]["approved_campaign_start_hp"]=26
    return result


def self_test():
    def reject(action):
        try:
            action()
        except ValueError:
            return
        raise ValueError("Expected rejection")
    with tempfile.TemporaryDirectory() as d:
        folder=Path(d)
        state=template()
        require(state["party"]["Roscoe"]["hp"]==26,"Roscoe starting HP")
        guard(state)
        reject(lambda:guard(dict(state,party={})))
        state.update(scene="Practice room",time="Practice day 1, 12:00",pending="Report physical d20",
                     combat=dict(round=2,actor="Finn",status="Reaction open, 2 rounds remain"),
                     rolls=["Earlier die 11 + 2 = 13"],resources=["Test pool 2 remaining"])
        require(resume(folder)["revision"]==0,"Not empty")
        require(commit(folder,0,"demo1",state)["saved"]==1,"Initial commit")
        require(commit(folder,0,"demo1",state)["replay"],"Replay")
        require(resume(folder)["state"]==state,"Resume mismatch")
        reject(lambda:commit(folder,0,"late",state))
        reject(lambda:commit(folder,0,"demo1",dict(state,time="Changed")))
        reject(lambda:commit(folder,1,"bad",dict(state,gm_only="fictional")))
        state["combat"]["hidden"]="fictional"
        reject(lambda:commit(folder,1,"bad2",state))
        state["combat"]=None
        state["kingdom"].update(month="Test month 1",bp=11,phase="Edict",ledger="Unspent 11")
        for rev, mode in enumerate(MODES,1):
            state["kingdom"]["mode"]=mode
            commit(folder,rev,"mode"+str(rev),state)
            require(resume(folder)["state"]==state,"Mode mismatch")
        state["rolls"].append("Physical d20 = 17")
        commit(folder,4,"resolve",state)
        require(resume(folder)["state"]==state and head(folder)==5,"Lost roll")
        file_at(folder,2).unlink()
        reject(lambda:resume(folder))
    return "Passed in temporary storage. No live save used."


HISTORY = ("journal", "memories", "resources", "rolls", "map", "preferences")


def digest(lines):
    import hashlib
    return hashlib.sha256(json.dumps(lines, ensure_ascii=False).encode()).hexdigest()


def chapters(folder, state):
    result = []
    end = 0
    for path in sorted(folder.glob("chapter-*.json")):
        item = json.loads(path.read_text(encoding="utf-8-sig"))
        first, last = item["first"], item["last"]
        require(first == end + 1 and first <= last <= len(state["journal"])
                and words(item["summary"]) and item["digest"] == digest(state["journal"][first-1:last]),
                "Chapter index mismatch. Use full resume and reconcile summaries.")
        result.append(item)
        end = last
    return result, end


def archive(folder, current, expected, last, summary):
    require(current["revision"] == expected and expected > 0, "Stale chapter revision")
    state = current["state"]
    _, end = chapters(folder, state)
    require(end < last <= len(state["journal"]) and words(summary), "Invalid chapter range or summary")
    data = dict(first=end+1, last=last, summary=summary.strip(), digest=digest(state["journal"][end:last]))
    folder.mkdir(exist_ok=True)
    with (folder / f"chapter-{last:08}.json").open("x", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2)
    require(chapters(folder, state)[1] == last, "Chapter verification failed")
    return dict(first=end+1, last=last, revision=expected)


def brief(folder, current):
    s = current["state"]
    if s is None:
        return current
    items, end = chapters(folder, s)
    # Keep unindexed events, the immediate scene and all active records.
    start = min(end, max(0, len(s["journal"])-3))
    view = {k:v for k,v in s.items() if k not in ("journal", "rolls")}
    return dict(revision=current["revision"], active=view,
                chapters=[[x["first"], x["last"], x["summary"]] for x in items],
                journal_from=start+1, recent=s["journal"][start:],
                roll_count=len(s["rolls"]), latest_rolls=s["rolls"][-2:],
                unindexed=len(s["journal"])-end)


def search(folder, current, term, field, limit, offset):
    s = current["state"]
    require(s and words(term) and limit > 0 and offset >= 0, "Check search arguments")
    hits = []
    for k in (HISTORY + ("chapters",) if not field else [field]):
        lines = [x["summary"] for x in chapters(folder, s)[0]] if k == "chapters" else s[k]
        hits.extend([k,i,line] for i,line in enumerate(lines,1) if term.casefold() in line.casefold())
    return dict(revision=current["revision"], matches=len(hits), hits=hits[::-1][offset:offset+limit])


def apply_changes(state, changes):
    import copy
    s = copy.deepcopy(state)
    require(type(changes) is dict and changes and set(changes) <= {"set","add","replace","append","count"},
            "Unknown change type")
    used = set()
    for action, fields in changes.items():
        require(type(fields) is dict, "Expected path mapping")
        for path, value in fields.items():
            require(all(path != p and not path.startswith(p+".") and not p.startswith(path+".")
                        for p in used), "Overlapping changes")
            used.add(path)
            *parents, key = path.split(".")
            obj = s
            for part in parents:
                require(type(obj) is dict and part in obj, "Invalid parent")
                obj = obj[part]
            require(type(obj) is dict and key in obj, "Invalid field")
            old = obj[key]
            if action == "append":
                require(type(old) is list and type(value) is list and value, "Append text lists only")
                old.extend(value)
            elif action == "add":
                require(type(old) is int and type(value) is int, "Integer changes only")
                obj[key] += value
            elif action == "count":
                require(key == "pools" and type(value) is dict, "Use named pool changes")
                for label, delta in value.items():
                    require(words(label) and label.count("#")==1 and type(delta) is int,
                            "Use one # for the count")
                    before, after = label.split("#")
                    pattern = re.escape(before) + r"(?<!\d)(\d+)(?!\d)" + re.escape(after)
                    matches = list(re.finditer(pattern, obj[key]))
                    require(len(matches)==1, "Ambiguous or missing counter")
                    a,b = matches[0].span(1)
                    total = int(obj[key][a:b]) + delta
                    cap = re.match(r"/(\d+)| first-level slots left, (\d+)/day", obj[key][b:])
                    require(total >= 0 and (not cap or total <= int(cap[1] or cap[2])), "Pool out of range")
                    obj[key] = obj[key][:a] + str(total) + obj[key][b:]
            elif action == "replace":
                require(type(old) is str and type(value) is list and value, "Use text replacement pairs")
                for pair in value:
                    require(type(pair) is list and len(pair)==2 and all(words(v) for v in pair)
                            and obj[key].count(pair[0]) == 1, "Expected one exact text match")
                    obj[key] = obj[key].replace(*pair)
            else:
                require(path not in ("journal","rolls","memories"), "Append history and corrections")
                obj[key] = value
    guard(s)
    for name, member in s["party"].items():
        prior = state["party"][name]["hp"]
        hp = member["hp"]
        if hp != prior:
            match = re.search(r"\bHP (-?\d+)/(\d+)\b", member["pools"])
            if match:
                require(int(match[1]) in (prior, hp) and hp <= int(match[2]), "Check HP and maximum")
                a,b = match.span(1)
                member["pools"] = member["pools"][:a] + str(hp) + member["pools"][b:]
    require(s != state, "No change")
    return s


def update(folder, expected, op, changes):
    current = resume(folder)
    require(0 < expected <= current["revision"], "Invalid base revision")
    # Reconstruct an interrupted operation from its original base, never apply twice.
    if expected == current["revision"]:
        base = current["state"]
    else:
        require(unpack(file_at(folder,expected+1),expected+1)[0] == op, "Stale revision")
        base = json.loads(unpack(file_at(folder,expected),expected)[1])
    state = apply_changes(base, changes)
    receipt = commit(folder,expected,op,state)
    latest = resume(folder)
    require(latest["revision"] == receipt["saved"] and latest["state"] == state
            and latest["operation"] == op, "Head changed. Reconcile before continuing.")
    return dict(**receipt, verified=True, pending=state["pending"])




def main():
    ap=argparse.ArgumentParser()
    p=ap.add_subparsers(dest="cmd",required=True)
    for name in ["test","party","resume","template"]:
        p.add_parser(name)
    p.add_parser("brief")
    index = ROOT / "Chapters"
    q=p.add_parser("search")
    q.add_argument("term")
    q.add_argument("--field",choices=HISTORY+("chapters",))
    q.add_argument("--limit",type=int,default=5)
    q.add_argument("--offset",type=int,default=0)
    b=p.add_parser("archive")
    b.add_argument("revision",type=int)
    b.add_argument("last",type=int)
    b.add_argument("summary")
    c=p.add_parser("commit",aliases=["update"])
    c.add_argument("expected_revision",type=int)
    c.add_argument("operation")
    c.add_argument("state_file",type=Path)
    a=ap.parse_args()
    if a.cmd=="test": result=self_test()
    elif a.cmd=="party": result=check_party(ROOT)
    elif a.cmd=="template": result=template()
    elif a.cmd=="resume": result=resume(SAVES)
    elif a.cmd=="brief": result=brief(index,resume(SAVES))
    elif a.cmd=="search": result=search(index,resume(SAVES),a.term,a.field,a.limit,a.offset)
    elif a.cmd=="archive": result=archive(index,resume(SAVES),a.revision,a.last,a.summary)
    elif a.cmd=="update": result=update(SAVES,a.expected_revision,a.operation,json.loads(a.state_file.read_text(encoding="utf-8-sig")))
    else: result=commit(SAVES,a.expected_revision,a.operation,json.loads(a.state_file.read_text(encoding="utf-8-sig")))
    if a.cmd in ("brief","update","search","archive"):
        print(json.dumps(result, separators=(",",":")))
    else:
        print(json.dumps(result, indent=2, ensure_ascii=True))


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        print("Stopped:", str(exc) if type(exc) is ValueError else "Review data format",file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print("Stopped. Check runtime, input files and sync status.",type(exc).__name__,file=sys.stderr)
        sys.exit(1)
