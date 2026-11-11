#!/usr/bin/env python3
"""lab 4 L4-0144 (fixture install tool, run once by hand): ocipull.py REPO TAG OUTDIR [ARCH]: pull one platform of a public Docker Hub image without docker; extract layers into OUTDIR/rootfs
(whiteouts honoured, no device nodes, no setuid bits). Prints the manifest digest and layer digests (each checked)."""
import hashlib, io, json, os, sys, tarfile, urllib.request
repo, tag, out = sys.argv[1], sys.argv[2], sys.argv[3]
arch = sys.argv[4] if len(sys.argv) > 4 else 'arm64'
tok = json.load(urllib.request.urlopen('https://auth.docker.io/token?service=registry.docker.io&scope=repository:%s:pull' % repo))['token']
ACC = ('application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, '
       'application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json')
def get(path, accept=ACC):
    r = urllib.request.Request('https://registry-1.docker.io/v2/%s/%s' % (repo, path), headers={'Authorization': 'Bearer ' + tok, 'Accept': accept})
    return urllib.request.urlopen(r, timeout=600).read()
idx = json.loads(get('manifests/' + tag))
if 'manifests' in idx:
    d = [m for m in idx['manifests'] if m.get('platform', {}).get('architecture') == arch and m['platform'].get('os') == 'linux'][0]['digest']
    man = json.loads(get('manifests/' + d))
else:
    d, man = tag, idx
root = os.path.join(out, 'rootfs'); os.makedirs(root, exist_ok=True)
cfg = get('blobs/' + man['config']['digest'])
open(os.path.join(out, 'config.json'), 'wb').write(cfg)
info = {'repo': repo, 'tag': tag, 'manifest': d, 'layers': []}
for l in man['layers']:
    blob = get('blobs/' + l['digest'])
    assert 'sha256:' + hashlib.sha256(blob).hexdigest() == l['digest'], 'digest mismatch'
    info['layers'].append(l['digest'])
    with tarfile.open(fileobj=io.BytesIO(blob), mode='r:*') as t:
        for m in t.getmembers():
            name = os.path.normpath(m.name).lstrip('/')
            if name.startswith('..'):
                continue
            base = os.path.basename(name); dn = os.path.dirname(name)
            if base == '.wh..wh..opq':
                continue
            if base.startswith('.wh.'):
                p = os.path.join(root, dn, base[4:])
                if os.path.islink(p) or os.path.isfile(p): os.unlink(p)
                continue
            if m.ischr() or m.isblk() or m.isfifo():
                continue
            m.mode &= 0o777
            m.uid = m.gid = os.getuid(); m.uname = m.gname = ''
            p = os.path.join(root, name)
            if (m.isfile() or m.issym() or m.islnk()) and (os.path.lexists(p)) and not os.path.isdir(p):
                os.unlink(p)
            try:
                t.extract(m, root, set_attrs=m.isfile() or m.isdir(), filter='fully_trusted' if hasattr(tarfile, 'data_filter') else None) if hasattr(tarfile, 'data_filter') else t.extract(m, root, set_attrs=True)
            except (OSError, tarfile.TarError) as e:
                print('skip', name, type(e).__name__, file=sys.stderr)
json.dump(info, open(os.path.join(out, 'pull.json'), 'w'), indent=1)
print(json.dumps(info))
