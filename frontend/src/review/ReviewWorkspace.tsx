import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { Button, Badge, Empty, Modal, Field } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, date, formValues } from "../core/presentation";
import ProductLink from "../products/ProductLink";
import { ManualRuleReview, ImpactPanel } from "../Completion";
import { useState } from "react";
import { ClipboardCheck, Sparkles, AlertTriangle, CheckCircle2, Circle, MessageSquare } from "lucide-react";
import { send } from "../client";

export default function Review() {
  const { pid, tick, act } = useApp();
  const { data: findings } = useLoad("/projects/" + pid + "/findings", tick),
    { data: mentor } = useLoad("/projects/" + pid + "/mentor-tasks", tick),
    { data: sections } = useLoad("/projects/" + pid + "/sections", tick);
  const [adding, setAdding] = useState(false),
    [filter, setFilter] = useState("all");
  const ff = (findings ?? []).filter(
    (f: Row) => filter === "all" || f.result === filter,
  );
  return (
    <>
      <PageTitle
        title="修改与检查"
        workspace="review"
        description="程序检查与人工核对分别记录，未解决事项不会被隐藏。"
        actions={
          <>
            <ProductLink pid={pid}/>
            <Button onClick={() => setAdding(true)}>
              <MessageSquare size={15} />
              登记导师意见
            </Button>
            <Button
              onClick={() =>
                act(
                  () => send("/projects/" + pid + "/semantic-review", {}),
                  "AI语义检查已排队，按实际调用计费",
                )
              }
            >
              <Sparkles size={15} />
              AI语义检查
            </Button>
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
              执行全文检查
            </Button>
          </>
        }
      />
      <ImpactPanel pid={pid} tick={tick} act={act} />
      <ManualRuleReview pid={pid} tick={tick} act={act} />
      <div className="summary-strip">
        {[
          ["fail", "未通过"],
          ["unknown", "待判断"],
          ["pass", "已通过"],
        ].map(([k, v]) => (
          <span key={k}>
            {v}
            <strong>
              {findings?.filter((f: Row) => f.result === k).length ?? 0}
            </strong>
          </span>
        ))}
      </div>
      <div className="tabs">
        {[
          ["all", "全部"],
          ["fail", "未通过"],
          ["unknown", "待判断"],
          ["pass", "通过"],
        ].map(([k, v]) => (
          <button
            key={k}
            onClick={() => setFilter(k)}
            className={filter === k ? "active" : ""}
          >
            {v}
          </button>
        ))}
      </div>
      <section className="panel no-padding">
        {ff.length ? (
          ff.map((f: Row) => (
            <div className="finding-row" key={f.id}>
              <div className={"finding-icon " + f.result}>
                {f.result === "pass" ? (
                  <CheckCircle2 size={19} />
                ) : f.result === "fail" ? (
                  <AlertTriangle size={19} />
                ) : (
                  <Circle size={17} />
                )}
              </div>
              <div className="grow">
                <p>{f.message}</p>
                <small>
                  {f.method === "human" ? "人工核对项" : "程序检查"}
                  {f.section_id
                    ? " · " +
                      (sections?.find((s: Row) => s.id === f.section_id)
                        ?.title ?? "相关章节")
                    : ""}
                </small>
              </div>
              <Badge value={f.result} />
              <select
                className="small-select"
                value={f.status}
                onChange={(e) =>
                  act(
                    () =>
                      send(
                        "/findings/" + f.id,
                        { status: e.target.value },
                        "PATCH",
                      ),
                    "处理状态已保存，原检查结果保留",
                  )
                }
              >
                <option value="open">未处理</option>
                <option value="reviewed">已查看</option>
                <option value="resolved">已处理</option>
                <option value="accepted_risk">已知悉保留</option>
              </select>
            </div>
          ))
        ) : (
          <Empty
            title="还没有检查结果"
            detail="检查结构、引用关联、待补内容和材料状态，语义与版面仍需人工核对。"
          />
        )}
      </section>
      <section className="panel mt">
        <div className="section-heading">
          <h2>导师意见与修改任务</h2>
          <span>已修改与已复查分别记录</span>
        </div>
        {mentor?.map((m: Row) => (
          <div className="mentor-row" key={m.id}>
            <MessageSquare size={18} />
            <div className="grow">
              <p>{m.comment}</p>
              <small>
                {sections?.find((s: Row) => s.id === m.section_id)?.title ??
                  "全文"}{" "}
                · {date(m.created_at)}
              </small>
            </div>
            <select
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
                ["applied", "已修改"],
                ["rechecked", "已复查"],
                ["dismissed", "不采纳"],
              ].map(([k, v]) => (
                <option key={k} value={k}>
                  {v}
                </option>
              ))}
            </select>
          </div>
        ))}
        {!mentor?.length && <p className="muted">暂无导师意见。</p>}
      </section>
      {adding && (
        <Modal title="登记导师意见" onClose={() => setAdding(false)}>
          <form
            onSubmit={async (e) => {
              const d = await act(
                () => send("/projects/" + pid + "/mentor-tasks", formValues(e)),
                "导师意见已保存",
              );
              if (d) setAdding(false);
            }}
          >
            <Field label="意见原文">
              <textarea required name="comment" rows={5} />
            </Field>
            <Field label="涉及章节">
              <select name="section_id">
                <option value="">全文</option>
                {sections?.map((s: Row) => (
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
    </>
  );
}
