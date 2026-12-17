# 财报研究助手｜字段契约与指标公式冻结稿（v2 · B1 / D2 共用）

2026-12-13 · 基于提交 `f6ae763` 与 D2-1 三家公司实测（`reports/d2_pilot_summary.json`）冻结

---

## 一、B0 历史兼容性冻结基线

在 B1 底层重构开始前，已通过 [freeze_b0_baseline.py](../scripts/freeze_b0_baseline.py) 在 `f6ae763` 固化历史产物：
- **兼容性测试集**：[tests/fixtures/b0_frozen/](../tests/fixtures/b0_frozen/)（含 `demo` / `annual` / `private` 的 0.1 单文件 JSON、旧版 ZIP 导出包、v1 CSV/JSON 模板与 `golden_summary.json`）
- **旧版数据库副本**：`data/b0_frozen/b0_baseline.duckdb`（本地留存，不进 Git）
- **兼容性红线**：[test_b0_frozen_compat.py](../tests/test_b0_frozen_compat.py) 在 B1 全程必须保持 100% 通过，且旧版结果编号（`ea6adbd58d620bf1`、`bd5fbc9266b3ae57`、`bbaea5a9811bed40`）逐字节不变，`RULE_VERSION` 保持 `'0.1'` 不变。

---

## 二、研究行业双层口径与 D2-1 候选探测结论

### 1. 双层行业结构
| 层级 | 字段 / 标签 | 冻结值与说明 |
|---|---|---|
| 一级研究范围 | `industry` | `酒、饮料和精制茶制造业`（中国上市公司协会 / 证监会分类标准 `008001`，行业编码 `C15`） |
| 二级样本标签 | `sub_industry` | `白酒`、`啤酒`、`软饮料`、`其他酒类`（依据申银万国 `008003` / 巨潮 `008002` / 东财行业细分冻结，用于同业细比；v1 CSV 单列模式不强制要求） |
| 企业层级 | `code` / `company_id` | 保留前导零并映射标准市场前缀（`SH`/`SZ`/`BJ`），用于 `company_lookup` 单家分析 |

> 历史演示样本 `samples/annual_reports/panel.csv` 继续保留 `'白酒样本'` 标签，不改动以保护旧结果编号 `bbaea5a9811bed40`。

### 2. C15 候选冻结预览（截至 `2024-12-31`，固化清单 [c15_candidates_2024.json](../samples/c15_candidates_2024.json)）
- **分类截止日**：显式限定采用 `变更日期 <= 2024-12-31` 的证监会行业分类记录（`008001`）。
- **初步池**：东财 `stock_yjbb_em(20241231)` 中 `白酒Ⅱ` (20) + `非白酒` (18) + `饮料乳品` (30) = **68 家**。
- **规则筛除（32 家）**：非 C15 乳品/食品制造业（如伊利股份、贝因美等）、北交所/B 股（920xxx/200596）、ST/*ST（ST 椰岛、*ST 尼雅）、上市未满 5 年（如均瑶健康 `2020-08-18`、李子园 `2021-02-08`）。
- **通过初筛（36 家，`C15` + 非 ST + `list_date <= 2019-12-31`）**：`白酒` **19 家**、`啤酒` **6 家**、`其他酒类` **6 家**、`软饮料` **5 家**（高于 30 家满标准目标）。可追踪候选名单及逐家筛除理由已固化至 Git 受控清单 [samples/c15_candidates_2024.json](../samples/c15_candidates_2024.json)。

---

## 三、D2-1 三家公司小规模试取实测（276 格）

样本：`600519` 贵州茅台（白酒）、`600809` 山西汾酒（白酒）、`600600` 青岛啤酒（啤酒），期间 `2021–2024`（12 个企业-年度）。

- **可用覆盖率**：**268 / 276**（97.1% 非空），缺失仅 **8 格**：
  - `notes_receivable`（`NOTE_RECE`）缺 7 格（茅台 2021；汾酒 2021–2024；青啤 2023–2024；部分公司期末无应收票据余额在接口中返回 `None`）。
  - `ar`（`ACCOUNTS_RECE`）缺 1 格（茅台 2021 年报该项空缺，`NOTE_ACCOUNTS_RECE` 亦为 `None`）。
  - 其余 21 个字段（含 `RESEARCH_EXPENSE`、`CONSTRUCT_LONG_ASSET`、`PARENT_NETPROFIT` 等）**100% 满覆**。
- **会计恒等式校验**：**12 / 12 全数通过**（`total_assets == total_liabilities + total_equity` 误差均为 `0.00`/`0.0`，且均满足 `parent_equity <= total_equity`、`current_assets <= assets`）。
- **24 格历史回归校验**：`600519` 与 `600809` 在 `2022–2024` 的 `ar`、`revenue`、`assets`、`profit` 共 **24 / 24 逐分一致**。
- **关键列名实测提醒**：
  1. 茅台 2022–2024 的 `TOTAL_OPERATE_INCOME`（含财务公司利息收入）显著大于 `OPERATE_INCOME`，契约严格锁定 `OPERATE_INCOME` 为 `revenue`。
  2. `ME_RESEARCH_EXPENSE` 在 3 家试点公司全为 `None`，研发费用实测稳定位于 `RESEARCH_EXPENSE`。
  3. 3 家试点公司的 `FINANCE_EXPENSE` 均为负数（反映净利息收入），`CONSTRUCT_LONG_ASSET` 均为正值现金流出。
  4. 当 `NOTE_RECE` 与 `ACCOUNTS_RECE` 同时存在时（如茅台 2022–2024、青啤 2021–2022），二者之和精确等于 `NOTE_ACCOUNTS_RECE`。

---

## 四、B1 + D2 共用 23 字段契约表

**验收标准统一规则**：
- 全库共登记 **23 个标准财报字段**，其中 **15 个核心字段**（含 v1 原 `ar`/`revenue`/`assets`/`profit` 保持原编号不改名），**8 个选填字段**；另在扩展结构中预留 1 个行业特有字段槽位 `reserved_industry_field`。
- 每个企业-年度纳入完整分析面板时：**至少 20 个已登记字段达到可用状态**。
- **核心字段缺失处理**：核心字段或依赖字段缺失时，按具体分析任务独立判定是否排除，并在排除表中记录明确原因（例如仅做盈利增速对比时不因缺 `ar` 而误删）。
- **三态缺失边界（尤其 `notes_receivable` 等选填/应收项目）**：明确区分三种状态：
  1. `confirmed_zero`（年报原文明确列报且余额为零）：可直接作为 `0` 参与计算；
  2. `not_separately_reported`（年报未单独列报或合并至其他科目）：保留为空 `None`，不填零，需在 `field_sources` 注明原因；
  3. `api_missing`（数据接口返回空值，尚未核对原文）：保留为空 `None`，绝不静默当零参与任何计算。

| # | 字段编号 | 中文名称 | 所属报表 | 报表口径 | 时间属性 | 标准单位 | 原始接口与字段 | 符号约定 | 缺失处理 | 级次 | 核验方式 |
|---:|---|---|---|---|---|---|---|---|---|---|---|
| 1 | `cash` | 货币资金 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `MONETARYFUNDS` | 非负 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 2 | `notes_receivable` | 应收票据 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `NOTE_RECE` | 非负 | 留空不填零 | 选填 | 年报资产负债表原文 |
| 3 | `ar` | 应收账款 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `ACCOUNTS_RECE` | 非负（不与应收票据混用） | 留空不填零 | 核心必齐 | 年报资产负债表原文 |
| 4 | `inventory` | 存货 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `INVENTORY` | 非负 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 5 | `current_assets` | 流动资产合计 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_CURRENT_ASSETS` | 非负（≤总资产） | 留空 | 核心必齐 | 年报资产负债表原文 |
| 6 | `fixed_assets` | 固定资产 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `FIXED_ASSET` | 非负 | 留空 | 选填 | 年报资产负债表原文 |
| 7 | `assets` | 总资产 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_ASSETS` | 资产计算须>0 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 8 | `ap` | 应付账款 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `ACCOUNTS_PAYABLE` | 非负 | 留空 | 选填 | 年报资产负债表原文 |
| 9 | `current_liabilities` | 流动负债合计 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_CURRENT_LIAB` | 非负 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 10 | `total_liabilities` | 负债合计 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_LIABILITIES` | 非负 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 11 | `total_equity` | 所有者权益合计 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_EQUITY` | 可正可负 | 留空 | 核心必齐 | 年报资产负债表原文 |
| 12 | `parent_equity` | 归母所有者权益 | 资产负债表 | 合并报表 | 期末余额 | 元 | `stock_balance_sheet_by_yearly_em` · `TOTAL_PARENT_EQUITY` | 可正可负（不与所有者权益合计混用） | 留空 | 核心必齐 | 年报资产负债表原文 |
| 13 | `revenue` | 营业收入 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `OPERATE_INCOME` | 不与营业总收入混用 | 留空 | 核心必齐 | 年报利润表原文 |
| 14 | `cost_of_revenue` | 营业成本 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `OPERATE_COST` | 正数计成本 | 留空 | 核心必齐 | 年报利润表原文 |
| 15 | `sales_expense` | 销售费用 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `SALE_EXPENSE` | 正数计费用 | 留空 | 选填 | 年报利润表原文 |
| 16 | `admin_expense` | 管理费用 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `MANAGE_EXPENSE` | 正数计费用 | 留空 | 选填 | 年报利润表原文 |
| 17 | `rd_expense` | 研发费用 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `RESEARCH_EXPENSE` | 正数计费用 | 留空 | 选填 | 年报利润表原文 |
| 18 | `finance_expense` | 财务费用 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `FINANCE_EXPENSE` | 净支出为正，净利息收入为负 | 留空 | 选填 | 年报利润表原文 |
| 19 | `operating_profit` | 营业利润 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `OPERATE_PROFIT` | 可正可负 | 留空 | 选填 | 年报利润表原文 |
| 20 | `profit` | 净利润 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `NETPROFIT` | 合并口径，不与归母净利润混用 | 留空 | 核心必齐 | 年报利润表原文 |
| 21 | `parent_profit` | 归母净利润 | 利润表 | 合并报表 | 年度期间值 | 元 | `stock_profit_sheet_by_yearly_em` · `PARENT_NETPROFIT` | 归母口径，用于 ROE 与杜邦 | 留空 | 核心必齐 | 年报利润表原文 |
| 22 | `operating_cash_flow` | 经营活动现金流净额 | 现金流量表 | 合并报表 | 年度期间值 | 元 | `stock_cash_flow_sheet_by_yearly_em` · `NETCASH_OPERATE` | 净流入为正，净流出为负 | 留空 | 核心必齐 | 年报现金流量表原文 |
| 23 | `cash_for_long_term_assets` | 购建长期资产支付的现金 | 现金流量表 | 合并报表 | 年度期间值 | 元 | `stock_cash_flow_sheet_by_yearly_em` · `CONSTRUCT_LONG_ASSET` | 正数计流出 | 留空 | 核心必齐 | 年报现金流量表原文 |

*(注：全表共登记 23 个字段，其中 `核心必齐` 共 **15** 项、`选填` 共 **8** 项；每个企业-年度至少需 20 个可用字段。)*

---

## 五、B1 指标计算引擎冻结契约（26 项精确 `Fraction` 口径）

所有指标由唯一纯 Python `Fraction` 求值引擎计算，输出保留原始 `Fraction`（排序/比较/杜邦恒等式检查）及按展示小数位/百分比转换的精确值。

### A. 盈利能力（7 项）
1. `gross_margin_pct`（毛利率，%）：`100 * (revenue - cost_of_revenue) / revenue`；条件：`revenue > 0`、`cost_of_revenue` 非空。
2. `operating_margin_pct`（营业利润率，%）：`100 * operating_profit / revenue`；条件：`revenue > 0`、`operating_profit` 非空。
3. `net_margin`（销售净利率，%，沿用既有编号）：`100 * profit / revenue`（合并净利润口径）；条件：`revenue > 0`、`profit` 非空。
4. `period_expense_ratio_pct`（期间费用率，%）：`100 * (sales_expense + admin_expense + rd_expense + finance_expense) / revenue`；条件：`revenue > 0`，四项费用全非空（若某公司 `rd_expense` 确系年报未单列，由 D2 核实后确定或单独标注缺研发费用）。
5. `rd_expense_ratio_pct`（研发费用率，%）：`100 * rd_expense / revenue`；条件：`revenue > 0`、`rd_expense` 非空。
6. `roa`（总资产收益率，%，沿用既有编号与 v0.1 口径）：`100 * profit / ((assets_{t-1} + assets_t) / 2)`；条件：`assets_{t-1} > 0` 且 `assets_t > 0`、`profit` 非空。
7. `roe`（归母净资产收益率，%）：`100 * parent_profit / ((parent_equity_{t-1} + parent_equity_t) / 2)`；条件：`parent_equity_{t-1} > 0` 且 `parent_equity_t > 0`、`parent_profit` 非空。

### B. 成长能力（7 项）
8. `revenue_growth_pct`（营收增速，%，沿用既有编号）：`100 * (revenue_t - revenue_{t-1}) / revenue_{t-1}`；条件：`revenue_{t-1} > 0`。
9. `profit_growth_pct`（净利润增速，%）：`100 * (profit_t - profit_{t-1}) / profit_{t-1}`；**异常规则**：基期 `profit_{t-1} <= 0`（亏损或为零，含扭亏为盈）时**不计算同比百分比**，隔离并注明「基期净利润非正，不计算同比增速」（单公司查询展示两年原值与盈亏切换方向）。
10. `parent_profit_growth_pct`（归母净利润增速，%）：`100 * (parent_profit_t - parent_profit_{t-1}) / parent_profit_{t-1}`；同上，`parent_profit_{t-1} <= 0` 时不计算百分比。
11. `assets_growth_pct`（总资产增速，%）：`100 * (assets_t - assets_{t-1}) / assets_{t-1}`；条件：`assets_{t-1} > 0`。
12. `ar_growth_pct`（应收账款增速，%，沿用既有编号）：`100 * (ar_t - ar_{t-1}) / ar_{t-1}`；条件：`ar_{t-1} > 0` 且 `ar_t` 非空。
13. `ar_minus_revenue_growth_pp`（应收增速减营收增速，百分点，沿用既有编号）：`ar_growth_pct - revenue_growth_pct`。
14. `revenue_3y_positive_growth`（营收连续三年正增长，布尔/状态）：`revenue_{t-2} > revenue_{t-3} > 0` 且 `revenue_{t-1} > revenue_{t-2}` 且 `revenue_t > revenue_{t-1}`（沿用已有 4 年序列定义）。

### C. 偿债能力（4 项）
15. `debt_to_asset_pct`（资产负债率，%）：`100 * total_liabilities / assets`；条件：`assets > 0`。
16. `current_ratio`（流动比率，倍）：`current_assets / current_liabilities`；条件：`current_liabilities > 0`。
17. `quick_ratio`（速动比率，倍）：`(current_assets - inventory) / current_liabilities`；条件：`current_liabilities > 0` 且 `inventory` 非空（不静默把空存货当 0，不强求 23 字段之外的预付款）。
18. `cash_ratio`（现金比率，倍）：`cash / current_liabilities`；条件：`current_liabilities > 0` 且 `cash` 非空。

### D. 营运能力（4 项）
19. `ar_turnover_days`（应收账款周转天数，天）：`365 * ((ar_{t-1} + ar_t) / 2) / revenue`；固定采用 **365 天**、分母采用营业收入 `revenue > 0`、且相邻两年 `ar >= 0` 非空。
20. `inventory_turnover_days`（存货周转天数，天）：`365 * ((inventory_{t-1} + inventory_t) / 2) / cost_of_revenue`；条件：`cost_of_revenue > 0` 且相邻两年 `inventory >= 0` 非空。
21. `asset_turnover`（总资产周转率，次）：`revenue / ((assets_{t-1} + assets_t) / 2)`；条件：`assets_{t-1} > 0`、`assets_t > 0`、`revenue` 非空。
22. `ar_and_notes`（应收票据及应收账款合计，元，沿用并启用既有编号）：`ar + notes_receivable`；严格遵循三态规则——仅当 `ar` 与 `notes_receivable` 均非空（包含原文核实明确为零的 `confirmed_zero`）时计算合计，任一项处于 `not_separately_reported` 或 `api_missing`（`None`）时**不静默填零**，隔离并注明「缺应收账款或应收票据（未确认零余额，不静默填零）」。

### E. 现金流质量（3 项）
23. `ocf_to_profit`（净现比，倍）：`operating_cash_flow / profit`；**异常规则**：`profit <= 0` 时**不计算比值**，隔离并注明「合并净利润非正，净现比不具比值含义」（单公司查询展示原值）。
24. `free_cash_flow`（自由现金流，元）：`operating_cash_flow - cash_for_long_term_assets`；两项均须非空（`cash_for_long_term_assets` 以正数流出计，代表资本性支出）。
25. `ocf_to_revenue_pct`（经营现金流营收比 / 现金收入比，%）：`100 * operating_cash_flow / revenue`；条件：`revenue > 0`。

### F. 杜邦分解（1 项恒等任务）
26. `dupont_roe`（杜邦分解三因子，精确恒等验证）：
    - 因子 1（**归母**销售净利率）：`f1 = parent_profit / revenue`（因与归母 ROE 对齐，口径说明明确写明采用归母净利润而非合并净利润）
    - 因子 2（总资产周转率）：`f2 = revenue / avg_assets`，其中 `avg_assets = (assets_{t-1} + assets_t) / 2`
    - 因子 3（平均权益乘数）：`f3 = avg_assets / avg_parent_equity`，其中 `avg_parent_equity = (parent_equity_{t-1} + parent_equity_t) / 2`
    - **恒等校验**：在 `Fraction` 运算下，`f1 * f2 * f3 == parent_profit / avg_parent_equity == roe / 100` **严格恒等（零误差）**。前提条件：`revenue > 0`、`assets_{t-1} > 0`、`assets_t > 0`、`parent_equity_{t-1} > 0`、`parent_equity_t > 0`、`parent_profit` 非空。

---

## 六、7 个重点指标的正常与异常手算样例（供 B1 单测直接复用）

| 指标 | 正常样例（输入 → 精确 Fraction / 展示值） | 异常样例（输入 → 预期隔离行为） |
|---|---|---|
| `roe` | `parent_profit=600, pe_prev=1900, pe_curr=2100` → `avg=2000`, `Fraction(600, 2000)*100 = 30.0%` | `pe_prev=-100, pe_curr=500` → 排除并提示归母权益非正 |
| `ar_turnover_days` | `ar_prev=80, ar_curr=120, revenue=1000` → `365*100/1000 = Fraction(73, 2) = 36.5天` | `revenue=0` 或 `ar_prev=None`（如茅台 2021）→ 排除并说明缺相邻期或营业收入非正 |
| `quick_ratio` | `ca=500, inv=200, cl=150` → `(500-200)/150 = Fraction(2, 1) = 2.0` | `cl=0` → 流动负债非正排除；`inv=None` → 缺存货字段不静默当 0 |
| `free_cash_flow` | `ocf=1200, capex=450` → `Fraction(750, 1) = 750.00元`（可负：`ocf=300, capex=450 -> -150`） | `capex=None` → 缺资本开支字段排除 |
| `ocf_to_profit` | `ocf=900, profit=600` → `Fraction(3, 2) = 1.5` | `profit=-50`（或 `0`）→ 排除并注明「合并净利润非正，净现比不具比值含义」 |
| `profit_growth_pct` | `profit_prev=400, profit_curr=500` → `Fraction(100, 400)*100 = 25.0%` | `profit_prev=-100, profit_curr=50`（扭亏为盈）→ 排除并注明「基期净利润非正，不计算同比增速」 |
| `dupont_roe` | `parent_profit=600, rev=2000, avg_a=4000, avg_pe=2000` → `f1=3/10, f2=1/2, f3=2/1`, `f1*f2*f3=3/10 == 600/2000` | 任一分母 `<=0`（如 `rev=0`、`avg_pe<=0`）→ 拒绝分解并给出缺口原因 |
