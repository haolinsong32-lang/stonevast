#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""石广 PRL 区块浏览器 API — 只读代理 Pearl 节点 RPC"""
import json
import re
import base64
import time
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs
import socketserver

class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True

CONF = '/opt/pearl-rootfs/opt/pearld.conf'
_cfg = open(CONF).read()

def cfg(key):
    m = re.search(rf'^{key}=(.*)$', _cfg, re.M)
    return m.group(1).strip() if m else ''

RPC_URL = 'http://127.0.0.1:44107/'
AUTH = 'Basic ' + base64.b64encode(f"{cfg('rpcuser')}:{cfg('rpcpass')}".encode()).decode()

_cache = {}
_cache_lock = threading.Lock()

def rpc(method, params=None):
    data = json.dumps({"jsonrpc": "1.0", "id": 1, "method": method, "params": params or []}).encode()
    req = urllib.request.Request(RPC_URL, data=data, headers={
        'Content-Type': 'application/json', 'Authorization': AUTH})
    body = json.loads(urllib.request.urlopen(req, timeout=25).read())
    if body.get('error'):
        raise RuntimeError(body['error'])
    return body.get('result')

def cached(key, ttl, fn):
    now = time.time()
    with _cache_lock:
        item = _cache.get(key)
        if item and now - item[0] < ttl:
            return item[1]
    value = fn()
    with _cache_lock:
        _cache[key] = (now, value)
    return value

def block_summary(height):
    h = rpc('getblockhash', [height])
    b = rpc('getblock', [h, 1])
    return {
        'height': b['height'],
        'hash': b['hash'],
        'time': b['time'],
        'size': b['size'],
        'txcount': len(b.get('tx', [])),
        'difficulty': b.get('difficulty'),
        'prev': b.get('previousblockhash'),
    }

def latest_blocks(limit=20):
    tip = rpc('getblockcount')
    out = []
    for i in range(max(0, tip - limit + 1), tip + 1):
        try:
            out.append(block_summary(i))
        except Exception:
            pass
    out.reverse()
    return {'tip': tip, 'blocks': out}

def block_detail(identifier):
    ref = identifier
    if isinstance(ref, str) and ref.isdigit():
        ref = rpc('getblockhash', [int(ref)])
    b = rpc('getblock', [ref, 1])
    txids = b.get('tx', [])
    txs = []
    for txid in txids[:50]:
        try:
            t = rpc('getrawtransaction', [txid, 1])
            txs.append({
                'txid': t.get('txid'),
                'vout': len(t.get('vout', [])),
                'vin': len(t.get('vin', [])),
                'value': round(sum(float(o.get('value', 0)) for o in t.get('vout', [])), 8),
            })
        except Exception:
            txs.append({'txid': txid, 'vout': 0, 'vin': 0, 'value': None})
    return {
        'height': b['height'],
        'hash': b['hash'],
        'time': b['time'],
        'size': b['size'],
        'version': b.get('version'),
        'merkleroot': b.get('merkleroot'),
        'difficulty': b.get('difficulty'),
        'prev': b.get('previousblockhash'),
        'txcount': len(txids),
        'txs': txs,
        'truncated': len(txids) > 50,
    }

def tx_detail(txid):
    t = rpc('getrawtransaction', [txid, 1])
    return {
        'txid': t.get('txid'),
        'time': t.get('time'),
        'blockhash': t.get('blockhash'),
        'confirmations': t.get('confirmations'),
        'vin': len(t.get('vin', [])),
        'vout': [{'value': o.get('value'), 'n': o.get('n')} for o in t.get('vout', [])[:20]],
    }

def info():
    def build():
        ci = rpc('getblockchaininfo')
        ni = rpc('getnetworkinfo')
        tip = ci.get('blocks')
        recent = [block_summary(tip - i) for i in range(min(3, tip + 1))]
        return {
            'chain': ci.get('chain'),
            'blocks': tip,
            'hash': ci.get('bestblockhash'),
            'difficulty': ci.get('difficulty'),
            'connections': ni.get('connections'),
            'version': ni.get('subversion'),
            'recent': recent,
            'updated': int(time.time()),
        }
    return cached('info', 8, build)

class Handler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ('/info', '/api/explorer/info'):
                return self._send(200, {'ok': True, 'data': info()})
            if u.path in ('/blocks', '/api/explorer/blocks'):
                limit = min(int(q.get('limit', ['20'])[0]), 50)
                return self._send(200, {'ok': True, 'data': cached(f'blocks{limit}', 5, lambda: latest_blocks(limit))})
            if u.path.startswith('/block/') or u.path.startswith('/api/explorer/block/'):
                ident = u.path.rstrip('/').split('/')[-1]
                return self._send(200, {'ok': True, 'data': cached('b' + ident, 60, lambda: block_detail(ident))})
            if u.path.startswith('/tx/') or u.path.startswith('/api/explorer/tx/'):
                txid = u.path.rstrip('/').split('/')[-1]
                return self._send(200, {'ok': True, 'data': cached('t' + txid, 60, lambda: tx_detail(txid))})
            if u.path in ('/health', '/api/explorer/health'):
                return self._send(200, {'ok': True, 'tip': rpc('getblockcount')})
            return self._send(404, {'ok': False, 'err': 'not_found'})
        except Exception as e:
            return self._send(500, {'ok': False, 'err': str(e)[:200]})

    def log_message(self, *args):
        pass

if __name__ == '__main__':
    server = ThreadingHTTPServer(('127.0.0.1', 8792), Handler)
    print('explorer api on 127.0.0.1:8792', flush=True)
    server.serve_forever()
