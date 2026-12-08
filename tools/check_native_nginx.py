"""Real nginx routing smoke test against disposable loopback upstream fixtures.

Does not start Maharych or claim live AI/DB integration. Refuses occupied ports.
"""
import argparse
import base64
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import struct
import subprocess
import threading
import time

ROOT = Path(__file__).resolve().parents[1]

class Fixture(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get('Upgrade', '').lower() == 'websocket':
            key = self.headers['Sec-WebSocket-Key']
            accept = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', accept)
            self.end_headers()
            first, second = self.rfile.read(2)
            size = second & 127
            mask = self.rfile.read(4)
            data = self.rfile.read(size)
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            assert first == 0x82 and second & 128
            self.wfile.write(bytes([0x82, len(payload)])+payload)
            self.wfile.flush()
            self.close_connection = True
            return
        payload=json.dumps({'upstream':self.server.server_port,'path':self.path,
                            'host':self.headers.get('Host'),
                            'forwarded_host':self.headers.get('X-Forwarded-Host'),
                            'forwarded_proto':self.headers.get('X-Forwarded-Proto')}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Set-Cookie','fixture=session; Path=/; HttpOnly; SameSite=Lax')
        self.end_headers()
        self.wfile.write(payload)

def receive_exact(connection, size):
    data=b''
    while len(data)<size:
        part=connection.recv(size-len(data))
        if not part: raise AssertionError('Socket closed early')
        data+=part
    return data

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--nginx',type=Path,default=ROOT/'.tools/nginx/nginx-1.31.7/nginx.exe')
    args=parser.parse_args()
    for port in (3000,8080,8090):
        with socket.socket() as probe:
            if probe.connect_ex(('127.0.0.1',port))==0:
                raise SystemExit(f'Port {port} occupied; stop this smoke test, do not kill existing services.')
    prefix=ROOT/'tmp/nginx-smoke'
    for part in ('logs','temp','client_body_temp','proxy_temp'):
        (prefix/part).mkdir(parents=True,exist_ok=True)
    command=[str(args.nginx.resolve()),'-p',prefix.as_posix()+'/', '-c',str(ROOT/'deploy/nginx/nginx.conf')]
    subprocess.run(command+['-t'],check=True)
    servers=[]
    process=None
    findings=[]
    try:
        for port in (3000,8080):
            server=ThreadingHTTPServer(('127.0.0.1',port),Fixture)
            servers.append(server)
            threading.Thread(target=server.serve_forever,daemon=True).start()
        flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
        process=subprocess.Popen(command+['-g','daemon off;'],creationflags=flags)
        for _ in range(50):
            if process.poll() is not None: raise AssertionError('Nginx exited')
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1',8090))==0: break
            time.sleep(.1)
        for path,upstream in [('/',3000),('/_next/fixture.js',3000),('/api/auth/session',3000),
                              ('/api/v1/health',8080),('/swagger/index.html',8080),
                              ('/api/v1/interviews?page=2&pageSize=10',8080)]:
            conn=http.client.HTTPConnection('localhost',8090,timeout=5)
            conn.request('GET',path)
            response=conn.getresponse()
            data=json.loads(response.read())
            assert response.status==200 and data['upstream']==upstream and data['path']==path,data
            assert data['host']=='localhost:8090' and data['forwarded_host']=='localhost:8090'
            assert data['forwarded_proto']=='http'
            assert 'HttpOnly' in response.getheader('Set-Cookie')
            conn.close()
            findings.append({'path':path,'upstream':upstream,'status':'passed'})
        with socket.create_connection(('127.0.0.1',8090),timeout=5) as ws:
            key=base64.b64encode(b'0123456789abcdef').decode()
            ws.sendall((f'GET /api/v1/interviews/fixture/audio?token=synthetic-token HTTP/1.1\r\n'
                        f'Host: localhost:8090\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                        f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
            headers=b''
            while not headers.endswith(b'\r\n\r\n'): headers+=receive_exact(ws,1)
            assert headers.startswith(b'HTTP/1.1 101'),headers
            payload=b'binary-audio-fixture'
            mask=b'abcd'
            ws.sendall(bytes([0x82,0x80|len(payload)])+mask+bytes(b^mask[i%4] for i,b in enumerate(payload)))
            assert receive_exact(ws,2)==bytes([0x82,len(payload)])
            assert receive_exact(ws,len(payload))==payload
        findings.append({'path':'WebSocket binary echo','status':'passed'})
    finally:
        if process and process.poll() is None:
            subprocess.run(command+['-s','quit'],check=True)
            process.wait(timeout=10)
        for server in servers:
            server.shutdown()
            server.server_close()
    access=(prefix/'logs/access.log').read_text()
    assert 'synthetic-token' not in access and 'token=' not in access
    report={'scope':'real nginx; fake HTTP/WebSocket upstreams; not Maharych E2E',
            'cases':findings,'jwt_query_absent_from_access_log':True}
    print(json.dumps(report,indent=2))

if __name__=='__main__': main()
