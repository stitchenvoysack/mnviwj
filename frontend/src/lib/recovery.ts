// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
export function recoveryNotice(status: string | undefined): string {
  switch (status) {
    case 'done':
      return '连接已恢复，已找回完成的研究，没有重复执行。';
    case 'awaiting_confirmation':
      return '连接已恢复，已找回待确认的方案；核对后才会执行。';
    case 'needs_clarification':
      return '连接已恢复，这项研究需要补充问题信息后才能继续。';
    case 'cancelled':
      return '连接已恢复，这项研究已取消，已完成的结果仍然保留。';
    case 'budget_exhausted':
      return '连接已恢复，这项研究的模型预算已耗尽，可查看结果或追加预算。';
    case 'failed':
      return '连接已恢复，上次研究执行失败，请查看原因后再操作。';
    case 'needs_model':
      return '连接已恢复，这项研究需要配置模型后才能继续。';
    case 'missing_data':
      return '连接已恢复，这项研究缺少计算所需的数据。';
    case 'rejected':
      return '连接已恢复，这次研究方案未执行。';
    default:
      return '连接已恢复，研究仍在处理中，可继续查看。';
  }
}
