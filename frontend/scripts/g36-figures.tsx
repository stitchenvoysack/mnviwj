// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
/** 渲染两套真实输入结构，核对同一个视图中的排序、分母、单位与缺口。 */
import assert from 'node:assert/strict';
import { renderToStaticMarkup as render } from 'react-dom/server';
import { AnnualSeries, ComparisonBars, DupontBridge, RankingTable } from '../src/components/results/SharedFigures';
import { CatalogProvider } from '../src/lib/catalog';

const name = '资产负债率';
const quick = [{code:'A', name:'甲', rank:1, metric_value:19.04, percentile:25, is_target:true},
               {code:'B', name:'乙', rank:1, metric_value:19.04, percentile:25}];
const ops = quick.map(r => ({name:r.name, code:r.code, rank:r.rank, value:{value:r.metric_value}, percentile:{value:r.percentile}}));
const a = render(<RankingTable rows={quick} metric={name} unit="%" />);
assert.equal(a, render(<RankingTable rows={ops} metric={name} unit="%" target="A"/>));
assert.match(a,/19.04%/);
assert.equal(a.match(/row-target/g)?.length,1);

const pts = [{year:2021,value:0}, {year:2022,value:null}, {year:2023,value:{value:25}}];
const series = render(<AnnualSeries points={pts} div={1} unit="%" label="净利率" />);
assert.equal(series.match(/<polyline/g)?.length,2);
assert.match(series,/缺失/);
assert.doesNotMatch(series,/NaN|Infinity/);
const groups = render(<ComparisonBars groups={[{n:2, rate:{value:0.5}}, {n:0, rate:0}]} mean={false} condition="毛利率" />);
assert.match(groups,/50.0%/);
assert.match(groups,/无样本/);
const bridge = (c: Record<string,unknown>) => render(<CatalogProvider catalog={null}>
  <DupontBridge order={['a','b','c']} data={{base_year:2023,year:2024,roe_base:{value:30},roe_curr:{value:33}}} contributions={c}/>
</CatalogProvider>);
assert.match(bridge({a:'5/2',b:'1/2',c:0}),/<svg/);
assert.match(bridge({a:'5/2',b:'1/2'}),/分解数据不完整/);
console.log('G3-6 shared figures OK');
