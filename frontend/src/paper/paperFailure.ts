type Row = Record<string, any>;

export function paperStopReason(task: Row | null, recovery: Row | null): Row {
  const saved = recovery?.stop_reason || task?.stop_reason;
  const raw = String(task?.error || "");
  if (["DATABASE_BUSY", "SQLITE_BUSY", "SQLITE_LOCKED"].includes(saved?.code) ||
      /database (?:table |schema )?is (?:locked|busy)/i.test(raw)) {
    return { code: "DATABASE_BUSY", message: "数据库写入繁忙，等待其他操作释放写入锁后仍未成功。",
      suggestion: "请等待其他操作结束后重新检查能否继续；检查通过后，可从原任务的检查点继续。" };
  }
  return { message: saved?.message || raw || "任务未记录具体停止原因，请在任务中心查看执行记录。",
    suggestion: saved?.suggestion || "请根据停止原因处理后，重新检查能否继续。" };
}

export function recoveryFailure(error: unknown): string {
  const failure = error as { code?: string; message?: string; requestId?: string };
  const message = failure?.code === "CLIENT_TIMEOUT" || /请求超时/.test(failure?.message || "")
    ? "恢复检查在 30 秒内未返回结果，当前能否继续尚未确认。本次只读取状态，任务仍保持停止；请点击“重新检查能否继续”。"
    : failure?.code === "DATABASE_BUSY"
      ? "数据库写入繁忙，恢复检查未能完成。请等待其他操作结束后重新检查。"
      : failure?.message || "恢复检查未能完成，请重新检查。";
  return message + (failure?.requestId ? `（请求编号：${failure.requestId}）` : "");
}
