import json
import tempfile
import unittest
from pathlib import Path
import sqlite3
from unittest.mock import patch
import abc20 as runner
from install_abc20 import settings, agent
from strategy_compare import setup


class Campaign(unittest.TestCase):
    def test_schedule(self):
        self.assertEqual(len(set(runner.DAYS)),20)
        self.assertEqual(runner.DAYS[-1],"2027-01-20")
        self.assertFalse(set(runner.DAYS)&{"2026-12-25","2026-12-31","2027-01-01"})
        start,end,finish=runner.windows("2027-01-04")
        self.assertEqual(end-start,320*60)
        self.assertEqual(finish-end,900)
        self.assertEqual(sum(map(len,runner.universe().values())),18)

    def test_isolated_settings(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            (root/".env").write_text("KIS_APP_KEY=x\nKIS_APP_SECRET=y\nKIS_ACCOUNT_NO=none\n")
            self.assertNotIn("ACCOUNT",settings(root))
            self.assertNotIn("SECRET",str(agent()))

    def test_reports(self):
        with tempfile.TemporaryDirectory() as d:
            db=Path(d)/"campaign.db"
            con=sqlite3.connect(db)
            setup(con)
            for day,net in zip(runner.DAYS,[.01,-.03]):
                t=runner.windows(day)[0]
                con.execute("""INSERT INTO abc_trials(kind,day,stamp,leader,follower,horizon,
                    entry_t,entry,exit_t,exit,net,state) VALUES('A',?,?,'1','2',1,?,100,?,?,?,'done')""",
                    (day,t,t+30,t+90,100*(1+net+.003),net))
            con.commit()
            con.close()
            with patch.object(runner,"DB",db),patch.object(runner,"REPORTS",Path(d)):
                now=runner.windows(runner.DAYS[1])[2]
                path=runner.finalize(now)
                self.assertTrue(path.exists())
                self.assertIsNone(runner.finalize(now))
                data=json.loads(path.with_suffix(".json").read_text())
                self.assertEqual(data["today"]["A"]["1"]["done"],1)
                self.assertEqual(data["cumulative"]["A"]["1"]["done"],2)
                self.assertAlmostEqual(data["cumulative"]["A"]["1"]["mean"],-.01)
                self.assertIn("자료 없음",path.read_text())
                runner.finalize(runner.windows(runner.DAYS[-1])[2])
                self.assertEqual(len(list(Path(d).glob("*.html"))),20)
