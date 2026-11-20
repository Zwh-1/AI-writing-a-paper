/** Navigation waits for registered writers to commit their latest edit. */
export type SaveParticipant = { dirty: () => boolean; flush: () => Promise<boolean> };
const writers = new Map<string, SaveParticipant>();
const pending: (() => void)[] = [];
let navigating = false;

export function registerWriter(id: string, writer: SaveParticipant) {
  writers.set(id, writer);
  return () => { if (writers.get(id) === writer) writers.delete(id); };
}

export async function flushWriters(): Promise<boolean> {
  for (const writer of writers.values()) {
    if (writer.dirty() && !(await writer.flush())) return false;
  }
  return ![...writers.values()].some(writer => writer.dirty());
}

export function navigateAfterSave(action: () => void) {
  if (!navigating && ![...writers.values()].some(writer => writer.dirty())) { action(); return; }
  pending.push(action);
  if (navigating) return;
  navigating = true;
  void (async () => {
    try {
      if (await flushWriters()) {
        const next = pending.splice(0); next.forEach(action => action());
      } else {
        pending.length = 0;
        window.dispatchEvent(new CustomEvent('paper-navigation-blocked', {detail: {message: '正文尚未保存，已留在当前页面。请重试保存，或先下载草稿副本。'}}));
      }
    } catch {
      pending.length = 0;
      window.dispatchEvent(new CustomEvent('paper-navigation-blocked', {detail: {message: '保存未完成，已留在当前页面。'}}));
    } finally { navigating = false; }
  })();
}

export function downloadDraft(section: string, document: unknown) {
  const url = URL.createObjectURL(new Blob([JSON.stringify({section_id: section, document, saved_at: new Date().toISOString()}, null, 2)], {type: 'application/json'}));
  const link = window.document.createElement('a');
  link.href = url; link.download = `论文草稿-${section}.json`; link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
