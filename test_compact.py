import tempfile
import unittest
from pathlib import Path
import campaign as c


class CompactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.index = self.folder / "Chapters"
        self.s = c.template()
        self.s["journal"] = [f"Scene {i}" for i in range(9)]
        self.s["party"]["Finn"]["pools"] = "HP 14/14. Wand 2/50. 5 first-level slots left, 5/day."
        self.s["combat"] = dict(round=1, actor="Finn", status="Reaction open")
        c.commit(self.folder,0,"start",self.s)

    def test_change(self):
        changes = dict(add={"party.Finn.hp":-1}, count={"party.Finn.pools":{"Wand #/50":-1,"# first-level slots left":-1}},
                       append={"rolls":["practice"]},set={"pending":"Which door?"},
                       replace={"party.Rose.conditions":[["None","Prone"]]})
        self.assertTrue(c.update(self.folder,1,"next",changes)["verified"])
        self.assertTrue(c.update(self.folder,1,"next",changes)["replay"])
        s = c.resume(self.folder)["state"]
        self.assertEqual(s["party"]["Finn"]["hp"],13)
        self.assertEqual(s["party"]["Finn"]["pools"],"HP 13/14. Wand 1/50. 4 first-level slots left, 5/day.")
        self.assertEqual(s["combat"],self.s["combat"])
        self.assertEqual(s["rolls"],["practice"])
        self.assertEqual(s["party"]["Rose"]["conditions"],"Prone")
        self.assertRaises(ValueError,c.update,self.folder,1,"different",changes)
        self.assertRaises(ValueError,c.update,self.folder,1,"next",{"set":{"pending":"Other?"}})
        self.assertEqual(c.head(self.folder),2)

    def test_invalid(self):
        for change in [{"set":{"journal":[]}},{"set":{"secret":"x"}},{"count":{"party.Finn.pools":{"Wand #/50":-3}}},
                       {"count":{"party.Finn.pools":{"# first-level slots left":1}}},
                       {"replace":{"party.Finn.pools":[["14","2"]]}},{"append":{"journal":"x"}}]:
            self.assertRaises(ValueError,c.update,self.folder,1,"invalid",change)
        self.assertEqual(c.resume(self.folder)["state"],self.s)

    def test_archive(self):
        cur=c.resume(self.folder)
        c.archive(self.index,cur,1,5,"Practice")
        view=c.brief(self.index,cur)
        self.assertEqual(view["recent"],self.s["journal"][5:])
        self.assertEqual(view["active"]["pending"],self.s["pending"])
        self.assertEqual(c.search(self.index,cur,"SCENE 1","journal",1,0)["matches"],1)
        self.assertEqual(c.search(self.index,cur,"practice","chapters",1,0)["matches"],1)
        cur["state"]["journal"][0]="Changed"
        self.assertRaises(ValueError,c.brief,self.index,cur)
