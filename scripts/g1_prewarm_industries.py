"""Build (or rebuild) the G1 evaluation industries from SEC EDGAR so demos and tests work offline.

用法（在 finance-lab 目录）：
    .isolated/bin/python scripts/g1_prewarm_industries.py              # 默认评测行业
    .isolated/bin/python scripts/g1_prewarm_industries.py 2086 3674    # 指定 SIC 代码
    FINANCE_LAB_EDGAR_OFFLINE=1 .isolated/bin/python scripts/g1_prewarm_industries.py   # 只用本地缓存

需要在 .env 中设置 SEC_USER_AGENT（SEC 要求的联系方式）。原始响应缓存在 data/cache/edgar/，
样本写入 samples/edgar/us_sic<代码>/。
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from finance_lab.sources.base import SourceError  # noqa: E402
from finance_lab.sources.edgar.build import BuildProgress, build_industry_sample  # noqa: E402

EVAL_SICS = ('2834', '3711', '4911', '6021', '6022')


def main(sics: list[str]) -> int:
    rc = 0
    for sic in sics or EVAL_SICS:
        t = time.time()

        def show(p: BuildProgress, sic: str = sic) -> None:
            if p.stage != 'companies' or p.done % 20 == 0:
                print(f'  [{sic}] {p.stage} {p.done}/{p.total} {p.message}', flush=True)

        try:
            r = build_industry_sample(sic, progress=BuildProgress(callback=show))
        except SourceError as exc:
            print(f'失败 SIC {sic}: {exc.code} {exc}', flush=True)
            rc = 1
            continue
        print(
            f"完成 {r['title']}：{r['members']} 家，{r['rows']} 行；排除 {r['excluded']}；"
            f"网络请求 {r['network_requests']}，缓存命中 {r['cache_hits']}，用时 {time.time() - t:.0f}s",
            flush=True,
        )
    return rc


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
