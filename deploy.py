#!/usr/bin/env python3
# Direct-upload deploy to Cloudflare Pages, stdlib only (wrangler is unavailable).
# Dance: upload-token JWT -> check-missing -> upload assets -> upsert-hashes -> deployment manifest.
import base64
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import uuid

ACCOUNT = os.environ['CF_ACCOUNT_REMAKE']
TOKEN = os.environ['CLOUDFLARE_API_TOKEN']
PROJECT = 'and-per-se-and'
SITE_DIR = os.path.dirname(os.path.abspath(__file__))
API = 'https://api.cloudflare.com/client/v4'

try:
    from blake3 import blake3  # wrangler's real hash, if the package happens to exist
    def file_hash(b64, ext):
        return blake3((b64 + ext).encode()).hexdigest()[:32]
    print('hashing with blake3')
except ImportError:
    def file_hash(b64, ext):  # ponytail: sha256 keys; works if server treats keys as opaque
        return hashlib.sha256((b64 + ext).encode()).hexdigest()[:32]
    print('hashing with sha256 (blake3 unavailable)')


def req(url, data=None, headers=None, method=None):
    # urllib's SSL certs are broken on this Python build; curl works, so use curl
    cmd = ['curl', '-s', '-X', method or ('POST' if data is not None else 'GET'), url]
    for k, v in (headers or {}).items():
        cmd += ['-H', f'{k}: {v}']
    tmp = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        if not isinstance(data, bytes):
            cmd += ['-H', 'Content-Type: application/json']
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.write(body)
        tmp.close()
        cmd += ['--data-binary', f'@{tmp.name}']
    out = subprocess.run(cmd, capture_output=True, text=True).stdout
    if tmp:
        os.unlink(tmp.name)
    resp = json.loads(out)
    if not resp.get('success', True):
        print(f'API error on {url}: {json.dumps(resp.get("errors"))[:500]}', file=sys.stderr)
        sys.exit(1)
    return resp


# collect files
manifest = {}
assets = {}
for root, dirs, files in os.walk(SITE_DIR):
    dirs[:] = [d for d in dirs if d not in ('.git', 'node_modules')]
    for f in files:
        if f == '.DS_Store':
            continue
        full = os.path.join(root, f)
        rel = '/' + os.path.relpath(full, SITE_DIR)
        with open(full, 'rb') as fh:
            b64 = base64.b64encode(fh.read()).decode()
        ext = os.path.splitext(f)[1][1:]
        h = file_hash(b64, ext)
        manifest[rel] = h
        ct = mimetypes.guess_type(f)[0] or 'application/octet-stream'
        assets[h] = {'key': h, 'value': b64, 'metadata': {'contentType': ct}, 'base64': True}

print(f'{len(manifest)} files: {sorted(manifest)}')

auth = {'Authorization': f'Bearer {TOKEN}'}
jwt = req(f'{API}/accounts/{ACCOUNT}/pages/projects/{PROJECT}/upload-token', headers=auth)['result']['jwt']
jwt_auth = {'Authorization': f'Bearer {jwt}'}

missing = req(f'{API}/pages/assets/check-missing', {'hashes': list(assets)}, jwt_auth)['result']
print(f'{len(missing)} assets to upload')
if missing:
    req(f'{API}/pages/assets/upload', [assets[h] for h in missing], jwt_auth)
req(f'{API}/pages/assets/upsert-hashes', {'hashes': list(assets)}, jwt_auth)

# deployment: multipart form with a manifest field
boundary = uuid.uuid4().hex
mjson = json.dumps(manifest)
body = (f'--{boundary}\r\nContent-Disposition: form-data; name="manifest"\r\n\r\n{mjson}\r\n'
        f'--{boundary}--\r\n').encode()
dep = req(f'{API}/accounts/{ACCOUNT}/pages/projects/{PROJECT}/deployments', body,
          {**auth, 'Content-Type': f'multipart/form-data; boundary={boundary}'})
r = dep['result']
print('deployment:', r['id'], '->', r['url'])
