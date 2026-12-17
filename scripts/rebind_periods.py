"""年度样本替换后（例如 B7-1 延长年限），把现有季度版本重新绑定到新的年度 panel.csv。

季度披露数据和证据文件原样沿用，只更新清单中的年度哈希并记录来源版本；发布为新版本，旧版本保留可回滚。
"""
import argparse
import hashlib
import json

from finance_lab import period_store
from finance_lab.samples import SAMPLES


def rebind(sample: str) -> str:
    vdir = period_store.current_version(sample)
    if vdir is None:
        raise SystemExit(f'{sample}: 没有季度版本')
    manifest = json.loads((vdir / 'manifest.json').read_bytes())
    data = json.loads((vdir / manifest['data']['file']).read_bytes())
    extra = {f.name: json.loads(f.read_bytes()) for f in sorted(vdir.glob('*.json'))
             if f.name not in ('manifest.json', manifest['data']['file'])}
    sha = hashlib.sha256(SAMPLES[sample][1].read_bytes()).hexdigest()
    if manifest['annual']['panel_csv_sha256'] == sha:
        return manifest['version']
    for k in ('schema', 'data', 'version', 'evidence_sha256'):
        manifest.pop(k, None)
    manifest['annual'] = {**manifest['annual'], 'panel_csv_sha256': sha,
                          'rebound_from': vdir.name}
    return period_store.publish(sample, manifest, data, extra)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('sample', nargs='+')
    for s in ap.parse_args().sample:
        print(s, rebind(s))
