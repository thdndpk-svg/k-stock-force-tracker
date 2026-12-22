import base64
import copy
import json
import os
import unittest
from unittest.mock import patch
import abc_exit_lab as lab
import abc_budget as budget
from cloud_abc import DAYS


class Gap(unittest.TestCase):
    def test_resume_only_verified_empty_session(self):
        accounts={k:dict(balance=100000,held=None) for k in lab.KEYS}
        previous=dict(closed=True,data=dict(lab15=dict(errors=0,accounts=accounts)))
        pm=dict(closed=True,data=dict(received=228090,last_tick=1797920399,
                                     lab15=dict(errors=0,accounts={})))
        book={DAYS[0]:dict(closed=True,parts=dict(pm=previous)),
              DAYS[1]:dict(closed=False,parts=dict(pm=pm))}
        original=copy.deepcopy(book)
        self.assertEqual(lab.seed_for(book,DAYS[1],'pm',DAYS),{})
        self.assertEqual(lab.seed_for(book,DAYS[2],'am',DAYS),dict.fromkeys(lab.KEYS,100000))
        self.assertEqual(original,book)
        self.assertEqual(lab.seed_for(book,DAYS[3],'am',DAYS),{})
        accounts['A1']['held']=['x',1,1]
        self.assertFalse(lab.seed_for(book,DAYS[2],'am',DAYS))
        accounts['A1']['held']=None
        pm['data']['received']-=1
        self.assertFalse(lab.seed_for(book,DAYS[2],'am',DAYS))

    @patch.dict(os.environ,{'GH_TOKEN':'offline-test'})
    def test_no_unverified_alert_carry(self):
        data=base64.b64encode(json.dumps(dict(rows=[],closed=True)).encode()).decode()
        def fake(host,path,**kwargs):
            if '2026-12-22-am' in path:return None
            return dict(content=data,sha='unknown')
        with self.assertRaises(ValueError):
            budget.restore_alerts(DAYS[2],'am',DAYS,fake,'repo','branch')
        with self.assertRaises(ValueError):
            budget.restore_alerts(DAYS[1],'pm',DAYS,fake,'repo','branch')
