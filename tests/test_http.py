import http.client
import multiprocessing
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import launch
import core


def server(root,port):
    launch.RUNS=Path(root)
    launch.serve(port)

class FloorHTTPTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=Path(self.temp.name)
        core.write(root/'test-run/package/video/launch.mp4','0123456789')
        core.write(root/'test-run/input/private.txt','private')
        core.write(root/'test-run/logs/worker.txt','private input trace')
        core.write(root/'test-run/stages/video/private.json',{'secret':'fixture'})
        core.write(root/'test-run/package/website/style.css','body{}')
        os.mkfifo(root/'test-run/package/website/pipe.css')
        core.write(root/'test-run/handoffs/source.json',{
            'inputHash':'input-hash','outputHash':'output-hash','next':'editorial',
            'finishedAt':'2026-11-26','files':{'field':'fixture'},
            'result':{'private':'fixture'},
        })
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));self.port=sock.getsockname()[1]
        self.process=multiprocessing.Process(target=server,args=(root,self.port));self.process.start()
        for _ in range(100):
            try:
                with socket.create_connection(('127.0.0.1',self.port),timeout=.05):break
            except OSError:time.sleep(.02)
    def tearDown(self):
        self.process.terminate();self.process.join();self.temp.cleanup()
    def request(self,path,headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',self.port,timeout=3)
        conn.request('GET',path,headers=headers or {});response=conn.getresponse()
        result=response.status,dict(response.getheaders()),response.read();conn.close();return result
    def test_range_and_preview_policy(self):
        status,headers,body=self.request('/artifact/test-run/package/video/launch.mp4',{'Range':'bytes=2-5'})
        self.assertEqual(status,206);self.assertEqual(body,b'2345')
        self.assertEqual(headers['Content-Range'],'bytes 2-5/10')
        self.assertIn("script-src 'none'",headers['Content-Security-Policy'])
    def test_host_and_private_paths_rejected(self):
        self.assertEqual(self.request('/',{'Host':'evil.example'})[0],403)
        self.assertEqual(self.request('/artifact/test-run/input/private.txt')[0],404)
        self.assertEqual(self.request('/artifact/test-run/package/../input/private.txt')[0],404)
        self.assertEqual(self.request('/artifact/test-run/package/video/launch.mp4',{'Range':'bytes=20-'})[0],416)

    def test_preview_constrains_deliverables_and_regular_files(self):
        self.assertEqual(self.request('/artifact/test-run/package/website/style.css')[0],200)
        self.assertEqual(self.request('/artifact/test-run/package/website/pipe.css')[0],404)
        self.assertEqual(self.request('/artifact/test-run/logs/worker.txt')[0],404)
        self.assertEqual(self.request('/artifact/test-run/stages/video/private.json')[0],404)
        status,headers,body=self.request('/artifact/test-run/handoffs/source.json')
        self.assertEqual(status,200)
        self.assertIn(b'"fileCount": 1',body)
        self.assertNotIn(b'private',body)
        self.assertEqual(headers['Cross-Origin-Resource-Policy'],'same-origin')

    def test_dashboard_state_rejects_cross_site_requests(self):
        self.assertEqual(self.request('/api/runs',{'Origin':'https://fixture.invalid'})[0],403)
        status,headers,_=self.request('/api/runs')
        self.assertEqual(status,200)
        self.assertEqual(headers['Content-Type'],'application/json')
        self.assertEqual(headers['X-Content-Type-Options'],'nosniff')

if __name__=='__main__':unittest.main()
