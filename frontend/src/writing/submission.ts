import { ApiError, send } from '../client';

const flights = new Map<string, Promise<any>>();
export const recent = (pid: string, sid = '') => 'paper:writing:' + pid + ':' + sid;
export function submitWriting(pid: string, sid: string, body: object) {
  const identity = JSON.stringify([pid,sid,body]);
  const active = flights.get(identity);
  if (active) return active;
  const started=performance.now();
  const promise = (async () => {
    const hash = await crypto.subtle.digest('SHA-256',new TextEncoder().encode(identity));
    const receipt = 'paper:submit:' + Array.from(new Uint8Array(hash)).join('.');
    const retryKey=sessionStorage.getItem(receipt);
    if(!retryKey && localStorage.getItem(recent(pid,sid)) && !window.confirm('本章已有写作任务。重新生成将创建新任务，可能再次计费。确定继续吗？')){
      throw new Error('已取消重新生成，仍可查看原任务');
    }
    const key = retryKey || crypto.randomUUID();
    sessionStorage.setItem(receipt,key);
    try {
      const task = await send('/sections/'+encodeURIComponent(sid)+'/writing-tasks',body,'POST',{'Idempotency-Key':key});
      if (!task?.id) throw new Error('未收到任务编号，请用原要求重试以核对任务');
      performance.mark('writing:accepted',{detail:{tid:task.id}});
      performance.measure('writing:submit-to-receipt',{start:started,end:performance.now(),detail:{tid:task.id}});
      for (const scope of [recent(pid),recent(pid,sid)]) localStorage.setItem(scope,task.id);
      window.dispatchEvent(new CustomEvent('paper-writing-submitted',{detail:{pid,sid,task}}));
      sessionStorage.removeItem(receipt);
      return task;
    } catch (error) {
      if (error instanceof ApiError && error.status >= 400 && error.status < 500 && !error.unknownOutcome) sessionStorage.removeItem(receipt);
      throw error;
    }
  })().finally(()=>flights.delete(identity));
  flights.set(identity,promise);
  return promise;
}
