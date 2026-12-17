// 📡 free trading signals — daily picks: https://194-242-56-10.sslip.io/m/gh
/**
 * 首页深入研究示例：严格按用户当前选择的解析方式生成问法与引擎（G2-06）。
 * 规则模式下只生成规则通道能处理的问法，并且只会以 engine='rule' 提交，不会触发外部模型调用。
 */
export function researchExamplePlan(
  mode: 'rule' | 'model',
  modelConfigured: boolean,
  companyNames: string[],
  lastYear: number | undefined,
  template: string = 'general',
): { questions: string[]; engine: 'auto' | 'rule'; note: string | null } {
  const short = (n: string) => n.replace(/（.*$/, '');
  const [a, b] = companyNames.slice(0, 2).map(short);
  if (!a || !lastYear) return { questions: [], engine: mode === 'model' && modelConfigured ? 'auto' : 'rule', note: null };
  if (mode === 'model' && modelConfigured) {
    return {
      questions: [`${a}这几年的赚钱能力是变好还是变差了？在同行里处于什么位置？`, ...(b ? [`${a}和${b}谁的盈利更稳、现金流更好？`] : [])],
      engine: 'auto',
      note: '将由模型规划研究：问题、数据集概况与计算结果摘要会发送给模型服务，可能产生费用。',
    };
  }
  return {
    // G2-3：规则通道支持多公司对比与三个研究专题
    // 银行不适用“利润收回现金”与毛利率，改用 ROE 相关问法
    questions:
      template === 'bank'
        ? [`${a}比同行强在哪里，能持续吗`, `${a}${lastYear}年ROE变化靠什么`, ...(b ? [`${a}和${b}${lastYear}年谁的ROE更高`] : [])]
        : [
            `${a}利润增长，钱收回来了吗`,
            `${a}比同行强在哪里，能持续吗`,
            ...(b ? [`${a}和${b}${lastYear}年谁的毛利率更高`] : [`${a}${lastYear}年ROE变化靠什么`]),
          ],
    engine: 'rule',
    note: modelConfigured ? '当前用内置规则理解问题（不调用模型）。把“理解问题用”切到“AI 模型”可使用更开放的问法，届时会把问题与数据集概况发送给模型服务。' : null,
  };
}
