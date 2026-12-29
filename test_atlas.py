import json
import unittest
import campaign
import companion
from atlas_data import project

class AtlasTests(unittest.TestCase):
    def test_move(self):
        state=campaign.template()
        entry={"here":"waypoint","position":"On the trail","sites":{
            "waypoint":{"name":"Trail","q":1,"r":0,"terrain":"Plains","sceneId":12},
            "fort":{"surveyed":True,"event":"Survey complete."}}}
        changes={"append":{"map":["Travel note","@atlas "+json.dumps(entry)]}}
        new=campaign.apply_changes(state,changes)
        data=project(new["map"])
        self.assertEqual(data["here"],data["route"][-1])
        self.assertEqual(data["sites"]["waypoint"]["sceneId"],12)
        self.assertTrue(data["sites"]["fort"]["surveyed"])
        self.assertEqual(state["map"],[])
        self.assertFalse(project([])["sites"]["fort"]["surveyed"])

    def test_invalid(self):
        for change in [{"here":"missing"},{"sites":{"fort":{"hidden":"x"}}},
                       {"sites":{"fort":{"q":0,"r":0}}},{"sites":{"bad":{"name":"x"}}}]:
            with self.assertRaises(ValueError):
                campaign.apply_changes(campaign.template(),{"append":{"map":["@atlas "+json.dumps(change)]}})

    def test_snapshot(self):
        data=companion.snapshot()
        self.assertEqual(set(data),{"schema","revision","time","grid","here","position","sites","route","quests"})
        self.assertTrue(all(site in data["sites"] for site in data["route"]))

class TravelTests(unittest.TestCase):
    def test_baseline_travel(self):
        atlas=project([])
        sites=atlas["sites"]
        self.assertEqual(sum(s["surveyed"] for s in sites.values()),3)
        route=atlas["route"]
        self.assertEqual([sites[k]["terrain"] for k in route[-6:]],["Plains","Forest","Forest","Hills","Hills","Hills"])
        for left,right in zip(route,route[1:]):
            a,b=sites[left],sites[right]
            q,r=a["q"]-b["q"],a["r"]-b["r"]
            self.assertEqual(max(abs(q),abs(r),abs(q+r)),1,(left,right))

class QuestTests(unittest.TestCase):
    def test_progress(self):
        changes={"quests":{"sneeg":{"status":"Completed","note":"Delivered."}}}
        state=campaign.apply_changes(campaign.template(),{"append":{"map":["@atlas "+json.dumps(changes)]}})
        updated=project(state["map"])
        self.assertEqual(updated["quests"]["sneeg"]["status"],"Completed")
        self.assertEqual(updated["quests"]["sneeg"]["site"],"oleg")
        self.assertEqual(project([])["quests"]["sneeg"]["status"],"Started")

    def test_invalid_quest(self):
        for patch in [{"site":"missing"},{"private":"x"},{"status":"typo"},{"note":""}]:
            with self.assertRaises(ValueError):
                project(["@atlas "+json.dumps({"quests":{"sneeg":patch}})])

    def test_legacy_server_baseline(self):
        import html
        page = (campaign.ROOT / "atlas" / "index.html").read_text(encoding="utf-8")
        fallback = page.split('<template id="quests299">')[1].split('</template>')[0]
        self.assertEqual(json.loads(html.unescape(fallback)), project([])["quests"])
