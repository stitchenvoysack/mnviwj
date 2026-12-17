/**
 * 双击启动时，服务在网页全部关闭后自动退出：网页打开期间保持一条连接，断开即视为关闭。
 * 同一浏览器只由一个标签页保持连接（Web Locks），它关闭后由其他标签页接上；
 * 否则多开几个标签页就会占满浏览器对同一地址的连接数。其他启动方式下询问一次即停。
 */
const page = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
const URL_BASE = '/api/v1/presence';
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

function reportVisibility() {
  const hidden = document.visibilityState === 'hidden' ? 1 : 0;
  fetch(`${URL_BASE}?page=${page}&hidden=${hidden}`, { method: 'POST', keepalive: true }).catch(() => undefined);
}

async function hold(): Promise<never> {
  reportVisibility();
  document.addEventListener('visibilitychange', reportVisibility);
  for (;;) {
    try {
      const r = await fetch(`${URL_BASE}/stream?page=${page}`);
      const reader = r.body!.getReader();
      while (!(await reader.read()).done);
    } catch {
      // 连接中断，稍后重连
    }
    await wait(1000);
  }
}

export async function startPresence() {
  try {
    const r = await fetch(URL_BASE, { method: 'POST' });
    if (!r.ok || !(await r.json()).managed) return;
  } catch {
    return;
  }
  if (navigator.locks) void navigator.locks.request('line-item-presence', hold);
  else void hold();
}
