import { useRef, useState } from 'react';

interface Job { token: string; started: number; resumed?: boolean }

export function useResearchProgress() {
  const [job, setJob] = useState<Job | null>(null);
  const active = useRef(false);
  function begin(track = true) {
    if (active.current) return null;
    const token = crypto.randomUUID();
    active.current = true;
    setJob({ token: track ? token : '', started: Date.now() });
    return token;
  }
  /** 接上已经在服务端执行的研究（刷新或在另一个页面打开时）；不会发起新的执行。 */
  function resume(running: { token: string; elapsed: number }) {
    if (active.current) return;
    active.current = true;
    setJob({ token: running.token, started: Date.now() - running.elapsed * 1000, resumed: true });
  }
  function end() {
    active.current = false;
    setJob(null);
  }
  return { researching: !!job, resumed: !!job?.resumed, jobToken: job?.token || '', researchStarted: job?.started ?? null,
    begin, resume, end };
}
