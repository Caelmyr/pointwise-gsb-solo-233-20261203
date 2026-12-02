"""Exercise the ordinary paper-shell service through its public endpoints."""
from hashlib import sha256
import json


def verify(call):
    def request(method, route, body=None):
        status, raw = call(method, route, body)
        if status >= 400:
            raise AssertionError((method, route, status, raw[:300]))
        if route.endswith(('.png', '.zip', '.svg')):
            return raw
        return json.loads(raw)
    workspace = request('POST', '/api/workspaces/demo', {})
    root = '/api/workspaces/'+workspace['id']
    sources = request('GET', root)['captures']
    net = next(c['id'] for c in sources if c['measurement']['name'].endswith('Original printed paper net'))
    view = next(c['id'] for c in sources if c['measurement']['name'].endswith('Independent synthetic formed view'))
    checks = {}
    operations = ['paper-faces', 'crease-ledger', 'folded-pose', 'seam-fit', 'shell-view',
                  'surface-probe', 'crossings', 'face-angles', 'cut-guide', 'fold-motion',
                  'silhouette-compare', 'shell-topology', 'crease-ink', 'face-print', 'source-position', 'mark-distance']
    saved = {}
    for op in operations:
        import sys
        print(op, file=sys.stderr)
        result = request('POST', root+'/measure', {'operation':op, 'captures':[net, view] if op=='silhouette-compare' else [net],
                                                  'params':{}, 'save':op in ['shell-view','shell-topology','cut-guide']})
        report = result['report']
        checks[op] = report.get('statistics', report.get('observation', {}))
        if result.get('id'):
            saved[op] = result['id']
            assert request('POST', '/api/results/'+result['id']+'/reproduce', {})['match']
    assert checks['paper-faces']['faces']==6
    assert checks['seam-fit']['unclosed_edges']==0
    assert checks['shell-topology']['vertices']==8 and checks['shell-topology']['edges']==12
    assert checks['shell-topology']['euler_characteristic']==2
    assert abs(checks['shell-topology']['oriented_volume_mm3']-5832)<1e-6
    assert checks['crossings']['crossing_face_pairs']==0
    assert checks['silhouette-compare']['intersection_over_union']==1
    base='/api/results/'+saved['shell-view']
    mesh=request('GET', base+'/paper-mesh.zip')
    assert mesh[:2]==b'PK'
    svg=request('GET', base+'/cut-guide.svg')
    assert b'104mm' in svg and b'100mm' in svg
    picture=request('GET', base+'/view.png')
    assert picture[:8]==b'\x89PNG\r\n\x1a\n'
    return {'workspace':workspace['id'], 'sources':[net,view], 'checks':checks, 'saved':saved,
            'mesh_sha256':sha256(mesh).hexdigest(), 'svg_sha256':sha256(svg).hexdigest(),
            'view_sha256':sha256(picture).hexdigest()}


if __name__=='__main__':
    from urllib.request import Request,urlopen
    import sys
    base=sys.argv[1] if len(sys.argv)>1 else 'http://127.0.0.1:20636'
    def call(method, route, body=None):
        data=json.dumps(body).encode() if body is not None else None
        req=Request(base+route,data=data,method=method,headers={'Content-Type':'application/json'})
        from urllib.error import HTTPError
        try:
            with urlopen(req,timeout=45) as response:
                return response.status,response.read()
        except HTTPError as error:
            return error.code,error.read()
    print(json.dumps(verify(call),indent=2))
