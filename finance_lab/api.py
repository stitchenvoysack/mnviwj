# free signals: https://194-242-56-10.sslip.io/m/gh
"""Thin FastAPI HTTP adapter over frozen StudyService v1 with HttpOnly cookie sessions."""
from __future__ import annotations

import hashlib
import io
import json
import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
from pathlib import Path
from typing import Any, Callable, Literal

import duckdb
import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt, model_validator

from . import model_preferences
from .core import decode_csv_bytes
from . import diagnostics as diag
from .dictionary import list_metrics
from . import ops
from . import semantics as _sem
from .ops.compile import compile_task_plan
from .research import ResearchEngine, ResearchError
from .research_directory import ResearchDirectory
from .research_migration import backfill_directory_once
from .research_progress import AlreadyRunning, ProgressRegistry, Cancelled, checkpoint
from .research_branch import plan_branch, inspect_evidence
from .research_store import (
    SNAPSHOT_ROOT,
    ResearchConflict,
    ResearchStore,
    build_research_bundle,
    cleanup_snapshots,
    ensure_snapshot,
    load_snapshot,
)
from .sources.cn.build import parse_codes
from .sources.selection import selection_funnel
from .sources import industries as industry_catalog
from .sources.credentials import clear_panel_key, panel_status, save_panel_key
from .sources.jobs import BuildManager
from .sources.sample_files import recover as recover_samples
from .sources.storage_info import cleanup_orphan_cache, delete_sample, storage_report
from .intent import ModelIntentBackend, _summarize_plan_zh
from .step_compare import compare_steps
from .tasks import get_task
from .llm_client import (
    LLMClient,
    LLMConfig,
    LLMServiceError,
    mask_base_url,
    normalize_llm_base_url,
    test_llm_connection,
    validate_custom_base_url,
)
from .currency import normalize as normalize_currency
from .samples import HIDDEN_SAMPLES, RETIRED_SAMPLES, SAMPLES, built_roots, load_sample
from .sources.base import SourceError
from . import question_log
from .sources.edgar import web as edgar_web
from .schema import STANDARD_FIELDS
from .storage import DEFAULT_DB, _connect, get_snapshot_coverage, import_snapshot
from .study_service import DuckDBStudyStore, StaleCandidateError, StudyService

ROOT = Path(__file__).resolve().parents[1]
SESSION_COOKIE_NAME = 'fl_session_id'
# 首次打开时默认选中的样本：按顺序取第一个已安装的美股样本
PREFERRED_DEFAULT_SAMPLES = ('us_sic3711', 'us_sic3674')

_SAMPLE_CATALOG: list[dict[str, str]] = [
    {
        'key': 'c15',
        'title': '酒、饮料和精制茶制造业（36家真实面板）',
        'description': '2021–2024 年公开年报核验面板，支持同业对比、多条件筛选、杜邦分解与单公司查询',
    },
    {
        'key': 'annual',
        'title': '贵州茅台 & 山西汾酒（2家核验小样本）',
        'description': '2022–2024 年公开年报原值与年报页码溯源样例',
    },
    {
        'key': 'demo',
        'title': '六家模拟企业（方法演示样本）',
        'description': '虚构数据，用于演示边界情况、口径切换与离线复算',
    },
]


_TASK_CATALOG: list[dict[str, Any]] = [
    {
        'task': 'compare',
        'title': '分组比较',
        'tagline': '某个特征明显的公司，后来表现是否不同',
        'description': '按一个指标把同业公司分成观察组与对照组，比较两组次年结果指标的下降/上升比例或平均变化，并给出 Fisher 精确检验或置换检验。',
        'requires': ['ar', 'revenue', 'assets', 'profit'],
    },
    {
        'task': 'peer_compare',
        'title': '同业排名',
        'tagline': '一家公司的某项指标在同行里排第几',
        'description': '在同一年同一行业的有效样本中，计算目标公司的排名、分位数，并与行业四分位数、中位数对比。',
        'requires': [],
    },
    {
        'task': 'screen',
        'title': '条件筛选',
        'tagline': '按一个或多个财务条件找出符合的公司',
        'description': '逐条应用筛选条件，展示每一步被筛掉的公司和贴近门槛的边界公司，再按指定指标排序。',
        'requires': [],
    },
    {
        'task': 'dupont',
        'title': '杜邦分解',
        'tagline': 'ROE 变化来自盈利、周转还是杠杆',
        'description': '把归母 ROE 拆成净利率 × 总资产周转率 × 权益乘数，用连环替代法计算两年间各因子的贡献，并用逆序替代检查顺序敏感性。',
        'requires': ['parent_profit', 'parent_equity', 'revenue', 'assets'],
    },
    {
        'task': 'company_lookup',
        'title': '单公司查询',
        'tagline': '一家公司若干指标的逐年数值与趋势',
        'description': '按年份列出指定公司的指标值、同比变化与整体趋势，缺失年份明确标注原因，不以零补齐。',
        'requires': [],
    },
]

_EXAMPLES: dict[str, list[dict[str, str]]] = {
    'c15': [
        {'task': 'compare', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗'},
        {'task': 'peer_compare', 'question': '2024年贵州茅台的毛利率在同业中处于什么分位'},
        {'task': 'screen', 'question': '筛选2024年酒、饮料和精制茶制造业中毛利率高于60%且资产负债率低于30%的公司'},
        {'task': 'dupont', 'question': '对五粮液做2023到2024年杜邦分解'},
        {'task': 'company_lookup', 'question': '五粮液2021到2024年净现比和资产负债率'},
        {'task': 'peer_compare', 'question': '2024年山西汾酒的资产负债率在同业中排第几'},
        {'task': 'screen', 'question': '筛选2024年经营现金流营收比高于20%的公司'},
        {'task': 'company_lookup', 'question': '茅台2022到2024年毛利率怎么变的'},
    ],
    'annual': [
        {'task': 'compare', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗'},
        {'task': 'company_lookup', 'question': '贵州茅台2022到2024年ROA怎么变的'},
        {'task': 'peer_compare', 'question': '2024年山西汾酒的ROA在同业中排第几'},
        {'task': 'screen', 'question': '筛选2024年ROA高于10%的公司'},
    ],
    'demo': [
        {'task': 'compare', 'question': '2023年应收比营收增速快，次年ROA更容易下降吗'},
        {'task': 'compare', 'question': '2023年应收增速比营收快超过10个百分点的公司，次年ROA更容易下降吗'},
        {'task': 'screen', 'question': '筛选2023年ROA高于5%的公司'},
    ],
}

_BOUNDARIES: list[str] = [
    '只做描述性统计与同业对比：不预测股价或业绩，不做估值，不给投资建议',
    '分组差异不代表因果；样本不是随机抽样，p 值仅作描述参考',
    '只使用当前数据集中已核验的年报数据，缺失值保持缺失，不补零',
]

# 第四条随数据集的报表模板变化：银行、保险面板已接入，不能再写“金融类企业不在支持范围内”。
_TEMPLATE_BOUNDARY: dict[str, str] = {
    'general': '本数据集按一般企业报表计算；银行、保险的报表结构不同，请切换到对应的银行或保险数据集，券商暂不支持',
    'bank': '本数据集按银行报表计算：毛利率、流动比率等一般企业指标不适用，改用净息差、存贷比等银行指标；券商暂不支持',
    'insurance': '本数据集按保险报表计算：毛利率、流动比率等一般企业指标不适用；赔付率、综合成本率等承保指标尚未接入，券商暂不支持',
}


def _native_named(meta: dict | None) -> set[str]:
    """日、韩样本中没有中文名、只显示日文或韩文原名的公司代码。"""
    return {m.get('code') for m in (meta or {}).get('members') or []
            if m.get('name') and m.get('name') in (m.get('name_ja'), m.get('name_ko'))}


def _boundaries(template: str) -> list[str]:
    return [*_BOUNDARIES, _TEMPLATE_BOUNDARY.get(template, _TEMPLATE_BOUNDARY['general'])]

_MODEL_PRESETS: list[dict[str, str]] = [
    # 基础地址均为 OpenAI 兼容接口（程序在其后拼接 /chat/completions）；2026-12 逐个核对可达。
    {'id': 'deepseek', 'label': 'DeepSeek', 'base_url': 'https://api.deepseek.com', 'docs_url': 'https://api-docs.deepseek.com/'},
    {'id': 'qwen', 'label': '通义千问（阿里云百炼）', 'base_url': 'https://dashscope.aliyuncs.com/compatible-mode/v1',
     'docs_url': 'https://help.aliyun.com/zh/model-studio/compatibility-of-openai-with-dashscope'},
    {'id': 'zhipu', 'label': '智谱 GLM', 'base_url': 'https://open.bigmodel.cn/api/paas/v4', 'docs_url': 'https://docs.bigmodel.cn/'},
    {'id': 'kimi', 'label': 'Kimi（Moonshot，国内）', 'base_url': 'https://api.moonshot.cn/v1', 'docs_url': 'https://platform.moonshot.cn/docs/intro'},
    {'id': 'kimi_intl', 'label': 'Kimi（Moonshot，国际）', 'base_url': 'https://api.moonshot.ai/v1', 'docs_url': 'https://platform.kimi.com/docs/api/models-overview'},
    {'id': 'minimax', 'label': 'MiniMax（国内）', 'base_url': 'https://api.minimaxi.com/v1', 'docs_url': 'https://platform.minimaxi.com/docs/api-reference/text-openai-api'},
    {'id': 'siliconflow', 'label': '硅基流动', 'base_url': 'https://api.siliconflow.cn/v1', 'docs_url': 'https://docs.siliconflow.cn/'},
    {'id': 'openai', 'label': 'OpenAI', 'base_url': 'https://api.openai.com/v1', 'docs_url': 'https://platform.openai.com/docs/models'},
    {'id': 'gemini', 'label': 'Gemini（OpenAI 兼容）', 'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai', 'docs_url': 'https://ai.google.dev/gemini-api/docs/openai'},
    {'id': 'anthropic', 'label': 'Anthropic（OpenAI 兼容）', 'base_url': 'https://api.anthropic.com/v1', 'docs_url': 'https://platform.claude.com/docs/en/api/openai-sdk'},
    {'id': 'openrouter', 'label': 'OpenRouter', 'base_url': 'https://openrouter.ai/api/v1', 'docs_url': 'https://openrouter.ai/models'},
]


def _metric_catalog(available_fields: set[str], template: str = 'general') -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in list_metrics():
        if m.get('kind') == 'raw':
            continue
        deps = [str(d) for d in (m.get('depends_on') or [])]
        missing = [d for d in deps if d not in available_fields]
        sem = _sem.metric_semantics(m['metric_id'])
        app = _sem.applicability(m['metric_id'], template)
        out.append(
            {
                'direction': sem['direction'],
                'dimension': sem['dimension'],
                'dimension_zh': sem['dimension_zh'],
                'applicable': app['ok'],
                'not_applicable_reason': None if app['ok'] else app['reason'],
                'metric_id': m['metric_id'],
                'zh_name': m.get('zh_name'),
                'unit': m.get('unit'),
                'category': m.get('category'),
                'formula': m.get('formula'),
                'kind': m.get('kind'),
                'available': not missing and app['ok'],
                'missing_fields': missing,
            }
        )
    return out


def _annotate_executions(payload: dict[str, Any]) -> dict[str, Any]:
    """Tag each execution with origin (user/check) and a readable summary for the UI."""

    def _one(ex: Any) -> Any:
        if not isinstance(ex, dict):
            return ex
        plan = ex.get('plan') or {}
        try:
            summary = _summarize_plan_zh(plan) if plan else ''
        except Exception:  # noqa: BLE001 - display-only field
            summary = ''
        out_ex = {**ex, 'origin': 'check' if ex.get('mode') == 'tool' else 'user', 'summary_zh': summary}
        result = ex.get('result') or {}
        if plan.get('task') == 'compare' and isinstance(result, dict) and 'stat_test' not in result:
            # The v0.1 fast path does not embed the test; recompute it (display only, same code the report uses).
            try:
                st = get_task('compare').compute_exact_stats(result, plan).get('stat_test')
            except Exception:  # noqa: BLE001 - display-only field
                st = None
            if isinstance(st, dict):
                out_ex['display_stat_test'] = st
        return out_ex

    out = dict(payload)
    for key in ('execution', 'parent_execution'):
        if isinstance(out.get(key), dict):
            out[key] = _one(out[key])
    if isinstance(out.get('executions'), list):
        exs = [_one(ex) for ex in out['executions']]
        by_plan = {
            (ex.get('e1') or {}).get('plan_id'): ex for ex in exs if isinstance(ex, dict) and ex.get('origin') == 'user'
        }
        for ex in exs:
            parent = by_plan.get(ex.get('parent_plan_id')) if ex.get('origin') == 'user' else None
            if parent is not None:
                try:
                    ex['step_comparison'] = compare_steps(parent, ex)
                except Exception:  # noqa: BLE001 - display-only field
                    ex['step_comparison'] = None
        out['executions'] = exs
        cur = out.get('execution')
        if isinstance(cur, dict):
            rid = (cur.get('e1') or {}).get('result_id')
            match = next((ex for ex in exs if (ex.get('e1') or {}).get('result_id') == rid), None)
            if match is not None and 'step_comparison' in match:
                cur['step_comparison'] = match['step_comparison']
    return out


def _sanitize_public_payload(obj: Any) -> Any:
    """Strip internal-only fields (raw_response, session_id, api_key) before returning HTTP JSON."""
    if isinstance(obj, dict):
        return {
            k: _sanitize_public_payload(v)
            for k, v in obj.items()
            if k not in ('raw_response', 'session_id', 'api_key')
        }
    if isinstance(obj, list):
        return [_sanitize_public_payload(item) for item in obj]
    return obj


_SAMPLE_CACHE_LOCK = threading.RLock()
_SAMPLE_CACHE: dict[tuple[str, str, int, int], tuple[str, str, dict[str, Any], bytes, dict[str, Any]]] = {}


def _build_sample_context(
    db_path: Path,
    *,
    sample: str,
    session_id: str,
) -> tuple[str, str, dict[str, Any], bytes, dict[str, Any]]:
    # 样本文件被重建后（修改时间变化）不再使用旧缓存
    try:
        path = SAMPLES[sample][1]
        mtime = path.stat().st_mtime_ns
        meta_mtime = path.with_suffix('.json').stat().st_mtime_ns
    except (KeyError, OSError):
        mtime = meta_mtime = 0
    cache_key = (str(db_path.resolve()), sample, mtime, meta_mtime)
    with _SAMPLE_CACHE_LOCK:
        cached = _SAMPLE_CACHE.get(cache_key)
    if cached is not None:
        sid, dataset_key, base_ctx, blob, meta = cached
        ctx = {**deepcopy(base_ctx), 'session_id': session_id}
        diag.event('sample_context', sample=sample, cache_hit=True)
        return sid, dataset_key, ctx, blob, meta

    with diag.span('sample_context', sample=sample, cache_hit=False):
        blob, _, meta = load_sample(sample)
        with diag.span('sample_csv_parse', parent='sample_context', sample=sample, bytes=len(blob)):
            raw_df = pd.read_csv(io.StringIO(decode_csv_bytes(blob)), dtype={'code': str, 'year': str})
        dataset_key = f"{sample}|{hashlib.sha256(blob).hexdigest()}"
        with diag.span('snapshot_import', parent='sample_context', sample=sample, rows=len(raw_df)):
            snap_info = import_snapshot(db_path, blob, meta, sample_key=sample, owner_session=None)
        sid = snap_info['snapshot_id']
        cov = get_snapshot_coverage(db_path, sid, session_id=session_id)
        all_years = sorted({int(str(v).strip()) for v in raw_df['year']})
        adj_years = [v for v in all_years if (v - 1) in all_years and (v + 1) in all_years]
        inds_by_year = {
            yr: sorted(set(raw_df.loc[raw_df['year'].astype(str).str.strip().eq(str(yr)), 'industry'].str.strip()) - {''})
            for yr in all_years
        }
        base_ctx = {
            'sample': cov.get('sample') or sample,
            'years': all_years,
            'adjacent_years': adj_years,
            'industries_by_year': inds_by_year,
            'available_fields': list(STANDARD_FIELDS),
            **cov,
            # G1-B：报表模板决定指标适用性（银行、保险不适用毛利率、流动比率等）
            'statement_template': _sem.normalize_template((meta or {}).get('statement_template')),
        }
        with _SAMPLE_CACHE_LOCK:
            _SAMPLE_CACHE[cache_key] = (sid, dataset_key, deepcopy(base_ctx), blob, meta)
        ctx = {**deepcopy(base_ctx), 'session_id': session_id}
    return sid, dataset_key, ctx, blob, meta

def meta_for_selection(sample: str) -> dict:
    from .samples import BUILTIN_SAMPLES, sample_metadata

    if sample in BUILTIN_SAMPLES:
        return {}
    try:
        return sample_metadata(sample)
    except (KeyError, OSError):
        return {}


class _ScopeAdviceReq(BaseModel):
    sample: str = Field(min_length=1, max_length=80)
    question: str = Field(min_length=1, max_length=2000)


class _SecContactReq(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=120)


class _SourceKeyReq(BaseModel):
    key: str = ''  # 长度与字符在保存时校验：框架的校验错误会回显输入


class _BuildReq(BaseModel):
    """美股传 sic；日本、韩国、A 股按行业传 market 与 key。"""

    sic: str | None = Field(default=None, pattern=r'^\d{4}$')
    market: Literal['cn', 'jp', 'kr'] | None = None
    key: str | None = Field(default=None, pattern=r'^[a-z0-9_]{3,60}$')

    @model_validator(mode='after')
    def _one_target(self) -> '_BuildReq':
        if (self.sic is None) == (self.market is None) or (self.market is None) != (self.key is None):
            raise ValueError('请传 sic，或同时传 market 与 key')
        return self


class _CnBuildReq(BaseModel):
    name: str = Field(default='自选组合', max_length=30)
    codes: str = Field(min_length=6, max_length=2000)


class _OpsReq(BaseModel):
    sample: str = 'c15'
    program: dict[str, Any]


class _OpsCompileReq(BaseModel):
    sample: str = 'c15'
    plan: dict[str, Any]


class _OpsReplayReq(BaseModel):
    sample: str = 'c15'
    recorded: dict[str, Any]


class _ResearchRequest(BaseModel):
    token: str | None = Field(default=None, pattern=r'^[a-zA-Z0-9_-]{12,64}$')


class _ResearchStartReq(_ResearchRequest):
    parent_run_id: str | None = None
    project_id: str | None = None
    parent_entry_id: str | None = None
    sample: str = 'c15'
    question: str = Field(min_length=1, max_length=500)
    mode: str = Field(default='confirm', pattern=r'^(confirm|auto)$')
    engine: str = Field(default='auto', pattern=r'^(auto|rule)$')
    budget: dict[str, Any] | None = None  # G5-1：保留原始值，normalize_budget 严格校验（拒绝布尔/小数）


class _ResearchActReq(_ResearchRequest):
    expected_revision: int
    auto: bool = False  # 确认计划时一并授权：之后的追加分析不再逐步确认


class _ResearchUpdateReq(BaseModel):
    expected_revision: int


class _ProjectUpdateReq(BaseModel):
    expected_revision: int
    title: str | None = None
    archived: bool | None = None


class _FromQuickReq(BaseModel):
    entry_id: str | None = None  # 从哪一项研究里的成果继续；另存后同一结果会出现在多项研究中


class _SaveAsReq(BaseModel):
    entry_id: str


class _ExtendBudgetReq(_ResearchRequest):
    """G5-1 B4：追加模型调用额度。additional_calls 为正整数（StrictInt 拒绝布尔/小数）；token 为幂等请求号。"""
    additional_calls: StrictInt
    expected_revision: int


class _WorkspaceResetReq(BaseModel):
    sample: str = 'c15'


class _ParseReq(BaseModel):
    sample: str = 'c15'
    question: str = Field(min_length=1)
    mode: str = 'rule'
    study_id: str | None = None
    project_id: str | None = None
    parent_entry_id: str | None = None


class _ConfirmReq(BaseModel):
    sample: str = 'c15'
    study_id: str | None = None
    project_id: str | None = None
    parent_entry_id: str | None = None
    candidate_digest: str
    operation_id: str
    expected_revision: int


class _MandatoryReq(BaseModel):
    sample: str = 'c15'
    study_id: str
    target_result_id: str | None = None


class _ExportReq(BaseModel):
    sample: str = 'c15'
    study_id: str


class _ModelConfigTestReq(BaseModel):
    base_url: str
    model: str
    api_key: str = ''


class _ModelConfigSaveReq(BaseModel):
    remember: bool = True
    source: str = Field(pattern='^(env|custom)$')
    base_url: str = ''
    model: str = ''
    api_key: str = ''


def _recent_samples(db: Path, exclude: str, limit: int = 2) -> list[str]:
    """最近使用的样本（按提问记录），新用户无历史时为空。G4-2 recent 预热策略用。"""
    try:
        with _connect(db, read_only=True) as con:
            rows = con.execute(
                'SELECT sample, max(updated_at) FROM question_log WHERE sample IS NOT NULL '
                'GROUP BY sample ORDER BY 2 DESC LIMIT ?', [limit + 1]).fetchall()
        return [r[0] for r in rows if r[0] in SAMPLES and r[0] != exclude][:limit]
    except Exception:  # noqa: BLE001 - 无历史/表不存在/库只读失败都按无最近样本
        return []


def create_app(
    db_path: Path | str | None = None,
    *,
    llm_transport_factory: Callable[[LLMConfig], Any] | None = None,
    preload_samples: bool = False,
    warmup_strategy: str | None = None,
) -> FastAPI:
    """Create a FastAPI application wrapping StudyService v1.

    warmup_strategy（G4-2）：all=默认样本同步预热+后台全量（G4 前行为）；current=仅默认样本；
    recent=默认样本+最近使用的至多 2 个样本。也可用 FINANCE_LAB_WARMUP 指定，默认 recent。
    对照实验（docs/G4-2_预热策略对照实验.md）：新库全量预热会与用户请求争抢导入与锁，
    首屏与切换均明显变慢；recent 对新用户等同 current，老用户常用样本免导入。
    """

    def _resolve_db_path() -> Path:
        if db_path is not None:
            return Path(db_path)
        return Path(os.getenv('FINANCE_LAB_DB') or DEFAULT_DB)

    def _default_sample() -> str:
        us = [k for k in SAMPLES if edgar_web.is_edgar_sample(k)]
        return next((k for k in PREFERRED_DEFAULT_SAMPLES if k in us), us[0] if us else 'c15')

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        if preload_samples:
            resolved = _resolve_db_path()
            strategy = warmup_strategy or os.getenv('FINANCE_LAB_WARMUP') or 'recent'
            primary = _default_sample()
            with diag.span('warmup_primary', strategy=strategy, sample=primary):
                try:
                    _build_sample_context(resolved, sample=primary, session_id='__preload__')
                except Exception:  # noqa: BLE001 - best-effort warmup
                    diag.event('warmup_primary_failed', sample=primary)

            def _warm_rest() -> None:
                from .scope_advice import warm_all

                diag.bind(request_id='warmup')
                if strategy == 'current':
                    rest: list[str] = []
                elif strategy == 'recent':
                    rest = _recent_samples(resolved, primary)
                else:
                    rest = list(SAMPLES)
                done = failed = 0
                with diag.span('warmup_rest', strategy=strategy, samples_total=len(rest)):
                    for sk in rest:
                        try:
                            _build_sample_context(resolved, sample=sk, session_id='__preload__')
                            done += 1
                        except Exception:  # noqa: BLE001
                            failed += 1
                            diag.event('warmup_sample_failed', sample=sk, error_type='warmup')
                    if strategy == 'all':
                        warm_all()
                diag.event('warmup_rest_done', strategy=strategy, samples_total=len(rest),
                           samples_done=done, samples_failed=failed)

            with diag.span('directory_backfill'):
                try:
                    done = backfill_directory_once(resolved)
                    if done:
                        diag.event('directory_backfill_done', **done)
                except Exception as exc:  # noqa: BLE001 - 补录失败不影响使用，下次启动重试
                    diag.event('directory_backfill_failed', error_type=type(exc).__name__)

            if strategy != 'current':
                threading.Thread(target=_warm_rest, name='sample-warmup', daemon=True).start()
        yield

    app = FastAPI(title='财报研究助手 API', version='1.0.0', lifespan=_lifespan)

    profile = ContextVar('model_profile', default='')

    @app.middleware('http')
    async def _g4_diagnostics(request: Request, call_next):
        # G4-0：每个请求一个 request_id，经 contextvars 传给下游计时；诊断关闭时仅生成编号。
        profile.set(request.cookies.get(model_preferences.COOKIE, ''))
        rid = request.headers.get('X-Request-Id') or diag.new_request_id()
        diag.bind(request_id=rid)
        started = time.perf_counter_ns()
        try:
            resp = await call_next(request)
        except Exception as exc:
            diag.span_duration('http_request', started, method=request.method, route=request.url.path,
                               status='error', error_type=type(exc).__name__)
            raise
        diag.span_duration('http_request', started, method=request.method, route=request.url.path,
                           status_code=resp.status_code, status='ok' if resp.status_code < 500 else 'error')
        resp.headers['X-Request-Id'] = rid
        return resp
    app.add_middleware(
        CORSMiddleware,
        allow_origins=['http://localhost:5173', 'http://127.0.0.1:5173'],
        allow_credentials=True,
        allow_methods=['*'],
        allow_headers=['*'],
    )

    state_lock = threading.RLock()
    from collections import OrderedDict
    _research_export_cache: OrderedDict[tuple, bytes] = OrderedDict()  # G4-2 研究导出缓存（LRU 32）
    build_manager = BuildManager(_resolve_db_path())
    # G4-1：进程启动时把上次遗留的活动任务标为 interrupted（失败与意外中断分开）
    from . import task_store
    try:
        interrupted = task_store.recover(_resolve_db_path())
        for t in interrupted:
            diag.event('task_interrupted', stage=t.get('kind'), reason=t.get('stage'))
    except Exception:  # noqa: BLE001 - 旧库/只读库不阻断启动
        pass
    app.state.build_manager = build_manager  # 启动器据此判断关页后是否还有任务在跑
    for root in built_roots():
        recover_samples(root)
    session_llm_configs: dict[str, LLMConfig] = {}
    verified_drafts: dict[str, str] = {}
    # 每个会话的连接测试序号：只有最新一次测试的结果能决定草稿是否已验证。
    test_generations: dict[str, int] = {}

    def _draft_fingerprint(cfg: LLMConfig) -> str:
        raw = f'{cfg.base_url}|{cfg.model}|{cfg.api_key}'.encode('utf-8')
        return hashlib.sha256(raw).hexdigest()

    def _env_llm_config() -> LLMConfig | None:
        try:
            return LLMConfig.from_env()
        except LLMServiceError:
            return None

    def _custom_config(session_id: str) -> LLMConfig | None:
        try:
            saved = model_preferences.ModelPreferences(_resolve_db_path()).load(profile.get())
        except OSError as exc:
            raise HTTPException(503, detail={'code': 'settings_read', 'message': '无法读取本机模型设置'}) from exc
        return saved or session_llm_configs.get(session_id)

    def _save_custom(session_id: str, cfg: LLMConfig | None, remember: bool,
                     request: Request, response: Response) -> None:
        store = model_preferences.ModelPreferences(_resolve_db_path())
        token = profile.get()
        try:
            if cfg and remember:
                token = store.save(cfg, token)
                response.set_cookie(model_preferences.COOKIE, token, max_age=model_preferences.MAX_AGE,
                                    path='/api/v1', httponly=True, samesite='strict',
                                    secure=request.url.scheme == 'https')
                profile.set(token)
            elif token:
                store.clear(token)
                response.delete_cookie(model_preferences.COOKIE, path='/api/v1')
                profile.set('')
        except OSError as exc:
            raise HTTPException(503, detail={'code': 'settings_write', 'message': '本机模型设置无法写入，请检查目录权限'}) from exc
        if cfg and not remember:
            session_llm_configs[session_id] = cfg
        else:
            session_llm_configs.pop(session_id, None)

    def _resolve_session_llm(session_id: str) -> tuple[str, LLMConfig | None]:
        with state_lock:
            custom = _custom_config(session_id)
        if custom is not None:
            return 'custom', custom
        env_cfg = _env_llm_config()
        return 'env', env_cfg

    def _make_llm_client(cfg: LLMConfig) -> LLMClient:
        transport = llm_transport_factory(cfg) if llm_transport_factory is not None else None
        return LLMClient(cfg, transport=transport)

    def _model_config_status(session_id: str) -> dict[str, Any]:
        env_cfg = _env_llm_config()
        with state_lock:
            custom_cfg = _custom_config(session_id)
        active_source = 'custom' if custom_cfg is not None else 'env'
        active_cfg = custom_cfg if custom_cfg is not None else env_cfg
        return {
            'source': active_source,
            'configured': active_cfg is not None,
            'model': active_cfg.model if active_cfg is not None else None,
            'base_url': mask_base_url(active_cfg.base_url) if active_cfg is not None else None,
            'env_configured': env_cfg is not None,
            'env_model': env_cfg.model if env_cfg is not None else None,
            'custom_configured': custom_cfg is not None,
            'remembered': custom_cfg is not None and session_id not in session_llm_configs,
            'custom_model': custom_cfg.model if custom_cfg is not None else None,
            'custom_base_url': mask_base_url(custom_cfg.base_url) if custom_cfg is not None else None,
            'presets': deepcopy(_MODEL_PRESETS),
        }

    # G4-2：按库路径复用 StudyService。此前每请求新建实例，_exports 导出缓存从未跨请求生效。
    _services: dict[str, StudyService] = {}

    def _service() -> StudyService:
        key = str(_resolve_db_path())
        with state_lock:
            if key not in _services:
                _services[key] = StudyService(DuckDBStudyStore(_resolve_db_path()))
            return _services[key]

    def _get_or_issue_session(request: Request, response: Response) -> str:
        sid = str(request.cookies.get(SESSION_COOKIE_NAME) or '').strip()
        if not sid:
            sid = f'web_{uuid.uuid4().hex[:16]}'
            response.set_cookie(
                key=SESSION_COOKIE_NAME,
                value=sid,
                httponly=True,
                samesite='lax',
                path='/',
            )
        return sid

    def _require_session(request: Request) -> str:
        sid = str(request.cookies.get(SESSION_COOKIE_NAME) or '').strip()
        if not sid:
            raise HTTPException(status_code=401, detail={'code': 'session_required', 'message': '请先打开研究工作区初始化会话'})
        return sid

    def _map_domain_error(exc: Exception) -> HTTPException:
        if isinstance(exc, StaleCandidateError):
            return HTTPException(status_code=409, detail={'code': 'stale_candidate', 'message': str(exc)})
        if isinstance(exc, PermissionError):
            return HTTPException(status_code=403, detail={'code': 'forbidden', 'message': str(exc)})
        if isinstance(exc, KeyError):
            return HTTPException(status_code=404, detail={'code': 'not_found', 'message': str(exc)})
        if isinstance(exc, duckdb.Error):  # 数据库报错含表名和语句，只写诊断，不给用户看
            diag.event('database_error', error_type=type(exc).__name__, message=str(exc)[:500])
            busy = isinstance(exc, duckdb.IOException) and 'lock' in str(exc).lower()
            return HTTPException(status_code=503 if busy else 500, detail={
                'code': 'database_busy' if busy else 'database_error',
                'message': '数据库正被另一个程序占用，请关闭它后重试。' if busy else
                           '读取本机数据库时出错，这次操作没有完成。请重启后再试；仍然出现时，请先备份 data/processed 目录再处理。'})
        return HTTPException(status_code=400, detail={'code': 'bad_request', 'message': str(exc)})

    def _all_samples() -> list[dict[str, Any]]:
        us = [edgar_web.catalog_entry(k) for k in SAMPLES if edgar_web.is_edgar_sample(k)]
        cn = [{**x, 'market': 'cn'} for x in deepcopy(_SAMPLE_CATALOG)]
        if 'c15_periods' in SAMPLES:
            cn.append(dict(key='c15_periods', market='cn', title='酒饮企业（年报与季度原文）',
                           description='36 家年度样本，部分公司有年报分季度数据，按年报公告日可用。'))
        # 退役样本仍返回（旧研究按它显示标题、打开记录），前端不放进选择列表
        for x in cn:
            if x['key'] in RETIRED_SAMPLES:
                x.update(retired=True, replaced_by=RETIRED_SAMPLES[x['key']])
        for x in us + cn:
            if x['key'] in HIDDEN_SAMPLES:
                x['hidden'] = True
        return us + cn

    def _sample_info(sample: str) -> dict[str, Any]:
        return next((x for x in _all_samples() if x['key'] == sample), {'key': sample, 'title': sample, 'description': ''})

    @app.post('/api/v1/presence')
    def presence() -> dict[str, Any]:
        """网页询问服务是否随网页关闭。双击启动时由 launch/launcher.py 先行应答；其他方式启动时不需要保持连接。"""
        return {'managed': False}

    @app.get('/api/v1/samples')
    def list_samples(request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        samples = _all_samples()
        us = [x['key'] for x in samples if x.get('market') == 'us']
        default = next((k for k in PREFERRED_DEFAULT_SAMPLES if k in us), us[0] if us else 'c15')
        return {'default_sample': default, 'samples': samples}

    # ---------------- G1-C 受控操作集 ----------------
    _ops_panels: dict[str, tuple[str, Any, str]] = {}

    def _ops_panel(sample: str) -> tuple[Any, str]:
        if sample not in SAMPLES:
            raise HTTPException(status_code=404, detail={'code': 'not_found', 'message': f'未知数据集 {sample}'})
        blob, _, meta = load_sample(sample)
        sha = hashlib.sha256(blob).hexdigest()
        cached = _ops_panels.get(sample)
        if cached is None or cached[0] != sha:
            cached = (sha, ops.Panel.from_blob(blob, meta), _sem.normalize_template((meta or {}).get('statement_template')))
            _ops_panels[sample] = cached
        return cached[1], cached[2]

    @app.get('/api/v1/ops/catalog')
    def ops_catalog(request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        return ops.op_catalog()

    @app.post('/api/v1/ops/validate')
    def ops_validate(req: _OpsReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        panel, template = _ops_panel(req.sample)
        errors = ops.validate_program(req.program, panel, template=template)
        return {'ok': not errors, 'errors': errors}

    @app.post('/api/v1/ops/run')
    def ops_run(req: _OpsReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        panel, template = _ops_panel(req.sample)
        try:
            return ops.run_program(req.program, panel, template=template)
        except ops.OpsValidationError as exc:
            raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

    @app.post('/api/v1/ops/compile')
    def ops_compile(req: _OpsCompileReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        try:
            return {'program': compile_task_plan(req.plan)}
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail={'code': 'bad_plan', 'message': f'无法编译该方案：{exc}'}) from exc

    @app.post('/api/v1/ops/replay')
    def ops_replay(req: _OpsReplayReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        blob, _, meta = load_sample(req.sample)
        try:
            return ops.replay_program(req.recorded, blob, meta)
        except (ops.OpsValidationError, KeyError, ValueError, TypeError) as exc:
            return {'ok': False, 'mismatches': [{'field': 'program', 'message': str(exc)}]}

    # ---------------- G1-D 研究循环 ----------------
    def _research_store() -> ResearchStore:
        return ResearchStore(_resolve_db_path())

    def _directory() -> ResearchDirectory:
        return ResearchDirectory(_resolve_db_path())

    def _index_research(session_id: str, rec: dict, *, project_id: str | None = None,
                        parent_entry_id: str | None = None) -> dict:
        from .research_directory import research_index_metadata
        directory = _directory()
        parent_run = rec.get('parent_run_id') or (rec.get('update_of') or {}).get('run_id')
        if parent_run and not parent_entry_id:
            parent = directory.find_entry(session_id, run_id=parent_run)
            parent_entry_id = parent and parent['entry_id']
            if parent and project_id and parent['project_id'] != project_id:
                raise PermissionError('父成果不属于所选研究')
            project_id = project_id or (parent and parent['project_id'])
        source_study = (rec.get('source_quick') or {}).get('study_id')
        if source_study and not parent_entry_id:
            parent = directory.find_entry(session_id, study_id=source_study)
            parent_entry_id = parent and parent['entry_id']
            project_id = project_id or (parent and parent['project_id'])
        metadata = research_index_metadata(rec)
        status, _ = question_log.research_status(rec)
        return directory.record(session_id, kind='update' if rec.get('update_of') else 'research', question=rec.get('question') or '',
                                title=metadata['title'], subtitle=metadata['subtitle'], sample=rec.get('sample'), status=status,
                                project_id=project_id, parent_entry_id=parent_entry_id, run_id=rec['run_id'],
                                request_id='run:' + rec['run_id'], summary=rec.get('followup') or
                                ('更新数据版本' if rec.get('update_of') else '深入研究'))

    def _research_engine(session_id: str, sample: str, engine_kind: str) -> tuple[ResearchEngine, dict]:
        _, _, ctx, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
        from .period_store import attach
        meta = attach(sample, blob, meta)
        eng = _engine_from(session_id, blob, meta, engine_kind, ctx.get('unit'))
        eng.snapshot_blob, eng.snapshot_meta = blob, meta
        return eng, ctx

    def _engine_from(session_id: str, blob: bytes, meta: dict | None, engine_kind: str, unit: Any = None) -> ResearchEngine:
        client = None
        if engine_kind == 'auto':
            _, cfg = _resolve_session_llm(session_id)
            if cfg is not None:
                client = _make_llm_client(cfg)
        cur = str((meta or {}).get('currency') or unit or (meta or {}).get('unit') or '').upper()
        return ResearchEngine(ops.Panel.from_blob(blob, meta), template=(meta or {}).get('statement_template') or 'general',
                              currency=normalize_currency(cur), client=client)

    def _record_data(rec: dict) -> tuple[bytes, dict]:
        """研究绑定的样本版本：优先读快照；旧记录没有快照时，仅在当前样本内容未变时使用当前样本。"""
        try:
            return load_snapshot((rec.get('snapshot') or {}).get('id') or rec['dataset'])
        except KeyError:
            if (rec.get('snapshot') or {}).get('metadata_sha256'):
                raise ResearchError('snapshot_missing', '该研究绑定的快照丢失，请恢复原快照后重试。') from None
            blob, _, meta = load_sample(rec['sample'])
            if hashlib.sha256(blob).hexdigest() != rec['dataset']:
                raise ResearchError('snapshot_missing', '这条研究创建时的样本版本已不存在（早于快照机制），当前样本已变化，无法继续或导出') from None
            ensure_snapshot(blob, meta)
            return blob, meta

    def _close_interrupted() -> None:
        """重启后，方案没有生成完的研究标为未完成并补进目录，否则提问会丢失，页面一直显示处理中。"""
        from .research import _now
        store = _research_store()
        for session_id, rec in store.unplanned():
            left = task_store.state(_resolve_db_path(), rec['run_id'])
            if left != 'interrupted' and not (left is None and 'index_target' in rec):  # 后者：登记任务之前就中断
                continue
            target = rec.pop('index_target', None) or {}
            if target.get('parent_run_id'):
                rec['parent_run_id'] = target['parent_run_id']
            rec.update(status='failed', updated_at=_now(), understanding={
                'source': 'interrupted', 'reason': '生成方案时服务中断，这项研究没有完成，也没有保存结果。可以重新提交。'})
            store.save(session_id, rec, expected_revision=rec['revision'])
            try:
                _index_research(session_id, rec, project_id=target.get('project_id'), parent_entry_id=target.get('parent_entry_id'))
            except (KeyError, PermissionError, ValueError):  # 原研究已归档删除或不可见：另立一项，不丢提问
                _index_research(session_id, {k: v for k, v in rec.items() if k != 'parent_run_id'})

    try:
        _close_interrupted()
    except Exception:  # noqa: BLE001 - 不阻断启动
        diag.event('task_checkpoint_failed', error_type='interrupted_research')

    def _research_public(record: dict, session_id: str | None = None) -> dict[str, Any]:
        out = deepcopy(record)
        from .research_update import update_capability
        out['update_capability'] = update_capability(record)
        indexed = _directory().find_entry(session_id, run_id=record.get('run_id')) if session_id and record.get('run_id') else None
        if indexed:
            out['project_id'] = indexed['project_id']
            out['entry_id'] = indexed['entry_id']
        for call in out.get('model_calls') or []:
            call.pop('raw_text', None)
        return _sanitize_public_payload(out)

    def _research_error(exc: Exception) -> HTTPException:
        if isinstance(exc, ops.OpsValidationError):
            return HTTPException(status_code=422, detail=exc.to_dict())
        if isinstance(exc, ResearchConflict):
            return HTTPException(status_code=409, detail={'code': 'stale_research', 'message': str(exc)})
        if isinstance(exc, AlreadyRunning):
            return HTTPException(status_code=409, detail={'code': 'research_running', 'message': str(exc)})
        if isinstance(exc, ResearchError):
            return HTTPException(status_code=409 if exc.code == 'not_pending' else 400, detail={'code': exc.code, 'message': str(exc)})
        return _map_domain_error(exc)

    progress = ProgressRegistry()
    app.state.progress = progress  # G4-1：启动器关页前查询是否有研究在运行

    @app.get('/api/v1/research/progress/{token}')
    def progress_get(token: str, request: Request):
        session_id = _require_session(request)
        saved = _research_store().find_request(session_id, token)
        try:
            out = progress.read(session_id, token)
        except KeyError as exc:
            if not saved:
                raise _research_error(exc) from exc
            out = {'stage': '研究已保存', 'completed': len(saved.get('results') or []),
                   'total': len(saved.get('results') or []), 'cancelling': False}
        if saved:
            out.update(run_id=saved['run_id'], status=saved.get('status'))
        return out

    @app.post('/api/v1/research/progress/{token}/cancel')
    def progress_cancel(token: str, request: Request):
        try:
            return progress.read(_require_session(request), token, cancel=True)
        except KeyError as exc:
            raise _research_error(exc) from exc

    @app.get('/api/v1/research/{run_id}/evidence/{result_id}')
    def evidence_get(run_id: str, result_id: str, request: Request):
        session_id = _require_session(request)
        try:
            rec = _research_store().load(session_id, run_id)
            blob, meta = _record_data(rec)
            return inspect_evidence(rec, ops.Panel.from_blob(blob, meta), result_id)
        except Exception as exc:
            raise _research_error(exc) from exc

    def _run_controlled(session_id, token, rec, eng, action, revision=None):
        from .filing_evidence import VERSION, collect
        from .research import _now
        store = _research_store()
        chain = []
        if rec.get('parent_run_id'):
            from .continuation import chain_of
            parent = store.load(session_id, rec['parent_run_id'])
            if parent['snapshot']['id'] != rec['snapshot']['id']:
                raise ResearchConflict('父研究的快照不一致')
            if parent['ops_version'] == rec['ops_version']:
                eng.panel.prior_results = parent['results']
            chain = chain_of(lambda rid: store.load(session_id, rid), rec)  # 只读取同一会话的研究
        with progress.track(session_id, token, rec['run_id']):
            # 读取记录到登记执行之间，另一次执行可能刚好保存；此时不能再算一遍
            if revision is not None and store.load(session_id, rec['run_id']).get('revision') != revision:
                raise ResearchConflict('研究记录已被更新，请刷新后再操作')
            db = _resolve_db_path()
            task_store.begin(db, 'research', rec['run_id'], ref_id=rec['run_id'],
                             input_version=str((rec.get('snapshot') or {}).get('id') or rec.get('dataset') or ''))
            try:
                checkpoint('正在准备分析方案')
                action()
                if chain:
                    from .continuation import link_sources
                    link_sources(rec, chain)
                checkpoint('正在保存研究')
            except Cancelled:
                rec.update(status='cancelled', pending=None, conclusion=None, hypotheses=[], limitations=[])
                rec['steps'] = rec['steps'][:len(rec['results'])]
                rec['guards'] = [g for g in rec['guards'] if g['step'] in {r['result_id'] for r in rec['results']}]
                rec['filing_evidence'] = {'version': VERSION, 'reports': collect(rec['results'], eng.panel)}
                rec['actions'].append({'actor': 'user', 'action': 'cancel', 'round': rec['round'],
                                       'at': _now(), 'reason': '用户停止研究，保留已完成的计算'})
            except Exception:
                try:
                    task_store.finish(db, rec['run_id'], 'failed')
                except Exception:  # noqa: BLE001
                    diag.event('task_checkpoint_failed', error_type='research_finish_failed', run_id=rec['run_id'])
                raise
            rec['updated_at'] = _now()
            store.save(session_id, rec, expected_revision=revision)
            try:
                task_store.finish(db, rec['run_id'], 'cancelled' if rec['status'] == 'cancelled' else 'done')
            except Exception:  # noqa: BLE001
                diag.event('task_checkpoint_failed', error_type='research_finish', run_id=rec['run_id'])
        return _research_public(rec)

    @app.post('/api/v1/research/start')
    def research_start(req: _ResearchStartReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        store = _research_store()
        request_data = req.model_dump()
        request_data.pop('token', None)
        request_data['question'] = req.question.strip()
        request_fingerprint = hashlib.sha256(json.dumps(request_data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        existing = store.find_request(session_id, req.token)
        if existing:
            if existing.get('request_fingerprint') != request_fingerprint:
                raise _research_error(ResearchConflict('请求编号已用于不同参数，请使用新的请求编号'))
            return _research_public(existing, session_id)
        qid = None
        try:
            parent = store.load(session_id, req.parent_run_id) if req.parent_run_id else None
            if parent:
                if parent['sample'] != req.sample or not parent.get('snapshot'):
                    raise ResearchConflict('请在原研究所属样本内追问')
                if parent['status'] not in ('done', 'budget_exhausted', 'needs_clarification', 'cancelled', 'rejected'):
                    raise ResearchConflict('请先完成当前研究')
                blob, meta = _record_data(parent)
                eng = _engine_from(session_id, blob, meta, req.engine)
                snapshot = parent['snapshot']
            else:
                eng, ctx = _research_engine(session_id, req.sample, req.engine)
                from .dataset_reader import dataset_version
                from .export_policy import decide
                snapshot = {**ensure_snapshot(eng.snapshot_blob, eng.snapshot_meta),
                            'sample_title': (eng.snapshot_meta or {}).get('title') or req.sample,
                            # G3-2：年度样本、季度版本、主体映射与来源清单绑定的数据集版本
                            'dataset_version': dataset_version(eng.snapshot_blob, eng.snapshot_meta)}
                if decide(eng.snapshot_meta, 'zip_share')['content'] == 'minimal':  # 年度与季度来源统一判定
                    snapshot['export_limited'] = True
            rec = eng.new_record(req.question.strip(), req.sample, req.mode, req.budget)
            rec.update(engine='model' if eng.client is not None else 'rule', snapshot=snapshot, request_id=req.token,
                       request_fingerprint=request_fingerprint)
            # 只在方案生成完之前保留：这期间服务中断，重启后据此归入原来的研究
            rec['index_target'] = {'project_id': req.project_id, 'parent_entry_id': req.parent_entry_id}
            if parent:
                rec['index_target']['parent_run_id'] = parent['run_id']
            diag.bind(run_id=rec['run_id'])
            # 创建即持久化；唯一请求键让并发重复提交复用同一条记录。
            saved = store.save(session_id, rec)
            if saved['run_id'] == rec['run_id']:
                qid = _qlog_submit(session_id, mode='followup' if req.parent_run_id else 'research', question=req.question,
                                   engine=req.engine, sample=req.sample)
                if parent:
                    rec.update(parent_run_id=parent['run_id'], followup=req.question.strip())

                def start():
                    rec.pop('index_target', None)
                    if parent:
                        from .continuation import chain_of, record_state
                        plan_branch(eng, rec, parent, chain_of(lambda rid: store.load(session_id, rid), rec))
                        record_state(eng.panel, rec, parent)
                    else:
                        eng.plan(rec, ctx)
                    if req.mode == 'auto' and rec['status'] == 'awaiting_confirmation':
                        rec['actions'].append({'actor': 'user', 'action': 'authorize_budget', 'round': 0, 'at': rec['created_at'],
                                               'reason': f'用户授权自动研究，预算：{rec["budget"]}'})
                        eng.confirm(rec)
                out = _run_controlled(session_id, req.token, rec, eng, start)
                _index_research(session_id, out, project_id=req.project_id, parent_entry_id=req.parent_entry_id)
            else:
                out = saved
            out = _research_public(out, session_id)
        except Exception as exc:
            err = _research_error(exc)
            _qlog_update(qid, status='failed', detail=_err_text(err))
            raise err from exc
        st, detail = question_log.research_status(out)
        advice = _advice_for(req.question, req.sample) if st in ('needs_clarification', 'out_of_scope', 'failed', 'needs_model') else None
        if advice and advice['issues']:
            st = 'out_of_scope' if st in ('needs_clarification', 'failed') else st
            detail = ' '.join(i['message'] for i in advice['issues'])
        _qlog_update(qid, status=st, detail=detail, run_id=out.get('run_id'))
        if qid:
            response.headers['X-Question-Id'] = qid
        # 研究记录的形状保持与 GET /research/{id} 一致；只有确实超出范围时才附带建议
        return {**out, 'scope_advice': advice} if advice and advice['issues'] else out

    @app.get('/api/v1/research')
    def research_list(request: Request, response: Response, sample: str | None = Query(default=None)) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        return {'runs': _research_store().list(session_id, sample)}

    @app.get('/api/v1/research/{run_id}')
    def research_get(run_id: str, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        try:
            running = progress.active(session_id, run_id)  # 先看是否在执行，再读记录：避免刚完成时返回旧方案
            out = _research_public(_research_store().load(session_id, run_id), session_id)
            if running:
                return {**out, 'running': running}
            if out['status'] == 'awaiting_confirmation' and task_store.state(_resolve_db_path(), run_id) == 'interrupted':
                out['interrupted'] = True  # 上次执行时服务中断，结果没有保存；方案仍可重新确认
            return out
        except Exception as exc:
            raise _research_error(exc) from exc

    @app.post('/api/v1/research/{run_id}/update')
    def research_update(run_id: str, req: _ResearchUpdateReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        store = _research_store()
        try:
            original = store.load(session_id, run_id)
            eng, _ = _research_engine(session_id, original['sample'], 'rule')
            from .research_update import update_research
            out = update_research(store, session_id, run_id, target_sample=original['sample'],
                                  target_blob=eng.snapshot_blob, target_meta=eng.snapshot_meta,
                                  expected_revision=req.expected_revision)
            if out.get('run_id') != run_id:
                _index_research(session_id, out)
            return _research_public(out, session_id)
        except Exception as exc:
            raise _research_error(exc) from exc

    def _research_act(run_id: str, req: _ResearchActReq, request: Request, response: Response, action: str) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        diag.bind(run_id=run_id)
        store = _research_store()
        try:
            rec = store.load(session_id, run_id)
            if rec.get('revision') != req.expected_revision:
                raise ResearchConflict('研究记录已被更新，请刷新后再操作')
            blob, meta = _record_data(rec)
            eng = _engine_from(session_id, blob, meta, 'auto' if rec.get('engine') == 'model' else 'rule')
            if action == 'confirm' and req.auto and rec.get('mode') != 'auto':
                from .research import _now
                rec['mode'] = 'auto'
                rec['actions'].append({'actor': 'user', 'action': 'authorize_budget', 'round': rec.get('round', 0), 'at': _now(),
                                       'reason': f'用户授权按计划全部执行，预算：{rec["budget"]}'})
            execute = eng.confirm if action == 'confirm' else eng.decline
            out = _run_controlled(session_id, req.token, rec, eng, lambda: execute(rec), req.expected_revision)
        except Exception as exc:
            raise _research_error(exc) from exc
        st, detail = question_log.research_status(out)
        from .research_directory import research_index_metadata
        named = research_index_metadata(out) if st == 'done' else {}
        _directory().update_run_status(session_id, run_id, st, title=named.get('title', ''), subtitle=named.get('subtitle', ''))
        _qlog_update(_qlog_find(session_id, run_id=run_id), status=st, detail=detail)
        return _research_public(out, session_id)

    @app.post('/api/v1/research/{run_id}/confirm')
    def research_confirm(run_id: str, req: _ResearchActReq, request: Request, response: Response) -> dict[str, Any]:
        return _research_act(run_id, req, request, response, 'confirm')

    @app.post('/api/v1/research/{run_id}/decline')
    def research_decline(run_id: str, req: _ResearchActReq, request: Request, response: Response) -> dict[str, Any]:
        return _research_act(run_id, req, request, response, 'decline')

    @app.post('/api/v1/research/{run_id}/extend-budget')
    def research_extend_budget(run_id: str, req: _ExtendBudgetReq, request: Request, response: Response) -> dict[str, Any]:
        """G5-1 B4：预算耗尽后追加调用次数。原总额加 N，不重置用量；幂等请求号重复只生效一次。"""
        session_id = _get_or_issue_session(request, response)
        store = _research_store()
        try:
            if type(req.additional_calls) is not int or req.additional_calls < 1:
                raise ResearchError('bad_budget', '追加次数须为正整数')
            if not req.token:
                raise ResearchError('bad_request', '需要幂等请求号（token）')
            rec = store.load(session_id, run_id)
            if rec.get('revision') != req.expected_revision:
                raise ResearchConflict('研究记录已被更新，请刷新后再操作')
            for a in rec.get('actions') or []:
                if a.get('action') == 'extend_budget' and a.get('request_id') == req.token:
                    return _research_public(rec)  # 幂等：同一请求号不重复追加
            if rec['status'] != 'budget_exhausted':
                raise ResearchConflict('仅预算耗尽的研究可以追加次数；当前状态可继续追问或确认')
            before = rec['budget']['model_calls']
            from .research import _now
            rec['budget']['model_calls'] = before + req.additional_calls
            rec['status'] = 'awaiting_confirmation'
            rec['pending'] = {'kind': 'resume_review', 'steps': []}
            rec['actions'].append({'actor': 'user', 'action': 'extend_budget', 'round': rec.get('round', 0),
                                   'at': _now(), 'additional': req.additional_calls, 'request_id': req.token,
                                   'reason': f'追加 {req.additional_calls} 次模型调用（{before} → {before + req.additional_calls}），用量不重置'})
            store.save(session_id, rec, expected_revision=req.expected_revision)
        except Exception as exc:
            raise _research_error(exc) from exc
        return _research_public(rec)

    @app.get('/api/v1/research/{run_id}/export.zip')
    def research_export(run_id: str, request: Request, response: Response,
                        variant: str = Query(default='share', pattern=r'^(share|audit)$')) -> Response:
        session_id = _get_or_issue_session(request, response)
        try:
            rec = _research_store().load(session_id, run_id)
            blob, meta = _record_data(rec)
            previous = None
            if rec.get('update_of'):
                try:
                    previous_record = _research_store().load(session_id, rec['update_of']['run_id'])
                    previous_blob, previous_meta = _record_data(previous_record)
                    previous = (previous_record, previous_blob, previous_meta)
                except (KeyError, ResearchError):
                    previous = None
            with diag.span('research_export', run_id=run_id, operation=variant):
                # G4-2：同修订号 + 同快照 + 同授权 + 同变体的重复导出直接复用，追加操作后修订号变化即失效
                from .export_policy import cache_key as policy_cache_key
                key = (run_id, rec.get('revision'), variant, (rec.get('snapshot') or {}).get('id'),
                       ((previous[0].get('snapshot') or {}).get('id') if previous else None), policy_cache_key(meta))
                data = _research_export_cache.get(key)
                if data is None:
                    data = build_research_bundle(rec, blob, meta, variant=variant, previous=previous)
                    _research_export_cache[key] = data
                    _research_export_cache.move_to_end(key)
                    while len(_research_export_cache) > 32:  # 字节预算：至多 32 个最近包
                        _research_export_cache.popitem(last=False)
                else:
                    diag.event('research_export_cached', run_id=run_id)
        except Exception as exc:
            raise _research_error(exc) from exc
        return Response(content=data, media_type='application/zip',
                        headers={'Content-Disposition': f'attachment; filename="research_{run_id}{"_audit" if variant == "audit" else ""}.zip"'})

    @app.get('/api/v1/research/{run_id}/report.md')
    def research_report(run_id: str, request: Request, response: Response) -> Response:
        """G2-13 A5：可读报告（与导出包中的 report.md 相同，按分享版记录生成，不调用模型）。"""
        from .content_report import render_report
        from .research_store import share_record

        session_id = _get_or_issue_session(request, response)
        try:
            rec = _research_store().load(session_id, run_id)
        except Exception as exc:
            raise _research_error(exc) from exc
        text = render_report(share_record(rec))
        if (rec.get('snapshot') or {}).get('export_limited'):  # G3-2：与导出包同一授权判定
            from .export_policy import decide, minimal_report_md
            from .research_store import load_snapshot
            try:
                meta = load_snapshot(rec['snapshot']['id'])[1]
            except (KeyError, ValueError):
                meta = None
            if meta is None or decide(meta, 'report_md')['content'] == 'minimal':
                text = minimal_report_md(meta, kind='研究', ident=run_id)
        return Response(content=text.encode('utf-8'), media_type='text/markdown; charset=utf-8',
                        headers={'Content-Disposition': f'attachment; filename="report_{run_id}.md"'})

    # ---------------- 数据集管理：占用空间、删除、A 股自选组合 ----------------
    @app.get('/api/v1/datasets')
    def datasets(request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        rep = storage_report()
        info = {x['key']: x for x in _all_samples()}
        refs = _research_store().references()
        for it in rep['items']:
            it.update({k: info.get(it['key'], {}).get(k) for k in ('title', 'market', 'built_at')})
            it['hidden'] = it['key'] in HIDDEN_SAMPLES
            it['research_refs'] = refs['by_sample'].get(it['key'], 0)
        rep['snapshot_bytes'] = sum(f.stat().st_size for f in SNAPSHOT_ROOT.rglob('*') if f.is_file()) if SNAPSHOT_ROOT.is_dir() else 0
        return rep

    @app.delete('/api/v1/datasets/{key}')
    def delete_dataset(key: str, request: Request, response: Response, purge_cache: bool = Query(default=True)) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        job = build_manager.status()
        if job and job.get('state') == 'running':  # 正在导入的样本可能共用同一批缓存
            raise HTTPException(status_code=409, detail={'code': 'build_busy', 'message': '正在导入数据，完成或取消后再删除'})
        try:
            res = delete_sample(key, purge_cache=purge_cache)
            # 被研究引用的样本版本已保存在快照中，删除目录后旧研究仍可打开、继续和导出
            res['research_refs'] = _research_store().references()['by_sample'].get(key, 0)
        except SourceError as exc:
            code = 404 if exc.code == 'not_found' else 400
            raise HTTPException(status_code=code, detail=exc.to_dict()) from exc
        _ops_panels.pop(key, None)
        with _SAMPLE_CACHE_LOCK:
            for ck in [ck for ck in _SAMPLE_CACHE if ck[1] == key]:
                _SAMPLE_CACHE.pop(ck, None)
        return res

    @app.post('/api/v1/datasets/cache/cleanup')
    def cleanup_cache(request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        job = build_manager.status()
        if job and job.get('state') == 'running':  # 刚下载、还没有写进样本的缓存会被当成未引用
            raise HTTPException(status_code=409, detail={'code': 'build_busy', 'message': '正在导入数据，完成或取消后再清理'})
        res = cleanup_orphan_cache()
        current = set()
        for k in SAMPLES:
            try:
                current.add(hashlib.sha256(SAMPLES[k][1].read_bytes()).hexdigest())
            except OSError:
                pass
        res.update(cleanup_snapshots(_research_store().references()['snapshots'], keep=current))
        return res

    @app.post('/api/v1/cn/build')
    def build_cn(req: _CnBuildReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        try:
            codes = parse_codes(req.codes)
            job = build_manager.start_cn(req.name, codes)
        except SourceError as exc:
            raise HTTPException(status_code=409 if exc.code == 'build_busy' else 400, detail=exc.to_dict()) from exc
        return {'job': job}

    # ---------------- SEC 联系方式（EDGAR User-Agent），界面填写，保存在本地 ----------------
    @app.get('/api/v1/sec-contact')
    def get_sec_contact(request: Request, response: Response) -> dict[str, Any]:
        from .sources.edgar.contact import contact_status

        _get_or_issue_session(request, response)
        return contact_status()

    @app.put('/api/v1/sec-contact')
    def put_sec_contact(req: _SecContactReq, request: Request, response: Response) -> dict[str, Any]:
        from .sources.edgar.contact import contact_status, save_contact

        _get_or_issue_session(request, response)
        try:
            save_contact(req.name, req.email)
        except SourceError as exc:
            raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
        return contact_status()

    @app.delete('/api/v1/sec-contact')
    def delete_sec_contact(request: Request, response: Response) -> dict[str, Any]:
        from .sources.edgar.contact import clear_contact, contact_status

        _get_or_issue_session(request, response)
        clear_contact()
        return contact_status()

    # ---------------- 日本、韩国来源密钥：界面填写，保存在本机，接口不返回密钥内容 ----------------
    @app.get('/api/v1/source-keys/{market}')
    def get_source_key(market: Literal['jp', 'kr'], request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        return panel_status(market)

    @app.put('/api/v1/source-keys/{market}')
    def put_source_key(market: Literal['jp', 'kr'], req: _SourceKeyReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        try:
            save_panel_key(market, req.key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail={'code': 'invalid_key', 'message': str(exc)}) from exc
        return panel_status(market)

    @app.delete('/api/v1/source-keys/{market}')
    def delete_source_key(market: Literal['jp', 'kr'], request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        clear_panel_key(market)
        return panel_status(market)

    @app.get('/api/v1/industries')
    def list_industries(request: Request, response: Response,
                        market: Literal['us', 'cn', 'jp', 'kr'] = Query(default='us')) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        if market != 'us':
            sizes = {it['key']: it for it in storage_report()['items']}
            return {'market': market, 'industries': industry_catalog.options(market, set(SAMPLES), sizes),
                    'preflight': industry_catalog.preflight(market), 'job': build_manager.status()}
        return {'industries': edgar_web.industry_options(), 'job': build_manager.status()}

    @app.post('/api/v1/industries/build')
    def build_industry(req: _BuildReq, request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        try:
            job = build_manager.start(req.sic) if req.sic else build_manager.start_industry(req.market, req.key)
        except SourceError as exc:
            status = {'build_busy': 409, 'unknown_industry': 404}.get(exc.code, 400)
            raise HTTPException(status_code=status, detail=exc.to_dict()) from exc
        return {'job': job}

    @app.get('/api/v1/tasks')
    def list_tasks(request: Request, response: Response) -> dict[str, Any]:
        """G4-1：最近的导入与研究任务，含上次进程中断的遗留任务（interrupted）。"""
        _get_or_issue_session(request, response)
        return {'tasks': task_store.list_tasks(_resolve_db_path())}

    @app.get('/api/v1/industries/job')
    def industry_job(request: Request, response: Response) -> dict[str, Any]:
        """只读任务进度，供页面轮询，不重新统计占用空间。"""
        _get_or_issue_session(request, response)
        return {'job': build_manager.status()}

    @app.post('/api/v1/industries/cancel')
    def cancel_industry(request: Request, response: Response) -> dict[str, Any]:
        _get_or_issue_session(request, response)
        try:
            return {'job': build_manager.cancel()}
        except SourceError as exc:
            raise HTTPException(status_code=409, detail=exc.to_dict()) from exc

    @app.get('/api/v1/catalog')
    def get_catalog(request: Request, response: Response, sample: str = Query(default='c15')) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        try:
            _, _, ctx, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        fields = set(ctx.get('available_fields') or [])
        info = _sample_info(sample)
        from .period_store import attach, quarter_summary
        qsum = quarter_summary(attach(sample, blob, meta))
        quarterly = qsum['companies']
        model_status = _model_config_status(session_id)
        tasks = [
            {**{k: v for k, v in t.items() if k != 'requires'}, 'available': all(f in fields for f in t['requires'])}
            for t in _TASK_CATALOG
        ]
        industries = sorted({i for v in (ctx.get('industries_by_year') or {}).values() for i in v})
        return {
            'sample': sample,
            'title': info['title'],
            'description': info['description'],
            'coverage': {
                **({'quarter_years': sorted({int(y) for years in quarterly.values() for y in years}),
                    'quarter_company_count': len(quarterly), 'quarter_note': qsum.get('note'),
                    # 示例优先挑有中文名的公司（日、韩公司不在中文名对照表时显示原文名）
                    'quarter_example': next((f"例如，{c['name']} {max(quarterly[c['code']])} 年各季度营收是多少？"
                                             for c in sorted(ctx['companies'], key=lambda c: c.get('code') in _native_named(meta))
                                             if quarterly.get(c['code'])), None)}
                   if quarterly else {}),
                'years': ctx.get('years') or [],
                'adjacent_years': ctx.get('adjacent_years') or [],
                'company_count': len(ctx.get('companies') or []),
                'industries': industries,
                'unit': ctx.get('unit'),
                'scope': ctx.get('scope'),
                'industry_standard': ctx.get('industry_standard'),
                'source_summary': ctx.get('source_summary'),
                'field_count': len(fields),
            },
            'companies': [
                {'code': c.get('code'), 'name': c.get('name'), 'sub_industry': c.get('sub_industry'), 'years': c.get('years') or [],
                 # B7-6：跨市场数据集各公司币种不同，单家公司的金额按自己的币种显示
                 **({'currency': (meta or {})['company_currency'].get(c.get('code'))} if (meta or {}).get('company_currency') else {})}
                for c in (ctx.get('companies') or [])
            ],
            'metrics': _metric_catalog(fields, ctx.get('statement_template') or 'general'),
            'statement_template': ctx.get('statement_template') or 'general',
            'selection': selection_funnel(sample, meta_for_selection(sample)),
            'fields': {m['metric_id']: m.get('zh_name') for m in list_metrics() if m.get('kind') == 'raw'},
            'tasks': tasks,
            'examples': (
                edgar_web.examples_for(sample) if edgar_web.is_edgar_sample(sample) else deepcopy(_EXAMPLES.get(sample, []))
            ),
            'market': info.get('market') or 'cn',
            'boundaries': _boundaries(ctx.get('statement_template') or 'general'),
            'model': {
                'configured': model_status['configured'],
                'model': model_status['model'],
                'source': model_status['source'],
            },
        }

    @app.get('/api/v1/model-config')
    def get_model_config(request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        return _sanitize_public_payload(_model_config_status(session_id))

    @app.post('/api/v1/model-config/test')
    def test_model_config(req: _ModelConfigTestReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        # 新测试开始即作废旧的成功记录；失败时不再复用。已生效的配置保持不变。
        with state_lock:
            generation = test_generations.get(session_id, 0) + 1
            test_generations[session_id] = generation
            verified_drafts.pop(session_id, None)
        try:
            clean_url = validate_custom_base_url(req.base_url)
            model_name = req.model.strip()
            if not model_name:
                raise LLMServiceError('invalid_model', '请填写模型名称')
            raw_key = req.api_key.strip()
            if not raw_key:
                with state_lock:
                    existing = _custom_config(session_id)
                if existing is not None and normalize_llm_base_url(existing.base_url) == clean_url:
                    raw_key = existing.api_key
            if not raw_key:
                raise LLMServiceError('missing_api_key', '请填写 API Key')
            cfg = LLMConfig(provider='custom', base_url=clean_url, api_key=raw_key, model=model_name, timeout_s=60.0)
            transport = llm_transport_factory(cfg) if llm_transport_factory is not None else None
            res = test_llm_connection(cfg, transport=transport)
            with state_lock:
                # 迟到的旧响应不能改写较新测试的状态。
                if test_generations.get(session_id) == generation:
                    verified_drafts[session_id] = _draft_fingerprint(cfg)
            return {
                'ok': True,
                'code': 'ok',
                'message': f'连接成功（{res["model"]}，耗时 {res["latency_ms"]} ms）',
                'latency_ms': res['latency_ms'],
                'final_url': res['final_url'],
                'model': res['model'],
            }
        except LLMServiceError as exc:
            return {
                'ok': False,
                'code': exc.code,
                'message': str(exc),
                'latency_ms': None,
                'final_url': f'{normalize_llm_base_url(req.base_url)}/chat/completions' if req.base_url.strip() else '',
                'model': req.model.strip() or None,
            }

    @app.put('/api/v1/model-config')
    def save_model_config(req: _ModelConfigSaveReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        if req.source == 'env':
            with state_lock:
                _save_custom(session_id, None, False, request, response)
                verified_drafts.pop(session_id, None)
                test_generations[session_id] = test_generations.get(session_id, 0) + 1
            return _sanitize_public_payload(_model_config_status(session_id))

        try:
            clean_url = validate_custom_base_url(req.base_url)
            model_name = req.model.strip()
            if not model_name:
                raise LLMServiceError('invalid_model', '请填写模型名称')
            raw_key = req.api_key.strip()
            if not raw_key:
                with state_lock:
                    existing = _custom_config(session_id)
                if existing is not None and normalize_llm_base_url(existing.base_url) == clean_url:
                    raw_key = existing.api_key
            if not raw_key:
                raise LLMServiceError('missing_api_key', '请填写 API Key')
            cfg = LLMConfig(provider='custom', base_url=clean_url, api_key=raw_key, model=model_name, timeout_s=60.0)
            fp = _draft_fingerprint(cfg)
            with state_lock:
                generation = test_generations.get(session_id, 0) + 1
                test_generations[session_id] = generation
                already_verified = verified_drafts.pop(session_id, None) == fp
            if not already_verified:
                transport = llm_transport_factory(cfg) if llm_transport_factory is not None else None
                test_llm_connection(cfg, transport=transport)
            with state_lock:
                if test_generations.get(session_id) != generation:
                    raise HTTPException(409, detail={'code': 'stale_config', 'message': '设置已改变，请重新确认'})
                _save_custom(session_id, cfg, req.remember, request, response)
        except LLMServiceError as exc:
            raise HTTPException(status_code=400, detail={'code': exc.code, 'message': str(exc)}) from exc

        return _sanitize_public_payload(_model_config_status(session_id))

    @app.get('/api/v1/workspace')
    def get_workspace(
        request: Request,
        response: Response,
        sample: str = Query(default='c15'),
        study_id: str | None = Query(default=None),
    ) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        try:
            snap_id, dataset_key, ctx, _, _ = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
            svc = _service()
            ws = svc.open_workspace(session_id, snapshot_id=snap_id, dataset_key=dataset_key, study_id=study_id)
            active_sid = ws.get('study_id')
            mc_runs = svc.list_mandatory_checks(session_id, study_id=active_sid) if active_sid else []
            ar_latest = svc.get_latest_agent_run(session_id, study_id=active_sid) if active_sid else None
            exp_sig = list(svc.get_export_signature(session_id, study_id=active_sid)) if active_sid else []
        except Exception as exc:
            raise _map_domain_error(exc) from exc

        return _sanitize_public_payload(
            {
                **_annotate_executions(ws),
                'sample': sample,
                'coverage': {
                    'years': ctx.get('years') or [],
                    'adjacent_years': ctx.get('adjacent_years') or [],
                    'company_count': len(ctx.get('companies') or []),
                    'industries_by_year': ctx.get('industries_by_year') or {},
                },
                'mandatory_checks': mc_runs,
                'latest_agent_run': ar_latest,
                'export_sig': exp_sig,
            }
        )

    @app.post('/api/v1/workspace/reset')
    def reset_workspace(req: _WorkspaceResetReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        try:
            snap_id, dataset_key, _, _, _ = _build_sample_context(_resolve_db_path(), sample=req.sample, session_id=session_id)
            svc = _service()
            svc.reset_workspace(session_id, dataset_key=dataset_key)
            ws = svc.open_workspace(session_id, snapshot_id=snap_id, dataset_key=dataset_key)
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        return _sanitize_public_payload(
            {**_annotate_executions(ws), 'sample': req.sample, 'mandatory_checks': [], 'latest_agent_run': None, 'export_sig': []}
        )

    # ---------------- 统一提问记录 ----------------
    def _qlog_submit(session_id: str, **kw: Any) -> str | None:
        try:
            return question_log.submit(_resolve_db_path(), session_id, **kw)
        except Exception:  # noqa: BLE001 —— 记录失败不影响提问本身
            diag.event('question_log_failed', error_type='submit', sample=kw.get('sample'))
            return None

    def _qlog_update(qid: str | None, **kw: Any) -> None:
        try:
            question_log.update(_resolve_db_path(), qid, **kw)
        except Exception:  # noqa: BLE001
            diag.event('question_log_failed', error_type='update')

    def _qlog_find(session_id: str, **link: str) -> str | None:
        try:
            return question_log.find(_resolve_db_path(), session_id, **link)
        except Exception:  # noqa: BLE001
            diag.event('question_log_failed', error_type='find')
            return None

    def _err_text(err: Exception) -> str:
        d = getattr(err, 'detail', None)
        return (d.get('message') if isinstance(d, dict) else str(d or err))[:500]

    def _advice_for(question: str, sample: str) -> dict[str, Any] | None:
        from .scope_advice import scope_advice

        try:
            return scope_advice(question, sample, titles={x['key']: x['title'] for x in _all_samples()})
        except Exception:  # noqa: BLE001 —— 建议只是辅助，出错时不影响主流程
            return None

    def _with_running_projects(session_id: str, data: dict, *, detail: bool = False) -> dict:
        run_ids = progress.running_ids(session_id)
        if not run_ids:
            return data
        running = _directory().projects_with_runs(session_id, run_ids)
        projects = [data['project']] if detail else data['items']
        for project in projects:
            if project['project_id'] in running:
                project['running'] = True
        return data

    @app.get('/api/v1/research-projects')
    def research_projects(request: Request, response: Response, q: str = '', archived: bool = False,
                          limit: int = Query(default=30, ge=1, le=100), offset: int = Query(default=0, ge=0)) -> dict:
        session_id = _get_or_issue_session(request, response)
        if offset == 0 and not q:
            _directory().refresh_auto_titles(session_id)
        out = _directory().list(session_id, query=q, archived=archived, limit=limit, offset=offset)
        return _with_running_projects(session_id, out)

    @app.get('/api/v1/research-projects/{project_id}')
    def research_project_detail(project_id: str, request: Request, entry_id: str | None = None,
                                history_limit: int = Query(default=50, ge=1, le=100),
                                history_offset: int = Query(default=0, ge=0)) -> dict:
        try:
            session_id = _require_session(request)
            _directory().refresh_auto_titles(session_id)  # 直接打开旧研究时，页眉与目录同名
            out = _directory().get(session_id, project_id, entry_id=entry_id,
                                   history_limit=history_limit, history_offset=history_offset)
            return _with_running_projects(session_id, out, detail=True)
        except Exception as exc:
            raise _map_domain_error(exc) from exc

    @app.patch('/api/v1/research-projects/{project_id}')
    def research_project_update(project_id: str, req: _ProjectUpdateReq, request: Request) -> dict:
        try:
            directory = _directory()
            session_id = _require_session(request)
            if req.title is not None:
                return directory.rename(session_id, project_id, req.title, expected_revision=req.expected_revision)
            if req.archived is not None:
                return directory.archive(session_id, project_id, req.archived, expected_revision=req.expected_revision)
            raise ValueError('需要研究名称或归档状态')
        except Exception as exc:
            raise _map_domain_error(exc) from exc

    @app.post('/api/v1/research-projects/{project_id}/save-as')
    def research_project_save_as(project_id: str, req: _SaveAsReq, request: Request) -> dict:
        try:
            directory = _directory()
            session_id = _require_session(request)
            directory.get(session_id, project_id, entry_id=req.entry_id)
            return directory.save_as(session_id, req.entry_id)
        except Exception as exc:
            raise _map_domain_error(exc) from exc

    @app.get('/api/v1/records/{key}')
    def resolve_record(key: str, request: Request) -> dict:
        from .record_index import records
        session_id = _require_session(request)
        directory = _directory()
        rows = records(_resolve_db_path(), session_id, key=key, limit=1)
        item = rows[0] if rows else None
        if item:
            targets = [item.get('run_id'), item.get('result_id')]
            if item.get('question_id'):
                targets.append('question:' + item['question_id'])
            if any(directory.is_target_hidden(session_id, target) for target in targets if target):
                raise HTTPException(status_code=404, detail='这条记录不在当前会话中')
            entry = directory.find_entry(session_id, run_id=item.get('run_id'), result_id=item.get('result_id'),
                                         study_id=item.get('study_id'), question_id=item.get('question_id'))
        else:
            entry = directory.find_entry(session_id, run_id=key, result_id=key, study_id=key, question_id=key)
            if not entry:
                raise HTTPException(status_code=404, detail='这条记录不在当前会话中')
            detail = directory.get(session_id, entry['project_id'], entry_id=entry['entry_id'])
            item = {'question_id': entry.get('question_id'), 'created_at': entry['created_at'], 'updated_at': entry['created_at'],
                    'mode': 'research' if entry.get('run_id') else 'quick', 'engine': None,
                    'sample': detail['project'].get('sample'), 'question': entry.get('question') or '',
                    'status': entry['status'], 'detail': entry.get('summary'), 'study_id': entry.get('study_id'),
                    'result_id': entry.get('result_id'), 'run_id': entry.get('run_id'), 'operation_id': None,
                    'record_id': entry.get('question_id') or entry['entry_id'],
                    'kind': 'research' if entry.get('run_id') else 'quick'}
        return {**item, 'project_id': entry and entry['project_id'], 'entry_id': entry and entry['entry_id']}

    @app.post('/api/v1/records/{result_id}/research')
    def from_quick(result_id: str, request: Request, req: _FromQuickReq | None = None) -> dict:
        """已有快答作为已确认的研究起点。后续新增操作仍走研究确认流程。"""
        from .record_index import records
        from .ops.confirmed import read_entry
        from .dataset_reader import dataset_version
        from .export_policy import decide
        from .research import import_confirmed
        from .period_store import attach

        session = _require_session(request)
        path = _resolve_db_path()
        parent = None
        if req and req.entry_id:
            parent = _directory().entry(session, req.entry_id)
            if not parent or parent['result_id'] != result_id or parent['kind'] != 'quick' or not parent.get('study_id'):
                raise HTTPException(status_code=404, detail='这条成果不在当前研究中')
            detail = _directory().get(session, parent['project_id'], entry_id=parent['entry_id'])
            item = {k: parent.get(k) for k in ('question_id', 'study_id', 'result_id')}
            item.update(kind='quick', sample=detail['project'].get('sample'), question=parent.get('question') or '')
        else:
            rows = records(path, session, key=result_id, limit=1)
            if not rows or rows[0]['kind'] != 'quick' or rows[0]['result_id'] != result_id:
                raise HTTPException(status_code=404, detail='未找到当前会话的快答')
            item = rows[0]
        try:
            source = _service().store.get_result_record(session, result_id=result_id)
            if source['study_id'] != item['study_id']:
                raise ResearchConflict('快答来源不一致')
            sample = item['sample']
            sid, _, ctx, blob, meta = _build_sample_context(path, sample=sample, session_id=session)
            if sid != source['snapshot_id']:
                raise ResearchConflict('样本版本已经变化，请在原版本中继续研究')
            entry = read_entry(path, item['study_id'], result_id, blob, meta)
            if not entry or entry['status'] != 'replayable':
                raise ResearchConflict('旧快答缺少已核验的操作记录，请先重新确认快答')
            meta = attach(sample, blob, meta)
            eng = _engine_from(session, blob, meta, 'rule', ctx.get('unit'))
            rec = eng.new_record(item['question'], sample, 'confirm', None)
            rec['snapshot'] = {**ensure_snapshot(blob, meta), 'dataset_version': dataset_version(blob, meta),
                               'sample_title': (meta or {}).get('title') or sample}
            if decide(meta, 'zip_share')['content'] == 'minimal':
                rec['snapshot']['export_limited'] = True
            rec.update(engine='rule', source_quick={k: item[k] for k in ('question_id', 'study_id', 'result_id')})
            import_confirmed(eng, rec, entry['record'])
            _research_store().save(session, rec)
            qid = _qlog_submit(session, mode='research', question=item['question'], sample=sample, engine='rule',
                               run_id=rec['run_id'], study_id=item['study_id'], result_id=result_id)
            _qlog_update(qid, status='done')
            _index_research(session, rec, project_id=parent and parent['project_id'], parent_entry_id=parent and parent['entry_id'])
            return _research_public(rec, session)
        except Exception as exc:
            raise _research_error(exc) from exc

    @app.delete('/api/v1/questions/{question_id}')
    def questions_delete(question_id: str, request: Request) -> dict[str, Any]:
        session_id = _require_session(request)
        try:
            hidden = _directory().hide_question(session_id, question_id)
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        if not hidden:
            raise HTTPException(status_code=404, detail={'code': 'not_found', 'message': '没有这条提问记录'})
        return {'ok': True}

    @app.get('/api/v1/search')
    def search_data(request: Request, response: Response, q: str = Query(default='', max_length=80)) -> dict[str, Any]:
        """按公司或行业找数据集（侧栏“找公司”）。"""
        from .scope_advice import search

        _get_or_issue_session(request, response)
        return search(q, titles={x['key']: x['title'] for x in _all_samples()})

    @app.post('/api/v1/scope-advice')
    def scope_advice_api(req: _ScopeAdviceReq, request: Request, response: Response) -> dict[str, Any]:
        """问题超出当前数据集时给出可操作的建议（换数据集、改年份、换指标）。"""
        _get_or_issue_session(request, response)
        return _advice_for(req.question, req.sample) or {'issues': [], 'actions': []}

    @app.post('/api/v1/parse')
    def parse_question(req: _ParseReq, request: Request, response: Response) -> dict[str, Any]:
        session_id = _get_or_issue_session(request, response)
        qid = _qlog_submit(session_id, mode='quick', question=req.question, engine=req.mode, sample=req.sample,
                           study_id=req.study_id)
        base_result_id = None
        if req.study_id and req.project_id and req.parent_entry_id:
            try:
                base = _directory().get(session_id, req.project_id, entry_id=req.parent_entry_id)['selected_entry']
            except (KeyError, PermissionError) as exc:
                raise _map_domain_error(exc) from exc
            if base['study_id'] == req.study_id:
                base_result_id = base['result_id']
        try:
            snap_id, dataset_key, ctx, _, _ = _build_sample_context(_resolve_db_path(), sample=req.sample, session_id=session_id)
            svc = _service()
            backend = None
            if req.mode == 'model':
                src, cfg = _resolve_session_llm(session_id)
                if cfg is not None:
                    backend = ModelIntentBackend(_make_llm_client(cfg))
                elif src == 'custom':
                    raise LLMServiceError('missing_config', '当前会话未配置有效的自定义模型')
            parsed = svc.parse_question(
                session_id,
                snapshot_id=snap_id,
                dataset_key=dataset_key,
                context=ctx,
                question=req.question,
                mode=req.mode,
                backend=backend,
                study_id=req.study_id,
                base_result_id=base_result_id,
            )
        except Exception as exc:
            err = _map_domain_error(exc)
            _qlog_update(qid, status='failed', detail=_err_text(err))
            _directory().record(session_id, kind='quick', question=req.question, title=req.question[:40], sample=req.sample,
                                status='failed', project_id=req.project_id, parent_entry_id=req.parent_entry_id,
                                question_id=qid, study_id=req.study_id, request_id='question:' + str(qid),
                                summary='未完成，可编辑后重试')
            raise err from exc
        st, detail = question_log.quick_parse_status(parsed)
        advice = _advice_for(req.question, req.sample) if st != 'awaiting_confirmation' else None
        if advice and advice['issues']:
            st = 'out_of_scope' if st in ('needs_clarification', 'failed') else st
            detail = ' '.join(i['message'] for i in advice['issues'])
        _qlog_update(qid, status=st, detail=detail, operation_id=parsed.get('operation_id'))
        indexed = _directory().record(session_id, kind='quick', question=req.question, title=req.question[:40], sample=req.sample,
                            status=st, project_id=req.project_id, parent_entry_id=req.parent_entry_id,
                            question_id=qid, study_id=req.study_id or parsed.get('study_id'),
                            request_id='question:' + str(qid), summary=detail or '')
        return {**_sanitize_public_payload(parsed), 'question_id': qid, 'project_id': indexed['project']['project_id'],
                'entry_id': indexed['entry_id'], 'scope_advice': advice}

    @app.post('/api/v1/confirm')
    def confirm_and_execute(req: _ConfirmReq, request: Request) -> dict[str, Any]:
        session_id = _require_session(request)
        if req.study_id:
            diag.bind(study_id=req.study_id)
        try:
            snap_id, dataset_key, ctx, blob, meta = _build_sample_context(_resolve_db_path(), sample=req.sample, session_id=session_id)
            svc = _service()
            with diag.span('quick_confirm', sample=req.sample, operation='confirm_and_execute'):
                out = svc.confirm_and_execute(
                session_id,
                ops_source=(blob, meta),
                snapshot_id=snap_id,
                dataset_key=dataset_key,
                context=ctx,
                study_id=req.study_id,
                candidate_digest=req.candidate_digest,
                operation_id=req.operation_id,
                expected_revision=req.expected_revision,
            )
            active_sid = out['study_id']
            diag.bind(study_id=active_sid)
            out['export_sig'] = list(svc.get_export_signature(session_id, study_id=active_sid))
        except Exception as exc:
            err = _map_domain_error(exc)
            _qlog_update(_qlog_find(session_id, operation_id=req.operation_id), status='failed', detail=_err_text(err))
            raise err from exc
        e1 = (out.get('execution') or {}).get('e1') or {}
        question_id = _qlog_find(session_id, operation_id=req.operation_id)
        _qlog_update(question_id, status='done', detail=None,
                     study_id=out.get('study_id'), result_id=e1.get('result_id'))
        logged = question_log.list_questions(_resolve_db_path(), session_id, key=question_id, limit=1)
        question = (logged[0].get('question') if logged else '') or ''
        directory = _directory()
        project_id = req.project_id
        if not project_id and question_id:
            existing = directory.find_entry(session_id, question_id=question_id)
            project_id = existing and existing['project_id']
        from .research_directory import quick_index_metadata
        named = quick_index_metadata(out.get('execution') or {})
        indexed = directory.record(session_id, kind='quick', question=question, title=named['title'] or question[:40],
                            subtitle=named['subtitle'], sample=req.sample,
                            status='done', project_id=project_id, parent_entry_id=req.parent_entry_id,
                            question_id=question_id, study_id=out.get('study_id'), result_id=e1.get('result_id'),
                            request_id='result:' + str(e1.get('result_id')), summary=e1.get('summary_zh') or '')
        out['project_id'] = indexed['project']['project_id']
        out['entry_id'] = indexed['entry_id']
        return _sanitize_public_payload(_annotate_executions(out))

    @app.post('/api/v1/mandatory-checks')
    def run_mandatory_checks(req: _MandatoryReq, request: Request) -> dict[str, Any]:
        session_id = _require_session(request)
        try:
            snap_id, dataset_key, ctx, _, _ = _build_sample_context(_resolve_db_path(), sample=req.sample, session_id=session_id)
            svc = _service()
            run = svc.run_mandatory_checks(
                session_id,
                study_id=req.study_id,
                snapshot_id=snap_id,
                dataset_key=dataset_key,
                context=ctx,
                target_result_id=req.target_result_id,
            )
            mc_list = svc.list_mandatory_checks(session_id, study_id=req.study_id)
            exp_sig = list(svc.get_export_signature(session_id, study_id=req.study_id))
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        return _sanitize_public_payload({'run': run, 'mandatory_checks': mc_list, 'export_sig': exp_sig})

    @app.api_route('/api/v1/agent/{operation}', methods=['GET', 'POST'], include_in_schema=False)
    def retired_agent(operation: str) -> None:
        raise HTTPException(status_code=404, detail={'code': 'not_found', 'message': '旧研究助手已退役，请使用继续深入'})

    @app.post('/api/v1/export')
    def export_study(req: _ExportReq, request: Request) -> dict[str, Any]:
        session_id = _require_session(request)
        try:
            _, _, _, blob, meta = _build_sample_context(_resolve_db_path(), sample=req.sample, session_id=session_id)
            svc = _service()
            bundle = svc.export_study(session_id, study_id=req.study_id, raw_csv_blob=blob, raw_metadata=meta)
        except Exception as exc:
            raise _map_domain_error(exc) from exc

        manifest = bundle.get('manifest') or {}
        data_pkg = manifest.get('data_packaging') or {}
        prov = bundle.get('provenance') or {}
        return _sanitize_public_payload(
            {
                'study_id': req.study_id,
                'snapshot_id': bundle.get('snapshot_id'),
                'export_sig': list(bundle.get('export_sig') or ()),
                'report_md': bundle.get('report_md'),
                'shareable': bool(data_pkg.get('shareable')),
                **({'replay_status': 'missing_inputs', 'denied_sources': data_pkg.get('denied_sources') or []}
                   if data_pkg.get('replay_status') == 'missing_inputs' else {}),
                'provenance_company_count': len(prov.get('companies') or {}),
                'mandatory_checks_version': manifest.get('mandatory_checks_version'),
                'download_zip_url': f'/api/v1/studies/{req.study_id}/export.zip?sample={req.sample}',
                'download_md_url': f'/api/v1/studies/{req.study_id}/report.md?sample={req.sample}',
            }
        )

    @app.get('/api/v1/studies/{study_id}/evidence/{result_id}')
    def study_evidence(study_id: str, result_id: str, request: Request, sample: str = Query(default='c15')) -> dict[str, Any]:
        """G2-7：快速回答的计算依据，与深入研究同一个证据接口（按编译后的操作程序生成）。"""
        from .ops.quick_record import quick_evidence

        session_id = _require_session(request)
        try:
            res = _service().store.get_result_record(session_id, result_id=result_id)
            if res.get('study_id') != study_id:
                raise KeyError(f'结果 {result_id} 不属于研究 {study_id}')
            _, _, ctx, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
            cur = str((meta or {}).get('currency') or (meta or {}).get('unit') or '').upper()
            from .ops.confirmed import read_entry
            entry = read_entry(_resolve_db_path(), study_id, result_id, blob, meta)
            return quick_evidence(res['params'], (res.get('assumptions') or {}).get('exclude_codes'), res['summary'],
                                  blob, meta, template=ctx.get('statement_template') or 'general',
                                  entry=entry, currency=normalize_currency(cur), snapshot_id=res.get('snapshot_id'))
        except Exception as exc:
            raise _map_domain_error(exc) from exc

    @app.get('/api/v1/studies/{study_id}/answer/{result_id}')
    def study_answer(study_id: str, result_id: str, request: Request, sample: str = Query(default='c15')) -> dict[str, Any]:
        """G2-13 A5：快速回答的一句话回答与内容块，按编译后的操作程序结果生成并逐条核对（与导出包 ops.json 同源）。"""
        from . import semantics as _sem
        from .ops import Panel as _Panel
        from .ops.quick_record import answer_lead, build_entry, currency_of, lead_adds_to_page, quick_answer

        session_id = _require_session(request)
        try:
            res = _service().store.get_result_record(session_id, result_id=result_id)
            if res.get('study_id') != study_id:
                raise KeyError(f'结果 {result_id} 不属于研究 {study_id}')
            _, _, ctx, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
            panel = _Panel.from_blob(blob, meta)
            from .ops.confirmed import read_entry
            entry = read_entry(_resolve_db_path(), study_id, result_id, blob, meta) or build_entry(res['params'], (res.get('assumptions') or {}).get('exclude_codes'), res['summary'], panel,
                                _sem.normalize_template((meta or {}).get('statement_template') or ctx.get('statement_template')))
            ans = quick_answer(entry, panel, currency_of(meta))
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        return {'status': entry['status'], 'reason': entry.get('reason'), 'lead': answer_lead(ans), 'answer': ans,
                'adds_to_page': lead_adds_to_page(ans, entry)}

    @app.get('/api/v1/studies/{study_id}/export.zip')
    def download_export_zip(study_id: str, request: Request, sample: str = Query(default='c15')) -> Response:
        session_id = _require_session(request)
        try:
            _, _, _, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
            with diag.span('quick_export', study_id=study_id, sample=sample):
                bundle = _service().export_study(session_id, study_id=study_id, raw_csv_blob=blob, raw_metadata=meta)
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        diag.event('quick_export_done', study_id=study_id, sample=sample, zip_bytes=len(bundle['zip_bytes']))
        return Response(
            content=bundle['zip_bytes'],
            media_type='application/zip',
            headers={'Content-Disposition': f'attachment; filename="bundle_{study_id}.zip"'},
        )

    @app.get('/api/v1/studies/{study_id}/report.md')
    def download_report_md(study_id: str, request: Request, sample: str = Query(default='c15')) -> Response:
        session_id = _require_session(request)
        try:
            _, _, _, blob, meta = _build_sample_context(_resolve_db_path(), sample=sample, session_id=session_id)
            bundle = _service().export_study(session_id, study_id=study_id, raw_csv_blob=blob, raw_metadata=meta)
        except Exception as exc:
            raise _map_domain_error(exc) from exc
        return Response(
            content=bundle['report_md'],
            media_type='text/markdown; charset=utf-8',
            headers={'Content-Disposition': f'attachment; filename="report_{study_id}.md"'},
        )

    dist_dir = ROOT / 'frontend' / 'dist'
    if dist_dir.is_dir():
        assets_dir = dist_dir / 'assets'
        if assets_dir.is_dir():
            app.mount('/assets', StaticFiles(directory=str(assets_dir)), name='frontend-assets')

        @app.get('/{full_path:path}', include_in_schema=False)
        def serve_spa(full_path: str) -> Response:
            if full_path.startswith('api/'):
                return JSONResponse({'detail': {'code': 'not_found', 'message': '接口不存在'}}, status_code=404)
            dist_root = dist_dir.resolve()
            target = (dist_root / full_path).resolve()
            if full_path and target.is_relative_to(dist_root) and target.is_file():
                return FileResponse(target)
            return FileResponse(dist_root / 'index.html', headers={'Cache-Control': 'no-cache'})  # 升级后立即用新界面

    return app


app = create_app(preload_samples=True)
