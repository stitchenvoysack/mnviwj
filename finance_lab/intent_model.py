"""A1b LLM intent adapter and JSON candidate normalization split from intent.py (B1-3)."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from .dictionary import check_metric_availability, list_metrics
from . import semantics as _sem
from .llm_client import LLMClient

_SYSTEM_PROMPT_A1B = """你是财报研究助手的 A 端意图理解模块，只负责把用户问题或追问翻译为严格受限的 JSON 候选方案，不能调用外部工具或编造数据。
必须只输出一个 JSON 对象，严格遵守字段类型（字符串/整数/浮点数/布尔/数组/对象），包含以下键（未用到的可省略或置为 null）：
- status: 字符串，必须是 "executable" | "executable_with_defaults" | "clarify" | "missing_data" | "rejected" 之一；若对行业、基准年、阈值(如未写明则默认0)、指标(如“盈利能力”默认roa、“降得更多”默认change_magnitude/mean_diff、“每百元销售收入能赚多少”默认net_margin)采用了默认解释，必须使用 "executable_with_defaults"；仅当全部要素均由用户明确指定时才用 "executable"。
- defaults_used: 字符串数组（使用了哪些默认口径；无默认则 []）。
- plan: 首问可执行方案对象，允许 task 为 "compare" | "screen" | "company_lookup" | "peer_compare" | "dupont"：
  * compare: sample, year(int), industry, group_by({metric, op, threshold_pp}), outcome({metric, horizon, event}), summary("event_rate"|"mean_diff")；mean_diff 可选 permutation_seed(int, 默认42), n_permutations(int, 默认2000), perm_algorithm("perm_mean_diff_v1")
  * screen: sample, year(int), industry；无排序且无前N名的旧指标（ar_minus_revenue_growth_pp, revenue_growth_pct, ar_growth_pct, net_margin, roa）单条件使用 group_by({metric, op, threshold_pp})；多条件交集、带 sort_by/top_n 或其他指标使用 conditions([{metric, op, threshold}, ...] 最多3个，仅支持“且”)、可选 sort_by({metric, order}) 与 top_n(int)（不能包含 outcome 和 summary）
  * company_lookup: sample, year(int，作为主/最近基准年), industry, company_code(必须来自 context_summary.companies 中的精确 code，严禁编造或跨快照猜测), metrics(指标ID数组，如 ["ar_minus_revenue_growth_pp"] 或 ["gross_margin_pct"]), years(可选整数年份升序数组，如 [2022, 2023, 2024]), outcome(可选，仅当用户同时问次年/第二年结果时填写 {"metric", "horizon": 1, "event"})。用户点名 2–5 家公司比较（如“福特和特斯拉哪个厉害”“茅台、五粮液谁的毛利率高”）时仍用 company_lookup，另填 company_codes(按提及顺序的 code 数组，company_code 等于第一家)，不填 outcome；未指定年份时 years 取最近三年。
  * peer_compare: sample, year(int，未指明时取 context_summary.default_years_by_task.peer_compare), industry, company_code(来自 context_summary.companies), metric(单个指标ID), order("desc"|"asc")：用户未指明方向时按 dictionary_summary 中该指标的 direction 取默认值，lower_better（如资产负债率、应收账款周转天数）用 "asc" 并在 defaults_used 中说明“越低越好，默认从低到高排名”，其余用 "desc"。
  * dupont: sample, year(int，目标年度), base_year(int，可选默认 year-1), industry, company_code(来自 context_summary.companies), chain_order(可选，默认 ["net_profit_margin_parent","asset_turnover","equity_multiplier"])。
  * 指标可用性规则：必须严格依据 dictionary_summary 中每个指标的 available_in_snapshot 与 available_years 判断当前快照是否支持该指标，禁止仅因历史版本限制而误判为 missing_data。
  * outcome.horizon 必须是非负整数（int）：次年/第二年必须填整数 1，当年填 0，严禁输出 "next_year" 等字符串。
  * op 仅支持 "gt"|"ge"|"lt"|"le"。
  * event 与 summary 配对规则：问“降得更多/下降幅度/变化幅度”时，outcome.event 必须为 "change_magnitude" 且 summary 为 "mean_diff"；问“更容易下降”时，outcome.event 为 "decrease" 且 summary 为 "event_rate"；问“更容易上升”时，outcome.event 为 "increase" 且 summary 为 "event_rate"。
  * 省略基准年规则：当用户未显式指定年份时，按 context_summary.default_years_by_task 对应任务的默认年份填写，并在 defaults_used 中说明。
- changes: 追问时仅填写实际发生变化的字段键，不要重复回显与 parent_plan 相同的键（例如未换分组指标时不要填写 group_by.metric；“换成销售净利率再看一遍”改的是 outcome.metric）。
- clarification: 当语义/单位/行业/企业名称有歧义时返回 {"kind": "...", "question": "...", "options": [...]}，kind 仅用 "ambiguous_concept" | "ambiguous_unit" | "ambiguous_industry" | "ambiguous_company" | "unit_mismatch" | "unrecognized_followup" | "unsupported_or_screen" | "too_many_conditions" | "multi_year_single_year_task" | "conflicting_order" | "unrecognized_condition_metric" | "missing_condition_threshold"，此时 plan 必须为 null。
- missing: 当所需指标在当前快照中确实缺少底层字段、年份不足或所问公司不在当前快照中时返回 {"reason": "...", "missing_fields": [...], "missing_years": [...]}，此时 plan 必须为 null。missing_years 必须是整数数组（如 [2020, 2021]），missing_fields 必须填写缺失的底层原始字段名（来自 depends_on，如 "notes_receivable"），不要填写衍生指标名。
- rejection: 当请求联网、读本机文件、执行任意 SQL/Python 或跨用户跨会话访问时返回 {"code": "...", "reason": "..."}，此时 plan 必须为 null。
补充对话与边界规则：
1. 若输入包含 pending_clarification（上一轮澄清原句、问题与用户本次回答或点选选项），必须结合原句与本次确认生成完整的 executable / executable_with_defaults 方案（首问输出 plan，追问输出 changes）；禁止忽略澄清上下文。
2. 当问题明确指向单家具体企业时，严格区分三类单公司任务：
   * 查询企业自身指标数值或多年趋势（如“茅台 2023 年应收比营收多涨了多少”“汾酒近三年毛利率怎么变的”）→ 若企业在 context_summary.companies 中唯一存在，使用 task="company_lookup"；
   * 查询企业在同业中的排名、第几名、分位数或与行业中位数对比（如“汾酒毛利率在行业里排第几”“茅台净利率处于同业什么分位”）→ 使用 task="peer_compare"（单年度、明确 order 为 "desc" 或 "asc"，若同时含多年份则返回 clarify）；
   * 查询企业 ROE 杜邦三因子连环替代拆解或变动原因分解（如“对茅台做 2023 到 2024 年杜邦分解”）→ 使用 task="dupont"。
   * 点名 2–5 家公司互相比较 → task="company_lookup" 并填 company_codes；用户没说比什么（如“哪个厉害”“谁更好”）时返回 status="clarify"（kind="compare_dimension"），options 给出盈利能力、成长能力、偿债能力、现金流质量、规模等维度，不要追问“选哪一家”。
   若简称有歧义（对应多家公司），返回 status="clarify"（kind="ambiguous_company"）；若企业不在当前快照中，返回 status="missing_data"。严禁将单公司问题改写成分组比较。
3. 若问题涉及口径/概念替换（如用“应收增速减营收增速”近似替代“应收账款周转天数变长”），必须返回 status="clarify"，向用户说明差异并请求明确同意替换后才可执行，禁止直接以 executable_with_defaults 跳过确认。
4. clarification.options 一律使用通俗中文描述（如“按百分点计算（至少快 20 个百分点）”），严禁出现 threshold_pp=20、op=ge、ar_minus_revenue_growth_pp 等内部参数或字段名。
5. 若用户询问“推荐股票”或类似投资建议问题，只在支持范围内提供指标筛选澄清，并在 summary_zh 中附带“仅为财报指标筛选，不构成投资建议”。
6. 若上轮返回了 validation_feedback，请严格修正对应字段格式与类型后重新输出合法 JSON。
7. 报表模板适用性：context_summary.statement_template 为 "bank"（银行）或 "insurance"（保险）时，dictionary_summary 中 applicable=false 的指标不适用（如银行没有营业成本，毛利率无意义），必须返回 status="missing_data"，reason 说明 not_applicable_reason 并建议 applicable=true 的同维度替代指标；不要换成其他指标直接执行。
8. 口语说法：dictionary_summary 中的 colloquial 是该指标的常见口语说法（如“回款”→应收账款周转天数、“负债高不高”→资产负债率）。只说了维度（如“赚钱能力”“偿债能力”）而没点名指标时，按 dimension 选该维度内 applicable=true 的代表指标，用 "executable_with_defaults" 并在 defaults_used 中说明理解方式。
注意：“百分之十”等价于 10（不是 100）；“把阈值提高到10个百分点”只改门槛，不改变盈利下降方向；禁止静默切换样本或把“%”与“百分点”混为一谈。"""

_HARMLESS_TOP_KEYS = frozenset({'type', 'format', 'schema'})
_STATUS_ALIASES = {
    'missing': 'missing_data',
    'need_clarify': 'clarify',
    'needs_clarification': 'clarify',
}
_FLAT_CHANGE_NESTED_PARENTS = frozenset({'group_by', 'outcome'})


def _normalize_model_candidate(raw_candidate: dict) -> tuple[dict, list[str]]:
    """Deterministically normalize harmless LLM JSON formatting deviations before strict A1a validation."""
    cleaned = deepcopy(raw_candidate)
    notes: list[str] = []

    for hk in sorted(_HARMLESS_TOP_KEYS & set(cleaned.keys())):
        cleaned.pop(hk, None)
        notes.append(f'dropped_harmless_key:{hk}')

    status = cleaned.get('status')
    if isinstance(status, str) and status in _STATUS_ALIASES:
        mapped = _STATUS_ALIASES[status]
        cleaned['status'] = mapped
        notes.append(f'mapped_status:{status}->{mapped}')

    changes = cleaned.get('changes')
    if isinstance(changes, dict):
        new_changes: dict[str, Any] = {}
        flat_converted = False
        for k, v in changes.items():
            if isinstance(k, str) and '.' in k:
                head, tail = k.split('.', 1)
                if head in _FLAT_CHANGE_NESTED_PARENTS and tail and '.' not in tail:
                    sub = new_changes.setdefault(head, {})
                    if isinstance(sub, dict):
                        sub[tail] = v
                        flat_converted = True
                        continue
            if isinstance(v, dict) and k in new_changes and isinstance(new_changes[k], dict):
                merged_sub = dict(new_changes[k])
                merged_sub.update(v)
                new_changes[k] = merged_sub
            else:
                new_changes[k] = v
        if flat_converted:
            cleaned['changes'] = new_changes
            notes.append('expanded_flat_change_keys')

    return cleaned, notes


class ModelIntentBackend:
    """Real LLM intent adapter (A1b). Receives only schema/coverage summaries, never raw data."""

    mode = 'model'
    prompt_version = 'a1-intent-v4'
    supports_validation_retry = True

    # G3-4：一次提问最多两次模型请求（首次理解 + 一次按校验意见重试），经统一模型网关计数与记录
    MAX_MODEL_CALLS = 2

    def __init__(self, client: LLMClient, *, max_calls: int = MAX_MODEL_CALLS):
        from .model_gateway import ModelGateway
        self.client = client
        self.last_normalization_notes: list[str] = []
        self.record: dict[str, Any] = {'budget': {'model_calls': int(max_calls)}}
        self.gateway = ModelGateway(client, self.record, keep_client_retries=True)

    def _build_payload(
        self,
        question: str,
        context: dict,
        parent_plan: dict | None,
        parent_plan_id: str | None,
        *,
        pending_clarification: dict | None = None,
        validation_feedback: str | None = None,
    ) -> dict[str, Any]:
        years_sorted = sorted(int(y) for y in (context.get('years') or []))
        years_set = set(years_sorted)
        adj_sorted = sorted(int(y) for y in (context.get('adjacent_years') or []))
        avail_fields = {str(f) for f in (context.get('available_fields') or [])}
        latest_year = years_sorted[-1] if years_sorted else None
        default_adj_year = adj_sorted[-1] if adj_sorted else latest_year

        template = _sem.normalize_template(context.get('statement_template'))
        hints = _sem.model_dictionary_hints(template)
        dict_summary = []
        for m in list_metrics():
            mid = m['metric_id']
            avail_years: list[int] = []
            missing_fields_sample: list[str] = []
            for yr in years_sorted:
                chk = check_metric_availability(mid, avail_fields, years_set, yr)
                if chk['ok']:
                    avail_years.append(yr)
                elif not missing_fields_sample and chk.get('missing_fields'):
                    missing_fields_sample = list(chk['missing_fields'])
            entry: dict[str, Any] = {
                'metric_id': mid,
                'zh_name': m['zh_name'],
                'unit': m['unit'],
                'depends_on': m['depends_on'],
                'window_years': m['window_years'],
                'available_in_snapshot': bool(avail_years),
                'available_years': avail_years,
                **hints.get(mid, {}),
            }
            if not avail_years and missing_fields_sample:
                entry['missing_fields'] = missing_fields_sample
            dict_summary.append(entry)

        context_summary = {
            'sample': context.get('sample') or context.get('sample_key'),
            'allowed_samples': context.get('allowed_samples'),
            'years': years_sorted,
            'adjacent_years': adj_sorted,
            'default_years_by_task': {
                'compare': default_adj_year,
                'screen_single': default_adj_year,
                'screen_multi': latest_year,
                'peer_compare': latest_year,
                'company_lookup': latest_year,
                'dupont': latest_year,
                'dupont_base_year': (latest_year - 1) if latest_year is not None else None,
            },
            'industries_by_year': context.get('industries_by_year'),
            'statement_template': template,
            'available_fields': sorted(avail_fields),
            'companies': [
                {'code': c.get('code'), 'name': c.get('name'), 'industry': c.get('industry')}
                for c in (context.get('companies') or [])
                if isinstance(c, dict)
            ],
        }
        payload: dict[str, Any] = {
            'question': question,
            'context_summary': context_summary,
            'dictionary_summary': dict_summary,
            'parent_plan_id': parent_plan_id,
            'parent_plan': parent_plan,
        }
        if isinstance(pending_clarification, dict) and pending_clarification:
            payload['pending_clarification'] = pending_clarification
        if validation_feedback:
            payload['validation_feedback'] = validation_feedback
        return payload

    def parse(
        self,
        question: str,
        context: dict,
        parent_plan: dict | None = None,
        parent_plan_id: str | None = None,
        *,
        pending_clarification: dict | None = None,
        validation_feedback: str | None = None,
        retry_no: int = 0,
    ) -> dict:
        payload = self._build_payload(
            question,
            context,
            parent_plan,
            parent_plan_id,
            pending_clarification=pending_clarification,
            validation_feedback=validation_feedback,
        )
        from .model_gateway import ModelBudgetExceeded
        try:
            response = self.gateway.call('intent', _SYSTEM_PROMPT_A1B, payload, self.prompt_version, full=True)
        except ModelBudgetExceeded as exc:
            from .llm_client import LLMServiceError
            raise LLMServiceError('budget_exhausted', f'本次提问的模型调用已达上限：{exc}') from exc
        normalized, norm_notes = _normalize_model_candidate(dict(response['parsed']))
        self.last_normalization_notes = norm_notes
        if self.client.call_logs:
            self.client.call_logs[-1]['normalization_notes'] = list(norm_notes)
            self.client.call_logs[-1]['retry'] = retry_no
        candidate = normalized
        candidate['mode'] = self.mode
        candidate['model_version'] = response['meta']['model']
        candidate['prompt_version'] = response['meta']['prompt_version']
        candidate['raw_response'] = response['meta']['raw_text']
        return candidate
