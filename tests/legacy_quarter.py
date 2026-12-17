# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
"""B4 试点的旧季度挂载（``quarter_v1``），只供测试旧快照的读取与复算。

B7-0 起生产路径改用 ``period_store`` 的版本清单；旧快照的元数据里冻结着 ``quarter_v1``，
Panel 仍按原方式读取，这里用原试点文件重建同样的元数据来覆盖这条路径。
B7-1 起年度样本延长到 2016–2025（2021–2025 逐格不变），旧快照的季度数据不再与当前年度文件哈希绑定。
"""
import json
from pathlib import Path

FIXTURE = Path(__file__).with_name('fixtures') / 'quarter_v1_us_sic3711.json'


def attach_pilot(sample, blob, meta):
    if sample != 'us_sic3711' or not meta:
        return meta
    pilot = json.loads(FIXTURE.read_text(encoding='utf-8'))
    return {**meta, 'quarter_v1': pilot['companies']}
