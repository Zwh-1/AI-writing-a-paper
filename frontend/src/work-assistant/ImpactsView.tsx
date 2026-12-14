import { useState } from "react";
import { BellRing, CheckCircle2 } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { Button, Empty } from "../ui/WorkbenchControls";
import {
  AssistantStatus,
  endpoint,
  send,
  when,
  openLocation,
  useAssistantAction,
  type Row,
} from "./shared";

export default function ImpactsView() {
  const { pid, tick } = useApp();
  const resource = useLoad(endpoint(pid, "impacts"), tick);
  const [showReviewed, setShowReviewed] = useState(false);
  return (
    <AssistantStatus resource={resource}>
      {resource.data && (
        <div className="wa-stack">
          <div className="wa-toolbar">
            <BellRing size={20} />
            <div className="grow">
              <h3>来源变化与章节复查</h3>
              <p className="muted">
                按照当前正文的实际依赖记录定位影响。复查说明保留在这里，正文的原有核验状态继续由写作检查维护。
              </p>
            </div>
            <Button onClick={resource.reload}>重新检查</Button>
          </div>
          <label className="wa-inline">
            <input
              type="checkbox"
              checked={showReviewed}
              onChange={(e) => setShowReviewed(e.target.checked)}
            />
            显示已记录复查的提示（待处理 {resource.data.open} 项）
          </label>
          {!resource.data.items.length && (
            <Empty
              title="当前没有来源影响提示"
              detail="资料或规则变化影响到正文时，可在这里逐项回看。"
            />
          )}
          {resource.data.items
            .filter((i: Row) => showReviewed || !i.reviewed)
            .map((i: Row) => (
              <ImpactCard
                key={i.id + i.stamp + i.reviewed}
                item={i}
                onSaved={resource.reload}
              />
            ))}
          <div className="wa-columns">
            <section className="wa-card">
              <h3>同名资料的不同版本</h3>
              <p className="muted">
                同名版本仅提示你比较，影响范围以实际引用关系为准。
              </p>
              {!resource.data.file_versions.length && (
                <p>当前没有检测到同名异版资料。</p>
              )}
              {resource.data.file_versions.map((group: Row) => (
                <details key={group.name}>
                  <summary>
                    {group.name} · {group.versions.length} 个版本
                  </summary>
                  {group.versions.map((v: Row) => (
                    <div className="wa-line" key={v.id}>
                      <span>
                        {when(v.created_at)}
                        <small>{v.sha256.slice(0, 12)}</small>
                      </span>
                      <Button
                        onClick={() =>
                          openLocation(pid, { page: "materials", fileId: v.id })
                        }
                      >
                        查看版本
                      </Button>
                      <Button
                        onClick={() =>
                          openLocation(pid, {
                            page: "overview",
                            view: "assistant",
                            productType: "evidence",
                            fileId: v.id,
                          })
                        }
                      >
                        查看引用章节
                      </Button>
                    </div>
                  ))}
                </details>
              ))}
            </section>
            <section className="wa-card">
              <h3>最近代码快照</h3>
              <p className="muted">
                更新项目快照后，可从证据写作重新检查章节依据。
              </p>
              {resource.data.snapshots.map((s: Row) => (
                <div className="wa-line" key={s.id}>
                  <div>
                    <strong>
                      {s.head_commit?.slice(0, 12) || "工作目录快照"}
                    </strong>
                    <p>
                      {when(s.created_at)} · {s.state}
                    </p>
                  </div>
                  <Button
                    onClick={() => openLocation(pid, { page: "agent-writing" })}
                  >
                    查看代码证据
                  </Button>
                </div>
              ))}
              {!resource.data.snapshots.length && <p>尚未绑定代码快照。</p>}
            </section>
          </div>
        </div>
      )}
    </AssistantStatus>
  );
}
function ImpactCard({ item, onSaved }: { item: Row; onSaved: () => void }) {
  const { pid } = useApp();
  const [note, setNote] = useState(item.review?.note || "");
  const { busy, error, run } = useAssistantAction();
  return (
    <article className="wa-card">
      <div className="wa-line">
        <h3>{item.title}</h3>
        <span className={"wa-pill " + (item.reviewed ? "success" : "")}>
          {item.reviewed ? "已记录复查" : "需要复查"}
        </span>
      </div>
      <p>{item.reason}</p>
      {item.sources.length > 0 && (
        <ul>
          {item.sources.map((s: Row, i: number) => (
            <li key={i}>
              {s.reason}{" "}
              <small>
                {s.type} · {s.id.slice(0, 12)}
              </small>
            </li>
          ))}
        </ul>
      )}
      <div className="wa-toolbar">
        <Button
          onClick={() =>
            openLocation(pid, { page: "editor", sectionId: item.section_id })
          }
        >
          打开受影响章节
        </Button>
        <Button
          onClick={() =>
            openLocation(pid, {
              page: "overview",
              view: "assistant",
              productType: "evidence",
              sectionId: item.section_id,
              fileId: undefined,
            })
          }
        >
          查看证据关系
        </Button>
      </div>
      <label className="wa-form">
        本次复查说明
        <textarea
          value={note}
          maxLength={4000}
          onChange={(e) => setNote(e.target.value)}
          placeholder="记录已核对的来源和正文位置"
        />
      </label>
      <Button
        disabled={busy || !note.trim() || item.reviewed}
        onClick={async () => {
          const result = await run(
            () =>
              send(endpoint(pid, "impacts/" + item.section_id + "/review"), {
                expected_stamp: item.stamp,
                note,
              }),
            "复查说明已保存",
          );
          if (result) onSaved();
        }}
      >
        <CheckCircle2 size={15} />
        保存复查记录
      </Button>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </article>
  );
}
