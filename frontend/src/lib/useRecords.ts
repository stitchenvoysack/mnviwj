// 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { api, ApiError } from '../api';
import type { Workspace, Catalog, ModelConfigStatus } from '../types';
import { ProjectHistory } from './projectHistory';

/** 地址栏记住研究和正在看的那次结果：换研究或换结果进历史，其余只更新当前地址。 */
export function useRecordUrl(paused: boolean, sample: string, study: string | null, result: string | null,
                             run: string | undefined, project: string | null, entry: string | null) {
  useEffect(() => {
    if (paused) return;
    const url = new URL(location.href);
    const moved = url.searchParams.has('sample')
      && ((url.searchParams.get('project_id') || '') !== (project || '') || (url.searchParams.get('entry_id') || '') !== (entry || ''));
    const keys = { sample, study_id: study, result_id: study ? result : null, run_id: run, project_id: project, entry_id: entry };
    for (const [key, value] of Object.entries(keys)) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    if (url.href === location.href) return;
    window.history[moved ? 'pushState' : 'replaceState']({}, '', url);
  }, [sample, study, result, run, project, entry, paused]);
}

type Ready = (key: string, cat: Catalog, ws: Workspace, model: ModelConfigStatus | null, missing?: string) => void;
export function useSampleSwitch(onReady: Ready) {
  const [switching, setSwitching] = useState<string | null>(null);
  const switchId = useRef(0);
  const pending = useRef(false);
  const loadSample = useCallback(async (next: string, study?: string | null, strict = false) => {
    const id = ++switchId.current;
    pending.current = true;
    setSwitching(next);
    let missing: string | undefined;
    try {
      const [cat, ws, model] = await Promise.all([
        api.catalog(next),
        (study ? api.workspace(next, study) : api.reset(next)).catch((e) => {
          if (strict || !study || !(e instanceof ApiError) || ![403,404].includes(e.status)) throw e;
          missing = study;
          return api.reset(next);
        }),
        api.modelConfig().catch(() => null),
      ]);
      if (id !== switchId.current) return false;
      onReady(next, cat, ws, model, missing);
      return !missing;
    } catch (e) {
      if (id !== switchId.current) return false;
      throw e;
    } finally {
      if (id === switchId.current) { pending.current = false; setSwitching(null); }
    }
  }, [onReady]);
  /** 作废还没完成的切换：后点的研究优先，先前那次不再落到页面上。 */
  const cancelLoad = useCallback(() => {
    if (!pending.current) return;
    switchId.current++;
    pending.current = false;
    setSwitching(null);
  }, []);
  return { switching, switchId, cancelLoad, loadSample };
}

export function useProjectHistory(booting: boolean) {
  const [history] = useState(() => new ProjectHistory(api.researchProjects));
  const state = useSyncExternalStore(history.subscribe, history.getState);
  useEffect(() => {
    if (booting) return;
    history.start();
    return history.stop;
  }, [booting, history]);
  return { ...state, setQuery: history.setQuery, setArchived: history.setArchived, loadProjects: history.reload, loadMore: history.loadMore,
    markProjectRunning: history.markRunning };
}
