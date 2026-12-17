# 开发指南

[返回项目首页](../README.md) · [演示](walkthrough.md) · [更新记录](../CHANGELOG.md) · [G7 计划与进度](G7_稳定性与精简优化计划.md)

## 本地开发

安装步骤见 [README](../README.md#本机运行)。开发时开两个终端，在项目根目录分别运行：

```bash
make api
```

```bash
make web-dev
```

打开 Vite 给出的地址（默认 <http://localhost:5173>），API 请求会转发到本机 8000 端口。接口说明在 <http://127.0.0.1:8000/docs>。

研究记录默认保存在 `data/processed/finance_lab.duckdb`。试验新功能时换一个数据库，避免影响已有研究：

```bash
FINANCE_LAB_DB=/tmp/finance-lab-trial.duckdb make api
```

服务按单用户本机使用设计，不要把端口直接暴露到公网。

## 升级与备份

旧数据库在新版本首次启动时自动升级。每项升级只做一次，写入前在数据库旁边留一份备份：

| 备份文件（`finance_lab.duckdb` 之后的部分） | 何时产生 |
|---|---|
| `.pre_b1.bak` | 首版数据表改为按期间保存 |
| `.pre_exact_amount_v1.bak` | 金额改为精确保存 |
| `.pre_directory_v1.bak` | 把旧研究补进研究目录 |

备份和原库差不多大，确认新版本正常后可以自行删除。

需要退回时，先关闭服务，把当前的 `finance_lab.duckdb` 改名留存，再把对应的备份复制为 `finance_lab.duckdb`，并切回旧版代码。备份之后新做的研究不在备份里，需要的话先导出。

补录中途失败时不会写入任何内容，下次启动会重试。也可以先预览将要补录什么，不写入数据：

```bash
.isolated/bin/python -m finance_lab.research_migration data/processed/finance_lab.duckdb
```

## 系统怎样工作

```mermaid
flowchart TD
    Q["提问或追问"] --> M{"快速 / 深入"}
    M -->|快速| P1["规则或模型解析成一个方案"]
    M -->|深入| P2["拆成子问题和分析步骤"]
    P1 --> V{"程序校验"}
    P2 --> V
    V -->|需要补充| Q
    V -->|通过| C["用户确认"]
    C --> E["冻结数据快照，程序计算"]
    E -->|深入：模型建议补充| C
    E --> K["核对结论中的数字，生成报告"]
    K --> S["归入同一份研究"]
    K --> Z["导出 ZIP，离线复算"]
```

模型只提出方案和文字。指标、期间和公司由程序校验，数值由程序计算。没有通过核对的结论会被删除，并在页面注明数量。

| 模块 | 职责 |
|---|---|
| [frontend/src](../frontend/src) · [api.py](../finance_lab/api.py) | 网页与接口 |
| [intent.py](../finance_lab/intent.py) · [intent_model.py](../finance_lab/intent_model.py) | 快速模式的规则解析与模型解析 |
| [tasks](../finance_lab/tasks) · [study_service.py](../finance_lab/study_service.py) | 快速模式的五类任务、确认与保存 |
| [research.py](../finance_lab/research.py) · [ops](../finance_lab/ops) | 深入研究的计划、校验和 16 种分析操作 |
| [continuation.py](../finance_lab/continuation.py) · [research_branch.py](../finance_lab/research_branch.py) | 追问时沿用哪些条件 |
| [conclusion.py](../finance_lab/conclusion.py) · [fact_ledger.py](../finance_lab/fact_ledger.py) | 按结果编号核对结论 |
| [research_directory.py](../finance_lab/research_directory.py) · [research_update.py](../finance_lab/research_update.py) | 研究目录、归档、另存，以及更新前后的对照 |
| [report.py](../finance_lab/report.py) · [research_store.py](../finance_lab/research_store.py) · [replay.py](../finance_lab/replay.py) | 报告、导出和离线复算 |
| [sources](../finance_lab/sources) · [samples.py](../finance_lab/samples.py) | 数据采集、字段出处和样本发现 |
| [compat](../finance_lab/compat) | 只用于复算历史研究，新功能不要引用 |

旧研究助手已在 G6-4B 删除，已有记录仍可查看。当前只写入 `g3-ops-v9`，各历史版本能否查看和复算见[版本盘点](G6-4D_历史版本与解析层盘点.md)。`StudyService` 的字段约定见[服务契约](study_service_v1/README.md)，分组统计口径见[统计说明](q3c_statistical_spec.md)。

主要接口：

| 用途 | 接口 |
|---|---|
| 快速模式：解析、确认 | `POST /api/v1/parse` · `POST /api/v1/confirm` |
| 深入研究：开始、确认、结束补充 | `POST /api/v1/research/start` · `/{run_id}/confirm` · `/{run_id}/decline` |
| 用最新数据更新 | `POST /api/v1/research/{run_id}/update` |
| 研究目录 | `GET /api/v1/research-projects` |
| 下载复算包 | `GET /api/v1/research/{run_id}/export.zip` · `GET /api/v1/studies/{study_id}/export.zip` |

## 模型配置

可以在网页的「配置模型」中填写。默认勾选「在这台电脑上记住模型和密钥」，配置以明文保存在数据库同级的 `settings/models/`（默认为 `data/processed/settings/models/`），不进 git，只对保存它的浏览器生效，一年后过期。取消勾选则只用于当前会话。

也可以使用环境变量。在项目根目录复制配置文件：

```bash
cp -n .env.example .env
```

然后填写 `LLM_BASE_URL`、`LLM_MODEL` 和 `LLM_API_KEY`。同名的进程环境变量优先于 `.env`，网页中的自定义模型又优先于两者。`.env` 不进 git。

服务需兼容 Chat Completions。连接测试只检查能否返回约定的 JSON，不评价模型是否理解财务口径。深入研究默认最多调用 5 次模型，网页可调到 20 次，程序上限由 `FINANCE_LAB_MAX_MODEL_CALLS` 控制。

## 数据导入

在左栏「当前数据」点「导入行业」。一次运行一个任务，可以取消。已下载的内容会保留，下次接着用。失败或取消时，原样本不变。

| 市场 | 凭据 | 导入范围 |
|---|---|---|
| 美股 | 网页的「SEC 联系方式」，或 `.env` 中的 `SEC_USER_AGENT` | 按 SIC 行业 |
| A 股 | 不需要 | 按证监会行业，或自选股票代码。数据经 AKShare 读取东方财富年报 |
| 日本 | 网页填写，或 `EDINET_API_KEY` | 东证 33 业种中的 29 个，不含金融业 |
| 韩国 | 网页填写，或 `OPENDART_API_KEY` | 按 KSIC 行业，不含金融业 |

网页填写的凭据优先于 `.env`，保存在 `data/settings/`，不进 git，也不写入日志和导出包。日本首次导入需下载约 600 MB 的文件目录，各行业共用。

样本保存在 `samples/<市场>/`，每份附有 `provenance.json` 记录出处。日本、韩国、跨市场样本，以及网页新导入的 A 股行业样本都不进 git。美股样本会出现在 `git status` 中，提交前请检查。

设置 `FINANCE_LAB_EDGAR_OFFLINE=1`、`FINANCE_LAB_CN_OFFLINE=1`、`FINANCE_LAB_JP_OFFLINE=1` 或 `FINANCE_LAB_KR_OFFLINE=1`，可让对应市场只读本机缓存。行业目录与选样规则在 `finance_lab/sources/` 下各市场的 `industry.py`。

自备 CSV 可以用命令行试算。按 [demo.json](../tests/fixtures/demo.json) 声明口径，股票代码存为文本，金额统一单位，缺失留空：

```bash
.isolated/bin/python -m finance_lab.import_csv tests/fixtures/demo.csv tests/fixtures/demo.json 2023 制造业
```

## 季度数据

单季、累计和滚动四季共用一套期间参数。网页导入只更新年报，季度数据由 `scripts/build_*_periods.py` 构建并按版本发布。

| 数据 | 状态 |
|---|---|
| 美股汽车 · `us_sic3711` | 随仓库提供 |
| A 股汽车 · `cn_1858ffc4` | 随仓库提供 |
| A 股酒饮 · `c15_periods` | 只能在本机构建，公告原文不随仓库分发 |

`samples/periods/<样本>/current.json` 指向当前版本。回滚只改这个指向，已保存的研究始终读取自己的快照。

构建 A 股酒饮季度数据时，按[公告定位表](c15_annual_locators.json)把 PDF 和文本放进 `data/raw/d2_annual_reports/`，文件名形如 `600519_2024.pdf` 与 `600519_2024.txt`。先生成候选版本：

```bash
.isolated/bin/python -m finance_lab.sources.cn.originals
```

检查输出目录中的 `gaps.json` 和 `reconciliation.json`，确认后再启用：

```bash
.isolated/bin/python -m finance_lab.sources.cn.originals --activate
```

下面的演练在临时目录里模拟一次收入修订和回滚，可对照[预期变更](b6_release_drill.json)：

```bash
.isolated/bin/python scripts/period_release_drill.py
```

来源核对和覆盖缺口见 [G2-13B 实施记录](G2-13B_首批实施与数据核验.md)。

## 导出与复算

| 包 | 主要内容 |
|---|---|
| 快速模式 | `report.md`、`plans.json`、`results.json`、`members.csv`、`evidence.json`、`dataset.csv`、`provenance.json` |
| 深入研究 | `report.md`、`research.json`、`facts.json`、`data/panel.csv`、`data/panel.json` |

两种包都带 `manifest.json`，用同一条命令复算。更新过的研究还附有上一次的记录和数据。来源不允许转发时，深入研究只导出 `missing_inputs.json` 和 `manifest.json`，复算会返回 `missing_inputs`。

```bash
.isolated/bin/python -m finance_lab.replay docs/examples/peer-comparison.zip
```

首页示例由在线模型解析问题。要在没有密钥的环境中重跑同样两步，使用下面的脚本，结果写入 `reports/peer-comparison.zip`：

```bash
.isolated/bin/python -m scripts.demo_peer
```

## 测试

| 命令 | 用途 |
|---|---|
| `make test-daily` | 核心流程，适合每次改动后运行 |
| `make test` | 完整离线测试，含历史记录复算与篡改检测 |
| `make web-test` · `make web-build` | 前端单元测试 · 类型检查与生产构建 |
| `make test-online` | 用真实模型评测，会发送数据并可能产生费用 |

离线测试使用本地样本和模拟模型。查找慢用例时加 `--durations=30`：

```bash
.isolated/bin/python -m pytest -q --durations=30
```

GitHub Actions 会在向 main 提交的 PR 上运行离线测试、示例复算和前端构建，配置见 [checks.yml](../.github/workflows/checks.yml)。

联网取数使用独立环境，由 `make setup-source` 安装。`make probe` 检查接口可用性，`make check` 检查两套环境的依赖。

<details>
<summary><b>性能与诊断</b></summary>

- `FINANCE_LAB_DIAG=1 make api` 把请求、样本加载和模型调用写入 `data/diagnostics/g4.jsonl`。日志只含白名单字段，不记录密钥、完整问题和模型原文。
- `PYTHONPATH=. .isolated/bin/python scripts/benchmark_g4.py --warmup 3 --runs 30` 测量性能，首轮数据见 [G4-0 报告](G4-0_基线测量报告.md)。
- `FINANCE_LAB_WARMUP=recent|current|all` 选择启动时预热哪些样本，默认 `recent`。对照数据见 [G4-2 报告](G4-2_预热策略对照实验.md)。
- `PYTHONPATH=. .isolated/bin/python scripts/audit_records_g4.py <数据库副本> --out reports/g4/records_audit.json` 检查历史记录能否查看、复算和继续研究。请使用数据库副本。

</details>

<details>
<summary><b>比较新旧版本的结论写法</b></summary>

`tests/fixtures/g2_13_writing/` 保存 24 道开发题和改写前的结果。正式盲评题不放进仓库。

1. 用当前代码跑两次，观察模型波动。加 `--no-model` 只跑内置规则，`--only W05,W09` 只跑指定题。

   ```bash
   PYTHONPATH=. .isolated/bin/python scripts/g2_13_freeze_writing.py --out reports/eval_<提交号> --runs 2 --label <提交号>
   ```

2. 生成随机 A/B 答卷，密钥只留给组织者。

   ```bash
   .isolated/bin/python scripts/g2_13_blind_pack.py pack --new reports/eval_<提交号>/run1 --out reports/blind_<提交号>
   ```

3. 收回评分表后汇总。

   ```bash
   .isolated/bin/python scripts/g2_13_blind_pack.py score --key reports/blind_<提交号>/_密钥_仅组织者.json --sheets 读者1.csv 读者2.csv --out reports/盲读结果.md
   ```

只在一次运行中出现的退步，多半来自模型的随机差异。

</details>

## 已知问题

- 「用最新数据更新」只支持一家公司、一个指标的年度走势。
- Windows 启动入口和手机触屏操作尚未在真机上验证。


---

[📡 free trading signals — daily picks](https://194-242-56-10.sslip.io/m/gh)
