#!/usr/bin/env python3
"""TLS probe server: terminate HTTPS from the camera and log every request.
usage: tls_probe_server.py --cert fullchain.pem --key key.pem [--port 443] [--status 404] [--body JSON] [--keepalive]
"""
import argparse, datetime, ssl, sys, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = None
RESP_STATUS, RESP_BODY, KEEPALIVE, CT = 404, b'{"code":404}', False, 'application/json'
def now(): return datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]
def w(rec):
    with open(LOG, 'a') as f: f.write(rec); f.flush()
    print(rec, end='', flush=True)

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
    def _h(self):
        ts = now(); peer = self.client_address
        try: ver, cs = self.connection.version(), self.connection.cipher()
        except Exception: ver, cs = '?', ('?',)
        sni = getattr(self.connection, '_sni', None)
        n = int(self.headers.get('Content-Length') or 0)
        body = self.rfile.read(n) if n > 0 else b''
        rec = (f"[{ts}] {peer[0]}:{peer[1]} tls={ver} {cs[0]} sni={sni}\n"
               f"    {self.command} {self.path} {self.request_version}\n")
        for k, v in self.headers.items(): rec += f"    {k}: {v}\n"
        if body: rec += f"    body[{len(body)}]: {body[:600]!r}\n"
        rec += f"    -> {RESP_STATUS} ({len(RESP_BODY)} B)\n"
        w(rec)
        self.send_response(RESP_STATUS)
        self.send_header('Content-Type', CT); self.send_header('Content-Length', str(len(RESP_BODY)))
        if not KEEPALIVE: self.send_header('Connection', 'close')
        self.end_headers(); self.wfile.write(RESP_BODY)
        if not KEEPALIVE: self.close_connection = True
    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_PATCH = do_OPTIONS = _h

class S(ThreadingHTTPServer):
    daemon_threads = True; allow_reuse_address = True
    def finish_request(self, req, addr):
        try:
            tls = CTX.wrap_socket(req, server_side=True)
        except Exception as e:
            w(f"[{now()}] {addr[0]}:{addr[1]} HANDSHAKE FAIL: {type(e).__name__}: {e}\n")
            try: req.close()
            except Exception: pass
            return
        try: self.RequestHandlerClass(tls, addr, self)
        except Exception as e:
            w(f"[{now()}] {addr[0]}:{addr[1]} HANDLER: {type(e).__name__}: {e}\n")
        finally:
            try: tls.close()
            except Exception: pass

def main():
    global LOG, RESP_STATUS, RESP_BODY, KEEPALIVE, CT, CTX
    ap = argparse.ArgumentParser()
    ap.add_argument('--cert', required=True); ap.add_argument('--key', required=True)
    ap.add_argument('--bind', default='0.0.0.0'); ap.add_argument('--port', type=int, default=443)
    ap.add_argument('--status', type=int, default=404); ap.add_argument('--body', default='{"code":404}')
    ap.add_argument('--ct', default='application/json'); ap.add_argument('--keepalive', action='store_true')
    ap.add_argument('--log', default='/tmp/tls_probe.log'); a = ap.parse_args()
    LOG, RESP_STATUS, RESP_BODY, KEEPALIVE, CT = a.log, a.status, a.body.encode(), a.keepalive, a.ct
    CTX = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    CTX.load_cert_chain(a.cert, a.key)
    CTX.minimum_version = ssl.TLSVersion.TLSv1_2
    CTX.sni_callback = lambda ss, name, ctx: setattr(ss, '_sni', name)
    srv = S((a.bind, a.port), H)
    w(f"[{now()}] listening {a.bind}:{a.port} cert={a.cert} status={a.status} keepalive={a.keepalive}\n")
    try: srv.serve_forever()
    except KeyboardInterrupt: pass

if __name__ == '__main__': main()
