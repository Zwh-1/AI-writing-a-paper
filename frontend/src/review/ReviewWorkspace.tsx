import {CitationReviewPanel} from "../citations/CitationPlanning";
import { useEffect, useMemo, useState } from "react";
import {
  ClipboardCheck,
  Sparkles,
  MessageSquare,
  ArrowRight,
} from "lucide-react";
import { PageTitle } from "../ui/PageTitle";
import SectionTabs from "../ui/SectionTabs";
import ResourceState from "../ui/ResourceState";
import { Button, Badge, Empty, Modal, Field } from "../ui/WorkbenchControls";
import { useLoad } from "../core/useResource";
import { useApp } from "../core/WorkbenchContext";
import { Row, date, formValues } from "../core/presentation";
import ProductLink from "../products/ProductLink";
import { ManualRuleReview, ImpactPanel } from "../Completion";
import { navigateWorkspace } from "../workspace/WorkspaceContext";
import { send } from "../client";
const resultLabels: Record<string, string> = {
  fail: "未通过",
  unknown: "待人工核对",
  pass: "检查通过",
};
function findingTitle(finding: Row) {
  const text = String(finding.message || "待核对事项");
  if (text.startsWith("需要复查：")) return "章节依据或计划需要复查";
  return text.length > 56 ? text.slice(0, 56) + "…" : text;
}
export default function Review() {
  const { pid, tick, act } = useApp();
  const findings = useLoad("/projects/" + pid + "/findings", tick),
    mentor = useLoad("/projects/" + pid + "/mentor-tasks", tick),
    sections = useLoad("/projects/" + pid + "/sections", tick);
  const [adding, setAdding] = useState(false),
    [view, setView] = useState("issues"),
    [filter, setFilter] = useState("all"),
    [chapter, setChapter] = useState("all"),
    [status, setStatus] = useState("all"),
    [selectedId, setSelectedId] = useState(""),
    [page, setPage] = useState(0);
  const chapterTitle = (id: string) =>
    sections.data?.find((s: Row) => s.id === id)?.title ||
    (id ? "相关章节" : "全文");
  const filtered = useMemo(
    () =>
      (findings.data || [])
        .filter(
          (f: Row) =>
            (filter === "all" || f.result === filter) &&
            (chapter === "all" || f.section_id === chapter) &&
            (status === "all" || f.status === status),
        )
        .sort(
          (a: Row, b: Row) =>
            (({ fail: 0, unknown: 1, pass: 2 })[a.result as "fail"] ?? 3) -
            ({ fail: 0, unknown: 1, pass: 2 }[b.result as "fail"] ?? 3),
        ),
    [findings.data, filter, chapter, status],
  );
  useEffect(() => {
    setPage(0);
    setSelectedId("");
  }, [filter, chapter, status, pid]);
  const pageCount = Math.max(1, Math.ceil(filtered.length / 25));
  const currentPage = Math.min(page, pageCount - 1);
  const visible = filtered.slice(currentPage * 25, (currentPage + 1) * 25);
  const selected = visible.find((f: Row) => f.id === selectedId) || visible[0];
  return (
    <div className="review-workspace">
      <PageTitle
        title="审阅与检查"
        description="定位问题，完成修改，再分别记录核对与复查结果。"
        actions={
          <>
            <ProductLink pid={pid} />
            <Button onClick={() => setAdding(true)}>
              <MessageSquare size={15} />
              登记导师意见
            </Button>
            <details className="action-menu">
              <summary className="btn">更多检查</summary>
              <div className="action-menu-popover">
                <Button
                  onClick={() =>
                    act(
                      () => send("/projects/" + pid + "/semantic-review", {}),
                      "AI语义检查已排队，按实际调用计费",
                    )
                  }
                >
                  <Sparkles size={15} />
                  AI语义检查（计费）
                </Button>
              </div>
            </details>
            <Button
              variant="primary"
              onClick={() =>
                act(
                  () => send("/projects/" + pid + "/reviews", {}),
                  "全文检查已排队",
                )
              }
            >
              <ClipboardCheck size={16} />
              运行全文检查
            </Button>
          </>
        }
      />
      <CitationReviewPanel pid={pid} />
      <SectionTabs
        id="review"
        label="审阅检查工作区"
        value={view}
        onChange={setView}
        tabs={[
          { id: "issues", label: "问题队列" },
          { id: "mentor", label: "导师意见" },
          { id: "manual", label: "人工核对" },
          { id: "impact", label: "变更与复查" },
        ]}
      />
      <section
        id="review-panel-issues"
        role="tabpanel"
        aria-labelledby="review-tab-issues"
        hidden={view !== "issues"}
      >
        <div className="summary-strip">
          {[
            ["fail", "未通过"],
            ["unknown", "待人工核对"],
            ["pass", "检查通过"],
          ].map(([key, label]) => (
            <span key={key}>
              {label}
              <strong>
                {findings.data
                  ? findings.data.filter((f: Row) => f.result === key).length
                  : "—"}
              </strong>
            </span>
          ))}
          <span>检查结论与处理状态分别记录</span>
        </div>
        <ResourceState
          loading={findings.loading && !findings.data}
          error={findings.error}
          onRetry={findings.reload}
          label="正在读取检查结果…"
        />
        {findings.data && (
          <div className="review-layout">
            <section className="panel review-queue" aria-label="问题队列">
              <div className="review-filterbar">
                <select
                  aria-label="按检查结论筛选"
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                >
                  <option value="all">全部结论</option>
                  {Object.entries(resultLabels).map(([id, label]) => (
                    <option key={id} value={id}>
                      {label}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="按章节筛选问题"
                  value={chapter}
                  onChange={(e) => setChapter(e.target.value)}
                >
                  <option value="all">全部章节</option>
                  {sections.data?.map((s: Row) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="按问题处理状态筛选"
                  value={status}
                  onChange={(e) => setStatus(e.target.value)}
                >
                  <option value="all">全部处理状态</option>
                  <option value="open">未处理</option>
                  <option value="reviewed">已查看</option>
                  <option value="resolved">已标记处理</option>
                  <option value="accepted_risk">已知悉保留</option>
                </select>
              </div>
              <div className="review-queue-heading">
                <strong>{filtered.length} 项问题</strong>
                <small>每页 25 项</small>
              </div>
              {visible.map((f: Row) => (
                <button
                  type="button"
                  key={f.id}
                  className={
                    "review-issue " +
                    (selected?.id === f.id ? "is-selected" : "")
                  }
                  aria-pressed={selected?.id === f.id}
                  onClick={() => setSelectedId(f.id)}
                >
                  <Badge value={f.result} />
                  <strong>{findingTitle(f)}</strong>
                  <small>
                    {chapterTitle(f.section_id)} ·{" "}
                    {f.method === "human" ? "人工核对项" : "程序检查"}
                  </small>
                </button>
              ))}
              {!visible.length && (
                <Empty
                  title={
                    findings.data.length ? "没有符合条件的问题" : "尚无检查结果"
                  }
                  detail={
                    findings.data.length
                      ? "调整章节、结论或处理状态筛选。"
                      : "可先运行全文检查，人工核对与语义检查分别记录。"
                  }
                />
              )}
              <div className="review-pagination">
                <Button
                  disabled={currentPage === 0}
                  onClick={() => {
                    setPage(currentPage - 1);
                    setSelectedId("");
                  }}
                >
                  上一页
                </Button>
                <small>
                  {currentPage + 1} / {pageCount}
                </small>
                <Button
                  disabled={currentPage + 1 >= pageCount}
                  onClick={() => {
                    setPage(currentPage + 1);
                    setSelectedId("");
                  }}
                >
                  下一页
                </Button>
              </div>
            </section>
            <section className="panel review-detail" aria-label="当前问题详情">
              {selected ? (
                <>
                  <Badge value={selected.result} />
                  <h2>{findingTitle(selected)}</h2>
                  <p className="scope-note">
                    {chapterTitle(selected.section_id)} ·{" "}
                    {selected.method === "human"
                      ? "需要对照原件及正文进行人工核对"
                      : "程序检查结果"}
                  </p>
                  <div className="review-message">{selected.message}</div>
                  <div className="actions">
                    {selected.section_id && (
                      <Button
                        variant="primary"
                        onClick={() =>
                          navigateWorkspace(pid, {
                            page: "editor",
                            sectionId: selected.section_id,
                          })
                        }
                      >
                        打开相关章节
                        <ArrowRight size={15} />
                      </Button>
                    )}
                    <Button
                      onClick={() => {
                        setView("manual");
                      }}
                    >
                      查看人工核对记录
                    </Button>
                  </div>
                  <Field
                    label="本项处理状态"
                    hint="标记处理不代表原问题已经通过；修改后请复查。"
                  >
                    <select
                      aria-label="当前问题处理状态"
                      value={selected.status || "open"}
                      onChange={(e) =>
                        act(
                          () =>
                            send(
                              "/findings/" + selected.id,
                              { status: e.target.value },
                              "PATCH",
                            ),
                          "处理状态已保存，原检查结论保留",
                        )
                      }
                    >
                      <option value="open">未处理</option>
                      <option value="reviewed">已查看</option>
                      <option value="resolved">已标记处理</option>
                      <option value="accepted_risk">已知悉保留</option>
                    </select>
                  </Field>
                  <p className="scope-note">
                    修改正文后，相关核对记录可能失效，需要按新版本重新检查。
                  </p>
                </>
              ) : (
                <p className="empty-selection">
                  从左侧选择一项问题，查看详情并进入相关章节。
                </p>
              )}
            </section>
          </div>
        )}
      </section>
      <section
        id="review-panel-mentor"
        role="tabpanel"
        aria-labelledby="review-tab-mentor"
        hidden={view !== "mentor"}
        className="panel review-mentor-list"
      >
        <div className="section-heading">
          <h2>导师意见与修改任务</h2>
          <span>已修改与已复查分别记录</span>
        </div>
        <ResourceState
          loading={mentor.loading && !mentor.data}
          error={mentor.error}
          onRetry={mentor.reload}
          label="正在读取导师意见…"
        />
        {mentor.data?.map((m: Row) => (
          <div className="mentor-row" key={m.id}>
            <MessageSquare size={18} />
            <div className="grow">
              <p>{m.comment}</p>
              <small>
                {chapterTitle(m.section_id)} · {date(m.created_at)}
              </small>
              {m.section_id && (
                <Button
                  onClick={() =>
                    navigateWorkspace(pid, {
                      page: "editor",
                      sectionId: m.section_id,
                    })
                  }
                >
                  打开相关章节
                </Button>
              )}
            </div>
            <select
              aria-label="导师意见处理状态"
              value={m.status}
              onChange={(e) =>
                act(
                  () =>
                    send(
                      "/mentor-tasks/" + m.id,
                      { status: e.target.value },
                      "PATCH",
                    ),
                  "修改任务已更新",
                )
              }
            >
              {[
                ["open", "待处理"],
                ["planned", "已计划"],
                ["candidate_ready", "候选就绪"],
                ["applied", "已修改，待复查"],
                ["rechecked", "已复查"],
                ["dismissed", "不采纳"],
              ].map(([id, label]) => (
                <option key={id} value={id}>
                  {label}
                </option>
              ))}
            </select>
          </div>
        ))}
        {mentor.data && !mentor.data.length && (
          <Empty
            title="暂无导师意见"
            detail="可记录意见原文及涉及章节，后续跟踪修改与复查。"
          />
        )}
      </section>
      <section
        id="review-panel-manual"
        role="tabpanel"
        aria-labelledby="review-tab-manual"
        hidden={view !== "manual"}
      >
        {view === "manual" && (
          <ManualRuleReview pid={pid} tick={tick} act={act} />
        )}
      </section>
      <section
        id="review-panel-impact"
        role="tabpanel"
        aria-labelledby="review-tab-impact"
        hidden={view !== "impact"}
      >
        {view === "impact" && <ImpactPanel pid={pid} tick={tick} act={act} />}
      </section>
      {adding && (
        <Modal title="登记导师意见" onClose={() => setAdding(false)}>
          <form
            onSubmit={async (event) => {
              const result = await act(
                () =>
                  send("/projects/" + pid + "/mentor-tasks", formValues(event)),
                "导师意见已保存",
              );
              if (result) {
                setAdding(false);
                setView("mentor");
              }
            }}
          >
            <Field label="意见原文">
              <textarea required name="comment" rows={5} />
            </Field>
            <Field label="涉及章节">
              <select name="section_id">
                <option value="">全文</option>
                {sections.data?.map((s: Row) => (
                  <option key={s.id} value={s.id}>
                    {s.title}
                  </option>
                ))}
              </select>
            </Field>
            <Button type="submit" variant="primary">
              保存任务
            </Button>
          </form>
        </Modal>
      )}
    </div>
  );
}
