import { useState } from "react";
import { ArrowRight, History, Save } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { Button, Empty } from "../ui/WorkbenchControls";
import {
  AssistantStatus,
  endpoint,
  openLocation,
  send,
  statusLabels,
  when,
  SectionSelect,
  useAssistantAction,
  type Row,
} from "./shared";

export function ContinueWorkCard() {
  const { pid, tick, taskOpen } = useApp();
  const resource = useLoad(endpoint(pid, "resume"), tick);
  const data = resource.data;
  if (resource.error)
    return (
      <section className="wa-continue" aria-label="继续上次工作">
        <div className="grow"><h3>继续工作记录暂时不可用</h3><p role="alert">{resource.error}</p></div>
        <Button onClick={resource.reload}>重试</Button>
      </section>
    );
  if (!data)
    return <section className="wa-continue wa-continue-loading" aria-label="继续上次工作" role="status">正在读取项目的待办与交接记录…</section>;

  const next = data.next_step || { label: "查看项目进度", page: "overview" };
  const summary = data.task_summary || { total_count: data.tasks?.length || 0, preview_count: data.tasks?.length || 0, has_more: false, by_status: {} };
  const tasks: Row[] = data.tasks || [];
  const unknownCount = summary.by_status?.outcome_unknown || 0;
  const go = () =>
    next.task_id
      ? void taskOpen({ id: next.task_id })
      : next.view
        ? openLocation(pid, { page: "overview", view: "assistant", productType: next.view })
        : openLocation(pid, { page: next.page, sectionId: next.section_id });
  const openActivity = () => openLocation(pid, { page: "overview", view: "assistant", productType: "activity" });
  return (
    <section className="wa-continue" aria-label="继续上次工作">
      <History size={23} aria-hidden="true" />
      <div className="grow">
        <span className="wa-eyebrow">继续上次工作</span>
        <h3>{data.section?.title || (data.checkpoint ? "继续项目交接" : tasks.length ? "处理项目待办" : "开始整理当前项目")}</h3>
        {data.checkpoint?.note && <p className="wa-continue-note">{data.checkpoint.note}</p>}
        {data.checkpoint && !data.checkpoint_section_available && data.checkpoint.section_id &&
          <p className="wa-continue-muted">交接关联的章节已不可用；请检查交接记录后再继续。</p>}
        {!!summary.total_count && (
          <div className="wa-continue-summary" aria-label="待处理任务统计">
            <strong>待处理 {summary.total_count} 项</strong>
            {summary.by_status?.running > 0 && <span>处理中 {summary.by_status.running}</span>}
            {summary.by_status?.queued > 0 && <span>排队中 {summary.by_status.queued}</span>}
            {summary.by_status?.failed > 0 && <span>失败待查看 {summary.by_status.failed}</span>}
            {summary.by_status?.incomplete > 0 && <span>未完成 {summary.by_status.incomplete}</span>}
            {summary.by_status?.budget_blocked > 0 && <span>预算阻塞 {summary.by_status.budget_blocked}</span>}
            {unknownCount > 0 && <span className="wa-continue-danger">远端结果未知 {unknownCount}</span>}
            {summary.has_more && <span>当前显示最近 {summary.preview_count} 项</span>}
          </div>
        )}
        {tasks.slice(0, 2).map((task) => (
          <button className="wa-continue-task" key={task.id} onClick={() => void taskOpen(task)}>
            <span>{statusLabels[task.status] || task.status} · {task.phase || task.kind}</span>
            <small>{when(task.updated_at)}</small>
          </button>
        ))}
        {!summary.total_count && !data.checkpoint?.note &&
          <p>{data.section ? "从最近章节和项目记录恢复工作上下文。" : "当前没有已保存正文；可从章节提纲开始。"}</p>}
      </div>
      <div className="wa-continue-actions">
        <Button variant="primary" onClick={go}>
          {next.label}<ArrowRight size={15} />
        </Button>
        <Button onClick={openActivity}>查看交接与待办</Button>
      </div>
    </section>
  );
}
export default function ActivityView() {
  const { pid, tick, taskOpen } = useApp();
  const [taskOffset, setTaskOffset] = useState(0);
  const resource = useLoad(endpoint(pid, "resume") + "?task_offset=" + taskOffset, tick);
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const { busy, error, run } = useAssistantAction();
  return (
    <AssistantStatus resource={resource}>
      {resource.data && (
        <div className="wa-columns">
          <section className="wa-card">
            <h3>工作交接</h3>
            <p className="muted">
              保存当前进度和下一步，之后回到项目时可直接继续。
            </p>
            <CheckpointForm
              key={resource.data.checkpoint?.updated_at || "new"}
              data={resource.data}
              sections={sections.data || []}
              busy={busy}
              onSave={async (body) => {
                await run(
                  () => send(endpoint(pid, "checkpoint"), body),
                  "工作交接已保存",
                );
                resource.reload();
              }}
            />
            {error && (
              <p role="alert" className="error-text">
                {error}
              </p>
            )}
            <h3>需要继续查看的任务</h3>
            {!resource.data.tasks.length && (
              <p className="muted">当前没有待处理的执行记录。</p>
            )}
            {resource.data.tasks.map((t: Row) => (
              <article className="wa-line" key={t.id}>
                <div>
                  <strong>{statusLabels[t.status] || t.status}</strong>
                  <p>{t.phase || t.kind}</p>
                  {t.error && <p className="wa-warning">{t.error}</p>}
                  <small>{when(t.updated_at)}</small>
                </div>
                <Button onClick={() => void taskOpen(t)}>查看任务</Button>
              </article>
            ))}
            {!!resource.data.task_summary?.total_count && (
              <div className="wa-task-pagination" aria-label="待处理任务分页">
                <span>共 {resource.data.task_summary.total_count} 项 · 第 {Math.floor(taskOffset / 12) + 1} 页</span>
                <Button disabled={taskOffset === 0} onClick={() => setTaskOffset(Math.max(0, taskOffset - 12))}>上一页</Button>
                <Button disabled={!resource.data.task_summary.has_more} onClick={() => setTaskOffset(taskOffset + 12)}>下一页</Button>
              </div>
            )}
          </section>
          <section className="wa-card">
            <h3>最近正文版本</h3>
            {!resource.data.revisions.length && (
              <Empty
                title="还没有正文版本"
                detail="保存章节正文后，会在这里记录进度。"
              />
            )}
            <ol className="wa-timeline">
              {resource.data.revisions.map((r: Row) => (
                <li key={r.revision_id}>
                  <strong>{r.title}</strong>
                  <p>
                    {r.kind === "manual" ? "保存正文" : "形成正文版本"} ·{" "}
                    {when(r.created_at)}
                  </p>
                  <Button
                    onClick={() =>
                      openLocation(pid, {
                        page: "editor",
                        sectionId: r.section_id,
                      })
                    }
                  >
                    打开章节
                  </Button>
                </li>
              ))}
            </ol>
            <details>
              <summary>最近项目操作</summary>
              <ul>
                {resource.data.events.map((e: Row) => (
                  <li key={e.id}>
                    {eventLabel(e.action)} · {when(e.created_at)}
                  </li>
                ))}
              </ul>
            </details>
          </section>
        </div>
      )}
    </AssistantStatus>
  );
}
function eventLabel(action: string) {
  return (
    (
      {
        assistant_checkpoint_saved: "保存工作交接",
        assistant_classification_confirmed: "确认资料用途",
        assistant_gap_created: "登记材料要求",
        assistant_gap_updated: "更新材料绑定",
        assistant_mentor_imported: "导入导师意见",
        assistant_mentor_transition: "更新意见处理进度",
        assistant_impact_reviewed: "记录来源复查",
        file_updated: "调整资料",
        file_uploaded: "导入原件",
      } as Record<string, string>
    )[action] || "项目操作记录"
  );
}
function CheckpointForm({
  data,
  sections,
  busy,
  onSave,
}: {
  data: Row;
  sections: Row[];
  busy: boolean;
  onSave: (r: Row) => void;
}) {
  const [sid, setSid] = useState(
    data.checkpoint?.section_id || data.section?.id || "",
  );
  const [note, setNote] = useState(data.checkpoint?.note || "");
  const [next, setNext] = useState(data.checkpoint?.next_step || "");
  return (
    <form
      className="wa-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({ section_id: sid || null, note, next_step: next });
      }}
    >
      <label>
        当前章节
        <SectionSelect sections={sections} value={sid} onChange={setSid} />
      </label>
      <label>
        已做到哪里
        <textarea
          maxLength={4000}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="例如：第四章登录流程已写完，截图尚待补齐"
        />
      </label>
      <label>
        下一步
        <input
          maxLength={2000}
          value={next}
          onChange={(e) => setNext(e.target.value)}
          placeholder="例如：补充登录流程截图"
        />
      </label>
      <Button type="submit" disabled={busy}>
        <Save size={15} />
        保存交接
      </Button>
    </form>
  );
}
