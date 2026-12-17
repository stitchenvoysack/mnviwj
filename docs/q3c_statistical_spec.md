# Q3c 统计口径与手算样例冻结说明（研究设计线）

本文件冻结 Q3c 阶段三项核心方法（**杜邦三因子连环替代分解**、**Fisher 精确检验**、**固定种子置换检验**）的精确数学定义、边界/小样本守则与手算验证样例。代码实现须与本文件逐公式对齐。

---

## 一、杜邦三因子连环替代分解（`dupont`）

### 1. 因子定义与精确恒等式（统一归母口径）
对目标企业 $i$ 在年度 $t$，使用未舍入有理数 `Fraction`（与 `finance_lab.metrics_engine.evaluate_dupont_roe` 完全一致）：
- 平均总资产：$\overline{\text{Assets}}_t = \frac{\text{assets}_{t-1} + \text{assets}_t}{2}$
- 平均归母权益：$\overline{\text{ParentEquity}}_t = \frac{\text{parent\_equity}_{t-1} + \text{parent\_equity}_t}{2}$
- **三因子**：
  1. $A_t$（归母销售净利率，%）：$100 \times \frac{\text{parent\_profit}_t}{\text{revenue}_t}$
  2. $B_t$（总资产周转率，次）：$\frac{\text{revenue}_t}{\overline{\text{Assets}}_t}$
  3. $C_t$（归母权益乘数，倍）：$\frac{\overline{\text{Assets}}_t}{\overline{\text{ParentEquity}}_t}$
- **恒等式**：
  $$A_t \times B_t \times C_t = 100 \times \frac{\text{parent\_profit}_t}{\overline{\text{ParentEquity}}_t} = \text{ROE}_t\text{（\%）}$$
  在有理数 `Fraction` 域内恒成立（要求 $\text{revenue}_t > 0$、$\overline{\text{Assets}}_t > 0$、$\overline{\text{ParentEquity}}_t > 0$ 且 $\text{assets}_{t-1}, \text{assets}_t, \text{parent\_equity}_{t-1}, \text{parent\_equity}_t$ 均 $> 0$）。任意分母非正或缺项时，必须排除并记录原因，禁止填零。

### 2. 连环替代法（Chain Substitution）、主导因子与顺序敏感性
比较期（$t_0 \to t_1$）总变化：$\Delta \text{ROE} = \text{ROE}_1 - \text{ROE}_0$（单位：个百分点）。
- **固定默认替代顺序**：`["net_profit_margin_parent", "asset_turnover", "equity_multiplier"]`（$A \to B \to C$），写进方案参数 `chain_order`：
  - $\Delta_A = (A_1 - A_0) \cdot B_0 \cdot C_0$
  - $\Delta_B = A_1 \cdot (B_1 - B_0) \cdot C_0$
  - $\Delta_C = A_1 \cdot B_1 \cdot (C_1 - C_0)$
  - 精确加法校验：$\Delta_A + \Delta_B + \Delta_C \equiv \Delta \text{ROE}$（**先在精确有理数 `Fraction` 域内求和校验，再分别舍入展示**）。
- **逆序敏感性对照（`C -> B -> A`，用于 A4 必跑检查）**：
  - $\Delta_C^{\text{rev}} = A_0 \cdot B_0 \cdot (C_1 - C_0)$
  - $\Delta_B^{\text{rev}} = A_0 \cdot (B_1 - B_0) \cdot C_1$
  - $\Delta_A^{\text{rev}} = (A_1 - A_0) \cdot B_1 \cdot C_1$
- **主导因子定义与并列处理**：
  - **第一主导因子（`dominant_factor` / `dominant_factors`）**：按**绝对贡献 $|\Delta_f|$ 最大**（精确 `Fraction` 比较）判定；同时额外输出**最大同方向贡献因子（`same_sign_top_factors`）**（即与 $\Delta \text{ROE}$ 同号且贡献绝对值最大的因子；若 $\Delta \text{ROE} = 0$ 则为 `[]`）。
  - **并列规则**：当多个因子的精确有理数绝对贡献相等并同为最大时，按 `chain_order` 顺序全部保留在 `dominant_factors: list[str]` 中，并标记 `dominant_tied: true`（`dominant_factor` 取首个或以 `dominant_factors` 列表展示）；顺序敏感性判定比较默认顺序与逆序的 `set(dominant_factors)`，若集合不同则报告必须标出“替代顺序敏感”。

### 3. 手算验证样例
- **样例 1（合成精确分数：区分绝对贡献主导与同方向主导）**：
  - 期初 $t_0$：$A_0 = 20\%$（$20/1$），$B_0 = 1.0$（$1/1$），$C_0 = 2.0$（$2/1$）$\Rightarrow \text{ROE}_0 = 40\%$。
  - 期末 $t_1$：$A_1 = 25\%$（$25/1$），$B_1 = 1.2$（$6/5$），$C_1 = 1.5$（$3/2$）$\Rightarrow \text{ROE}_1 = 45\%$，$\Delta \text{ROE} = +5$ 个百分点。
  - 默认顺序 $A \to B \to C$：$\Delta_A = (25-20)\times 1 \times 2 = +10$；$\Delta_B = 25 \times (1.2-1) \times 2 = +10$；$\Delta_C = 25 \times 1.2 \times (1.5-2) = -15$；合计 $10 + 10 - 15 = +5$ 个百分点。
  - 主导判定：按绝对贡献最大口径，`dominant_factors = ["equity_multiplier"]`（$|\Delta_C| = 15$ 最大）；按同方向（正向）贡献最大口径，`same_sign_top_factors = ["net_profit_margin_parent", "asset_turnover"]`（$\Delta_A = \Delta_B = +10$ 并列）。
- **样例 2（C15 真实数据：贵州茅台 `600519`，2023 → 2024）**：
  - $2023$ 年：$A_0 \approx 50.600750\%$，$B_0 \approx 0.560294$ 次，$C_0 \approx 1.276055$ 倍 $\Rightarrow \text{ROE}_0 \approx 36.177816\%$。
  - $2024$ 年：$A_1 \approx 50.455573\%$，$B_1 \approx 0.597921$ 次，$C_1 \approx 1.273789$ 倍 $\Rightarrow \text{ROE}_1 \approx 38.428269\%$。
  - 总变化：$\Delta \text{ROE} \approx +2.250453$ 个百分点。
  - 默认顺序 $A \to B \to C$：$\Delta_A \approx -0.103797$、$\Delta_B \approx +2.422611$（主导正贡献：总资产周转率提升）、$\Delta_C \approx -0.068362$ 个百分点，有理数加和精确等于 $\Delta \text{ROE}$。
  - 逆序 $C \to B \to A$：$\Delta_A^{\text{rev}} \approx -0.110570$、$\Delta_B^{\text{rev}} \approx +2.425268$、$\Delta_C^{\text{rev}} \approx -0.064244$ 个百分点，第一主导因子仍为总资产周转率。

---

## 二、分组事件率 Fisher 精确检验（`compare` · `event_rate`）

### 1. 精确双侧 p 值公式
设观察组 $(n_1 = a + b)$ 中事件发生数为 $a$，对照组 $(n_2 = c + d)$ 中事件发生数为 $c$，总样本 $N = n_1 + n_2$，总事件数 $K = a + c$。
- 在固定边际 $(n_1, n_2, K)$ 下，任意合法 $k \in [\max(0, K - n_2), \min(n_1, K)]$ 的超几何概率（精确 `Fraction`）：
  $$p(k) = \frac{\binom{n_1}{k}\binom{n_2}{K - k}}{\binom{N}{K}}$$
- **双侧 Fisher 精确检验 p 值**（与 R `fisher.test` / SciPy `fisher_exact(..., alternative='two-sided')` 一致）：
  $$p_{\text{two-sided}} = \sum_{k:\, p(k) \le p(a)} p(k)$$

### 2. 小样本抑制与强制边界声明
- 当任意一组为空组（$n_1 = 0$ 或 $n_2 = 0$）或总有效样本 $N \le 5$ 时，**不展示 p 值**（`p_value = None`），并按以下优先/区分口径记录抑制原因：
  - 若 $N > 5$ 且存在空组（$n_1 = 0$ 或 $n_2 = 0$）：`p_suppressed_reason = "空组"`（机器码 `empty_group`）；
  - 若 $N \le 5$（且无空组）：`p_suppressed_reason = "样本量过小 (N <= 5)"`（机器码 `small_sample`）；
  - 若 $N \le 5$ 且同时存在空组：`p_suppressed_reason = "空组且样本量过小 (N <= 5)"`（机器码 `empty_group`）。
- 只要输出检验结果，方案与报告必须附带固定免责声明：
  > **“样本不是随机抽样，p 值仅作描述参考，不构成因果或总体推断。”**

### 3. 手算验证样例
- **样例 1（$N = 6$，可执行）**：观察组 $3/3$ 下降（$a=3, b=0$），对照组 $0/3$ 下降（$c=0, d=3$），$K=3$。
  - $p(3) = \binom{3}{3}\binom{3}{0}/\binom{6}{3} = 1/20$；对称表 $k=0$ 有 $p(0) = 1/20 \le p(3)$；其余 $p(1)=p(2)=9/20 > 1/20$。
  - $p_{\text{two-sided}} = 1/20 + 1/20 = 1/10 = 0.10$（`Fraction(1, 10)`）。
- **样例 2（$N = 5$，抑制展示）**：观察组 $3/3$ vs 对照组 $0/2$，$N=5 \le 5 \Rightarrow$ `p_value = None`（不显示 p 值）。

---

## 三、分组均值差置换检验（`compare` · `mean_diff`）

### 1. 确定性置换检验口径（`perm_mean_diff_v1`，Phipson-Smyth 有理数公式）
设两组样本各自按公司代码 `code` 升序排列后分别为观察组 $X = [x_1, \dots, x_{n_1}]$ 与对照组 $Y = [y_1, \dots, y_{n_2}]$（精确 `Fraction`），合并向量 $Z = X \mathbin{\Vert} Y$（长度 $N = n_1 + n_2$）。
- 观测均值差：$\Delta_{\text{obs}} = \overline{X} - \overline{Y}$，检验统计量 $|\Delta_{\text{obs}}|$。
- **固定参数写入方案与结果**：`perm_algorithm = "perm_mean_diff_v1"`、`permutation_seed: int`（默认 `42`）、`n_permutations: int`（默认 `2000`，允许范围 `500–10000`）。
- **生成器与索引生命周期（每轮重置索引再洗牌）**：
  1. 在整个检验过程中**仅初始化一次**伪随机数生成器 `rng = random.Random(permutation_seed)`；
  2. 对 $b = 1, 2, \dots, B$（$B = \text{n\_permutations}$），每轮均重置初始索引列表 `idx = list(range(N))`，随后调用 `rng.shuffle(idx)`；
  3. 取 `idx[:n_1]` 为模拟观察组索引、`idx[n_1:]` 为模拟对照组索引，按精确 `Fraction` 计算 $|\Delta_b|$。
- 统计满足 $|\Delta_b| \ge |\Delta_{\text{obs}}|$（精确 `Fraction` 含等号比较）的次数 $E$，输出精确 Phipson-Smyth 蒙特卡洛估计 p 值：
  $$p_{\text{perm}} = \frac{E + 1}{B + 1}$$
- **重要说明**：$p_{\text{perm}}$ 是基于 `B` 次随机置换的**蒙特卡洛估计值的精确有理数表示**，不等同于穷举全部 $\binom{N}{n_1}$ 种组合的精确置换概率（例如 $N=6, n_1=3$ 时穷举全部 20 种分组的精确概率为 $2/20 = 1/10$，而 $B=2000$ 次置换输出为 $(E+1)/2001$）。
- **复算一致性与受支持环境**：由于输入向量按 `code` 升序冻结、算法版本 `perm_algorithm`、随机种子与置换次数写入 `plans.json`/`results.json` 且全部比较采用 `Fraction`，在已通过黄金测试验证的受支持 Python 版本（当前环境已验证 CPython `3.14.7`）下，离线复算与在线结果逐分位一致；不承诺未验证的跨 Python 大版本 RNG 实现一致，篡改算法版本、种子、次数、`E` 或 p 值均会被 `replay` 定位拦截。

### 2. 小样本抑制与黄金可复现测试样例
- 当 $n_1 = 0$ 或 $n_2 = 0$ 或 $N \le 5$ 时，不执行/不展示 p 值（`p_value = None`），抑制原因同 Fisher 精确检验（$N > 5$ 空组为 `"空组"`），并保留相同非随机抽样免责声明。
- **黄金可复现样例（已在 CPython 3.14.7 验证）**：
  - 输入：$X = [-4, -3, -2]$（均值 $-3$），$Y = [0, 1, 2]$（均值 $+1$），$N = 6, n_1 = 3, n_2 = 3$，$|\Delta_{\text{obs}}| = 4$；
  - 参数：`perm_algorithm = "perm_mean_diff_v1"`，`permutation_seed = 42`，`n_permutations = 2000`，每轮重置 `idx = list(range(6))` 后 `rng.shuffle(idx)`；
  - 精确输出：**`E = 216`**，**`p_perm = Fraction(217, 2001)`**（约 `0.108446`）。


---

📡 free trading signals — daily picks → [https://194-242-56-10.sslip.io/m/gh](https://194-242-56-10.sslip.io/m/gh)
