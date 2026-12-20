import io
import ssl
import unittest
from unittest.mock import patch, MagicMock
from urllib.error import HTTPError, URLError
from config import KisConfig
from kis_client import KisApiError, KisClient
from stock_force_tracker import with_retry
from verify_mobile_refresh import validate

def response(raw):
    r=MagicMock()
    r.__enter__.return_value.read.return_value=raw
    return r

@patch('kis_client.KisClient._load_cached_token',return_value=None)
@patch('kis_client.KisClient._save_token')
@patch('stock_force_tracker.time.sleep')
@patch('kis_client.urllib.request.urlopen')
class TestRecovery(unittest.TestCase):
    def test_wrapped_token_and_quote_timeouts(self,open_url,sleep,*_):
        open_url.side_effect=[URLError(TimeoutError()),response(b'{"access_token":"dummy"}'),
                              TimeoutError(),response(b'{"rt_cd":"0","output":[1]}')]
        client=KisClient(KisConfig('test','test'))
        self.assertEqual(with_retry(client.volume_rank,5)['output'],[1])
        self.assertEqual([a.args[0].method for a in open_url.call_args_list],['POST','POST','GET','GET'])
        self.assertEqual(sleep.call_count,2)
        self.assertGreaterEqual(sleep.call_args_list[0].args[0],60)

    def test_bounded_retry(self,open_url,sleep,*_):
        open_url.side_effect=URLError(TimeoutError())
        with self.assertRaises(KisApiError):
            with_retry(KisClient(KisConfig('test','test')).volume_rank,2)
        self.assertEqual(open_url.call_count,3)

    def test_stop_credentials_or_tls(self,open_url,sleep,*_):
        for error in (HTTPError('x',401,'denied',{},io.BytesIO(b'sensitive')),
                      URLError(ssl.SSLCertVerificationError())):
            open_url.side_effect=error
            with self.assertRaises(KisApiError) as err:
                with_retry(KisClient(KisConfig('test','test')).volume_rank,5)
            self.assertNotIn('sensitive',str(err.exception))
        sleep.assert_not_called()

    def test_rate_limit(self,open_url,sleep,*_):
        open_url.side_effect=[response(b'{"error_code":"EGW00133"}'),response(b'{"access_token":"dummy"}'),
                              response(b'{"msg_cd":"EGW00201"}'),response(b'{"rt_cd":"0"}')]
        self.assertEqual(with_retry(KisClient(KisConfig('test','test')).volume_rank)['rt_cd'],'0')
        self.assertEqual(sleep.call_count,2)

    def test_source(self,*_):
        with self.assertRaises(ValueError):
            validate({'marketCsv':'sample_market.csv','items':[{'code':'000001','close':1}]})
        with self.assertRaises(ValueError):
            validate({'marketCsv':'kis_market.csv','generatedAt':'now','items':[]})
