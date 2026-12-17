"""旧操作 ``quarter_series``：只用于复算历史季度研究（B4 试点，以及 G3-6 以前写入的 g3-ops-v6 记录）。

新计划用 ``series`` / ``company_compare`` 的 ``period`` 参数，新请求使用本操作会被拒绝。
"""
import json

from ..dictionary import get_metric
from ..periods import LEGACY_QUARTER_MODES, decode
from ..quarters import quarter_change, single_quarter, trailing_margin, ttm
from ..sources.edgar.quarters import FIELDS

MODES = LEGACY_QUARTER_MODES
STOCKS = {'assets', 'total_liabilities'}


def check(panel, args) -> str | None:
    if str(args['year']) not in panel.quarter_data.get(args['company'], {}):
        return '快照没有所选公司的该财季数据'
    metric, mode = args['metric'], args['mode']
    if metric not in (*FIELDS, 'net_margin') or (metric == 'net_margin' and mode != 'ttm') or (metric in STOCKS and mode == 'ttm'):
        return '该指标不支持所选季度口径'
    return None


def _evidence(x, num):
    e = dict(field=x.inputs[0].field, year=x.year, quarter=x.quarter, method=x.method, value=num(x.value),
             filings=[f.accession for f in x.inputs])
    if x.rounding:  # 直接披露与累计差分只差取整：取直接披露值，差分结果一并保留
        r = x.rounding
        e['rounding'] = dict(calculated=num(r['calculated']), difference=num(r['difference']), unit=r['unit'],
                             filings=[f.accession for f in r['inputs']])
    return e


def execute(panel, args):
    from ..ops.engine import num, _signal

    code, year, metric, mode = (args[k] for k in ('company','year','metric','mode'))
    data = panel.quarter_data[code]
    cache = {}
    conflicts = []
    def point(field, index):
        y, i = divmod(index,4)
        q = i+1
        key = field,y
        if key not in cache:
            obs = {}
            for raw in data.get(str(y),[]):
                if raw['field'] != field:
                    continue
                f = decode(json.dumps(raw))
                p = f.period
                if (p.company_id != f'SEC:{int(panel.edgar_ciks[code]):010d}' or p.fiscal_year!=y
                        or not f.filed_at or f.currency!='USD' or f.unit!='USD' or f.basis!='reported'):
                    raise ValueError('披露与公司、财年或币种不符')
                slot = (p.fiscal_quarter or 4,p.period_type)
                if slot in obs:
                    raise ValueError('同一期间多条披露')
                obs[slot] = f
            cache[key] = obs
        obs = cache[key]
        cur = obs.get((q,'FY' if q==4 else 'Q' if field in STOCKS else 'YTD'))
        if not cur:
            raise ValueError(f'{y} 财年 Q{q} 缺少可匹配的{get_metric(field)["zh_name"]}')
        if field in STOCKS:
            return single_quarter(cur)
        previous, direct = obs.get((q-1,'YTD')), obs.get((q,'Q'))
        try:
            return single_quarter(cur, previous, direct=direct)
        except ValueError as exc:
            if direct and previous and '冲突' in str(exc):
                conflicts.append(dict(year=y, quarter=q, field=field,
                                      reported=str(direct.value), calculated=str(single_quarter(cur, previous).value),
                                      filings=[cur.accession, previous.accession]))
            raise

    rows, signals = [], []
    for q in range(1,5) if args['quarter']=='all' else [int(args['quarter'])]:
        conflicts.clear()
        idx = year*4+q-1
        row = dict(year=year,quarter=q,value=None)
        try:
            if mode=='ttm':
                def four(field):
                    return [point(field,j) for j in range(idx-3,idx+1)]
                if metric=='net_margin':
                    a,b = four('profit'), four('revenue')
                    value, inputs = trailing_margin(a,b), a+b
                else:
                    win = ttm(four(metric))
                    value, inputs = win.value, win.points
            else:
                current = point(metric, idx)
                if mode=='level':
                    value, inputs = current.value, [current]
                else:
                    win = quarter_change(current, point(metric,idx-(4 if mode=='yoy' else 1)),mode=mode)
                    value, inputs = win.value, win.points
            row.update(value=num(value), start=inputs[0].start if mode=='ttm' else inputs[-1].start,
                       end=inputs[-1].end, filed=max(x.available_on for x in inputs),
                       evidence=[_evidence(x, num) for x in inputs])
        except ValueError as exc:
            row['reason'] = str(exc)
            if conflicts:
                clash = conflicts[0]
                row['conflict'] = clash
                row['reason'] = (f'{clash["year"]} Q{clash["quarter"]} {get_metric(clash["field"])["zh_name"]}冲突'
                                 f'，直接披露 {clash["reported"]} 美元，累计差分 {clash["calculated"]} 美元')
            signals.append(_signal('target_missing',f'{year} Q{q} · {exc}'))
        rows.append(row)
    label = '季末' if metric in STOCKS and mode=='level' else MODES[mode]
    m = dict(metric_id=metric,zh_name=label+get_metric(metric)['zh_name'],unit=get_metric(metric)['unit'],
             points=rows,available_n=sum(r['value'] is not None for r in rows))
    return dict(code=code,name=panel.name(code),year=year,mode=mode,metrics=[m]), signals
