# 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
"""Generate a two-step peer comparison via the local API, without a server or API key."""
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from finance_lab.api import create_app
from finance_lab.replay import verify_bundle


def main() -> None:
    with TemporaryDirectory() as work, TestClient(create_app(Path(work) / 'demo.duckdb')) as client:
        client.get('/api/v1/workspace', params={'sample': 'us_sic3711'}).raise_for_status()
        study_id = None
        for question in ('2025年福特汽车的毛利率在同业中从高到低排第几？', '换成2023年'):
            response = client.post('/api/v1/parse', json={
                'sample': 'us_sic3711', 'question': question, 'mode': 'rule', 'study_id': study_id,
            })
            response.raise_for_status()
            parsed = response.json()
            candidate = parsed['candidate']
            if candidate['status'] not in ('executable', 'executable_with_defaults'):
                raise RuntimeError(candidate['status'])
            plan = candidate['plan']
            expected = dict(task='peer_compare', sample='us_sic3711', company_code='F',
                            metric='gross_margin_pct', year=2023 if study_id else 2025, order='desc')
            if any(plan.get(k) != v for k, v in expected.items()):
                raise RuntimeError('示例方案与预期不符，已停止确认')
            # Only confirm these fixed demonstration questions, never arbitrary user input.
            request = {k: parsed[k] for k in ('study_id', 'candidate_digest', 'operation_id', 'expected_revision')}
            result = client.post('/api/v1/confirm', json={'sample': 'us_sic3711', **request})
            result.raise_for_status()
            study_id = result.json()['study_id']
        print(result.json()['execution']['step_comparison']['summary_zh'])
        export = client.post('/api/v1/export', json={'sample': 'us_sic3711', 'study_id': study_id})
        export.raise_for_status()
        download = client.get(export.json()['download_zip_url'])
        download.raise_for_status()
        path = Path(work) / 'demo.zip'
        path.write_bytes(download.content)
        if not verify_bundle(path)['ok']:
            raise RuntimeError('示例包未通过离线复算')
        out = Path('reports') / 'peer-comparison.zip'
        out.parent.mkdir(exist_ok=True)
        out.write_bytes(download.content)
        print(f'复算通过，已生成 {out}')


if __name__ == '__main__':
    main()
