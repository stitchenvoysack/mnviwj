# free signals: https://194-242-56-10.sslip.io/m/gh
"""Structured C2 research methodology skills archived alongside each study."""
from __future__ import annotations

SKILLS_VERSION = '0.2.1'

RESEARCH_SKILLS: dict[str, dict] = {
    'financial_semantics': {
        'skill_id': 'financial_semantics',
        'version': SKILLS_VERSION,
        'title': '财务语义 Financial Semantics',
        'stage': 'intake',
        'trigger': '用户提出自然语言财报问题或请求切换/解释财务指标口径时触发。',
        'inputs': ['用户问题与追问', '授权快照字段覆盖摘要', '指标字典 indicator_dictionary'],
        'methods': [
            '将“盈利能力”“赚到的钱”映射到已登记指标（默认 ROA，可选净利率），并说明分子分母公式与适用行业。',
            '严格区分应收账款与应收票据及应收账款合计、营业收入与营业总收入、合并净利润与归母净利润。',
            '遇到模糊阈值（如百分比 vs 百分点）或跨字段替代时先澄清或请求用户确认。',
        ],
        'counterexamples': [
            '禁止将“净利润”静默映射为归母净利润 PARENT_NETPROFIT。',
            '禁止对“10%”与“10个百分点”作静默换算。',
        ],
        'outputs': ['规范化指标参数', '口径默认值说明', '缺失字段与替代指标建议'],
        'exit_conditions': ['全部指标通过字典依赖、年份窗口及行业覆盖检查，或明确返回 missing_data / clarify。'],
        'harness_enforces': '强制校验指标白名单、单位、适用行业、缺失字段与依赖年份窗口，禁止跳过澄清。',
        'test_cases': [
            {
                'name': 'roa_default_with_net_margin_alternative',
                'input': '制造业里，应收账款比营收涨得快的公司，盈利能力更容易下降吗？',
                'expected': 'outcome.metric == roa，说明默认按平均总资产计算并允许切换 net_margin',
            },
            {
                'name': 'missing_cashflow_rejected_cleanly',
                'input': '比较经营现金流与净利润之比更高的公司表现',
                'expected': '触发 missing_data，指出缺少 operating_cash_flow 并给出 roa/net_margin 替代建议',
            },
        ],
    },
    'research_design': {
        'skill_id': 'research_design',
        'version': SKILLS_VERSION,
        'title': '研究设计 Research Design',
        'stage': 'primary',
        'trigger': '主方案已由用户确认，准备固定研究主假设、对照逻辑与父子追踪关系时触发。',
        'inputs': ['用户已确认主方案 primary_plan', '基准年与滞后期设置', '母样本摘要'],
        'methods': [
            '固定经用户确认的主方案（is_primary=True），预先明确什么观察现象会支持、削弱或推翻主假设，锁定母样本范围、基期与结果期的时间顺序。',
            '追问及补充稳健性检查均记录真实 parent_plan_id 并标记 exploratory=True，不篡改主结论基准。',
            '显式列出排除企业及排除原因（基期非正、缺年、空值）与母样本摘要。',
        ],
        'counterexamples': [
            '分组条件引用 t+1 期未来财务数据（前视泄漏 lookahead_leakage）。',
            '只保留支持假设的样本，忽略排除公司或跨基准年混用样本。',
        ],
        'outputs': ['已固定主方案与主结果编号', '父子方案血缘链', '母样本与排除列表'],
        'exit_conditions': ['主方案通过确认并完成 E1 持久化登记。'],
        'harness_enforces': '强制检查 confirmed=True、禁止分组前视泄漏、跨研究/跨会话父方案隔离。',
        'test_cases': [
            {
                'name': 'primary_requires_user_confirmation',
                'input': 'confirmed=False 调用研究流程',
                'expected': '立即抛出 ValueError 并保持零数据库写入',
            },
            {
                'name': 'group_var_future_offset_blocked',
                'input': 'construct_variable(role=group, lag=-1)',
                'expected': '返回 error_code=lookahead_leakage',
            },
        ],
    },
    'eda': {
        'skill_id': 'eda',
        'version': SKILLS_VERSION,
        'title': '数据探索 EDA',
        'stage': 'explore',
        'trigger': '主分析前了解字段覆盖、样本规模、极值分布，或绘制图表绑定底表时触发。',
        'inputs': ['授权快照编号 snapshot_id', '基准年与行业', '已持久化结果编号 result_id'],
        'methods': [
            '先调用 inspect_dataset 排查有效年份、公司数、各字段缺失率与期间一致性。',
            '检查筛选遗漏、主键或公司年份重复连接、以及只保留现存企业可能导致的幸存者偏差与排除原因。',
            '调用 describe 观察分组指标的中位数、均值、极值公司与边界样本，绘图必须绑定持久化结果编号与独立底表。',
        ],
        'counterexamples': [
            '仅靠目测图形代替量化重算，或复用覆盖同一路径的图表文件名。',
            '直接拉取全表或超出预览上限（>50 行）的明细。',
        ],
        'outputs': ['数据覆盖与缺失率摘要', '描述统计与边界企业名单', '底表绑定的确定性图表'],
        'exit_conditions': ['样本有效数、有效基准年数及边界企业情况均已明确。'],
        'harness_enforces': '限制单次明细预览 <=50 条、强制图表底表绑定持久化结果并检查会话权限。',
        'test_cases': [
            {
                'name': 'annual_small_sample_identified',
                'input': 'inspect_dataset on annual sample',
                'expected': '识别仅 2 家公司、仅 1 个有效基准年 2023',
            },
            {
                'name': 'plot_binds_independent_table',
                'input': '同一基准分别对比 10pp 与 5pp 后调用 plot',
                'expected': '生成两份独立 .svg 与 .table.json，内容与返回值完全一致',
            },
        ],
    },
    'statistical_analysis': {
        'skill_id': 'statistical_analysis',
        'version': SKILLS_VERSION,
        'title': '统计分析 Statistical Analysis',
        'stage': 'primary',
        'trigger': '执行分组比较、空组保护或切换事件/均值统计口径时触发。',
        'inputs': ['校验通过的比较参数', '精确分数面板数据'],
        'methods': [
            '严格使用 Fraction 精确分数判定 > / >= / < / <= 边界，保持比较方向与分布尾端语义一致，显示时统一保留小数精度。',
            '当任一组样本量为 0 时报告“无样本”并归入无结论状态（inconclusive），禁止计入支持或反对证据，提示可调条件与实际人数。',
            '有效样本 <= 2 时停止群体比例推断，改为逐家公司对比陈述。',
        ],
        'counterexamples': [
            '将空组的比例记为 0% 并参与组间百分点差计算。',
            '只有 2 家企业仍继续做高门槛/删一敏感性比例追问。',
        ],
        'outputs': ['精确分子分母与组间差', '空组/小样本保护状态', '逐家公司对比明细'],
        'exit_conditions': ['完成精确计算，或在触发空组/小样本保护时安全终止比例推断。'],
        'harness_enforces': '程序执行 Fraction 精确计算、强制空组 rate=None、核验 compare_results 同口径前提。',
        'test_cases': [
            {
                'name': 'empty_group_stops_diff',
                'input': 'annual 样本设置 threshold_pp=170',
                'expected': 'observed group n=0, rate=None, group_diff_pp=None, empty_group=True',
            },
            {
                'name': 'two_company_sample_stops_proportion_inference',
                'input': 'annual 样本 2 家公司运行研究闭环',
                'expected': '主分析后触发 small_sample_stop 并输出逐家公司差异',
            },
        ],
    },
    'robustness_critique': {
        'skill_id': 'robustness_critique',
        'version': SKILLS_VERSION,
        'title': '反例审查 Robustness & Critique',
        'stage': 'supplemental',
        'trigger': '主分析完成后评估结论是否对门槛、单家敏感样本、基准年或替代盈利指标高度敏感时触发。',
        'inputs': ['主结果与成员列表', '已执行历史与剩余轮次/工具预算', '同口径可比性判定'],
        'methods': [
            '阈值敏感性：收紧门槛时须沿原比较方向调整（大于类提高下限，小于类降低上限），观察换组企业与差值变化。',
            '逐一移除检查（Leave-one-out）：按与主方案阈值的绝对距离挑选最近的观察组边界企业移除后重算，区分“单家样本影响”与“阈值换组”。',
            '证据区分与替代口径：将结果严格区分为支持、削弱/敏感标记、反证（差值消失或同口径反转）、无结论（空组）与跨口径补充视角（comparable=False）。',
        ],
        'counterexamples': [
            '仅展示支持原猜想的结果，删去方向逆转、差异消失或工具失败记录。',
            '把跨指标/跨统计量结果（comparable=False）或空组无结果误判为方向反转或反证。',
            '把小于类阈值错误调整为大于另一端阈值，或无限重复同一等价请求。',
        ],
        'outputs': ['支持性证据', '相反/削弱证据', '替代口径补充视角', '失败与跳过记录', '停止原因'],
        'exit_conditions': ['达到最多 3 轮补充分析、预算耗尽、模型建议停止、触发小样本停止或用户中止。'],
        'harness_enforces': '限制最多 3 轮追加、强制研究级持久化预算<=12、去重缓存、compare_results 同口径拦截。',
        'test_cases': [
            {
                'name': 'demo_threshold_and_leave_one_out_critique',
                'input': 'demo 样本运行至多 3 轮反例检查',
                'expected': '记录 ge 10pp 差异消失（丙换组）与移除 003 后差值减半至 ~16.67pp',
            },
            {
                'name': 'cross_estimand_not_misclassified_as_reversal',
                'input': '主结果 ROA 下降比例 vs 补充 net_margin 或 mean_diff',
                'expected': 'comparable=False，归入 alternative_perspective_evidence，不标为方向反转',
            },
        ],
    },
    'research_writing': {
        'skill_id': 'research_writing',
        'version': SKILLS_VERSION,
        'title': '研究写作 Research Writing',
        'stage': 'synthesis',
        'trigger': '汇总各轮支持证据、反例、缺失限制与剩余问题形成结构化研究结论时触发。',
        'inputs': ['全部已核验结果与 compare_results 判定', '失败/跳过日志', '停机原因与局限'],
        'methods': [
            '全部数值、分子分母、企业名单与变化方向严格由程序结果填充，保持描述性对比措辞。',
            '每次总结至少列出一种竞争性非因果解释、外推范围限制、或空组/小样本局限，不把敏感性结果自动上升为显著性或因果结论。',
            '模型不可用降级时明确标注运行方式（如 degraded_fallback）与已完成部分，便于离线复算。',
        ],
        'counterexamples': [
            '使用“统计显著”“p<0.05”“导致”“引起”“证明因果”等越界措辞。',
            '隐瞒未执行项（如因单一基准年跳过的跨年检查）或模型服务异常降级状态。',
        ],
        'outputs': ['结构化研究总结', '反例与局限清单', '待核实开放问题', '停止原因说明'],
        'exit_conditions': ['生成完整会话结论包并关联全部 E1 结果与声明引用。'],
        'harness_enforces': 'E1 措辞拦截显著性/因果词、逐条核验引用结果归属与重算一致性。',
        'test_cases': [
            {
                'name': 'causal_wording_blocked_by_e1',
                'input': '声明文本包含“应收增长导致ROA下降”',
                'expected': 'E1 返回 error_code=disallowed_wording',
            },
            {
                'name': 'service_outage_retains_verified_primary_and_marks_degraded',
                'input': '补充阶段模型返回 LLMServiceError',
                'expected': '保留主分析结果，标记 degraded_mode=True 与 model_unavailable_fallback',
            },
        ],
    },
}
