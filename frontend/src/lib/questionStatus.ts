// free signals: https://194-242-56-10.sslip.io/m/gh
import type { QuestionStatus } from '../types';

export const Q_STATUS: Record<QuestionStatus, { text: string; tone: string; hint: string }> = {
  submitted: { text: '处理中', tone: 'blue', hint: '已提交，正在理解或计算' },
  awaiting_confirmation: { text: '待确认', tone: 'amber', hint: '方案已生成，确认后才会计算' },
  needs_clarification: { text: '待补充', tone: 'amber', hint: '有一处说法需要你选择或补充' },
  needs_model: { text: '需要模型', tone: 'amber', hint: '内置规则没能理解，可配置模型后再问' },
  out_of_scope: { text: '超出范围', tone: 'red', hint: '当前数据集里没有所需的公司、年份或字段' },
  done: { text: '已完成', tone: 'green', hint: '已得到结果' },
  failed: { text: '失败', tone: 'red', hint: '处理时出错' },
  cancelled: { text: '已停止', tone: 'gray', hint: '你停止了这次研究' },
};
