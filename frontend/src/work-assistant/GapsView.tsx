import { useState } from "react";
import { CheckCircle2, Plus, Search } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { Button, Empty } from "../ui/WorkbenchControls";
import MaterialUploadDialog from "../materials/MaterialUploadDialog";
import {
  AssistantStatus,
  endpoint,
  materialKinds,
  SectionSelect,
  send,
  openLocation,
  useAssistantAction,
  type Row,
} from "./shared";

export default function GapsView() {
  const { pid, tick, act } = useApp();
  const resource = useLoad(endpoint(pid, "gaps"), tick);
  const catalogue = useLoad(endpoint(pid, "catalogue"), tick);
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const [create, setCreate] = useState(false),
    [upload, setUpload] = useState(false),
    [showReady, setShowReady] = useState(false);
  const { busy, error, run } = useAssistantAction();
  return (
    <div className="wa-stack">
      <div className="wa-toolbar">
        <div className="grow">
          <h3>按章节补齐依据</h3>
          <p className="muted">
            材料绑定后重新核对来源与完成条件；全文方案仍沿用原有审查和采用流程。
          </p>
        </div>
        <Button onClick={() => setCreate((v) => !v)}>
          <Plus size={15} />
          登记材料缺口
        </Button>
        <Button onClick={() => setUpload(true)}>上传材料</Button>
        <Button onClick={() => openLocation(pid, { page: "agent-writing" })}>
          登记代码 / 执行证据
        </Button>
      </div>
      {create && (
        <NewGap
          sections={sections.data || []}
          busy={busy}
          onSave={async (body) => {
            const result = await run(
              () => send(endpoint(pid, "gaps"), body),
              "材料缺口已登记",
            );
            if (result) {
              setCreate(false);
              resource.reload();
            }
          }}
        />
      )}
      <AssistantStatus resource={resource}>
        <label className="wa-inline">
          <input
            type="checkbox"
            checked={showReady}
            onChange={(e) => setShowReady(e.target.checked)}
          />
          显示已满足的要求（待补 {resource.data?.open || 0} 项）
        </label>
        {resource.data && !resource.data.items.length && (
          <Empty
            title="还没有材料要求"
            detail="可从全文写作方案读取要求，也可手动登记缺少的截图、文献或测试记录。"
          >
            <Button onClick={() => openLocation(pid, { page: "outline" })}>
              打开全文写作方案
            </Button>
          </Empty>
        )}
        {resource.data?.items
          .filter((g: Row) => showReady || g.state !== "ready")
          .map((g: Row) => (
            <GapCard
              key={g.id + g.stamp}
              gap={g}
              catalogue={catalogue.data?.items || []}
              onSaved={resource.reload}
            />
          ))}
        {resource.data?.items.length > 0 &&
          !resource.data.items.some((g: Row) => g.state !== "ready") &&
          !showReady && (
            <p className="wa-note">
              当前材料要求已满足。可勾选上方选项查看完成记录。
            </p>
          )}
      </AssistantStatus>
      {catalogue.error && (
        <p role="alert" className="error-text">
          材料列表读取失败：{catalogue.error}
          <Button onClick={catalogue.reload}>重试</Button>
        </p>
      )}
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      {upload && (
        <MaterialUploadDialog
          pid={pid}
          act={act}
          onClose={() => {
            setUpload(false);
            catalogue.reload();
            resource.reload();
          }}
        />
      )}
    </div>
  );
}
function NewGap({
  sections,
  busy,
  onSave,
}: {
  sections: Row[];
  busy: boolean;
  onSave: (body: Row) => void;
}) {
  const [title, setTitle] = useState(""),
    [criteria, setCriteria] = useState(""),
    [kind, setKind] = useState("material"),
    [sid, setSid] = useState("");
  return (
    <form
      className="wa-card wa-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave({ title, criteria, kind, section_id: sid || null });
      }}
    >
      <h3>登记需要补充的材料</h3>
      <label>
        材料名称
        <input
          required
          maxLength={500}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder="例如：登录接口响应时间的原始测试记录"
        />
      </label>
      <div className="wa-form-grid">
        <label>
          材料类型
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            {Object.entries(materialKinds).map(([v, t]) => (
              <option key={v} value={v}>
                {t}
              </option>
            ))}
          </select>
        </label>
        <label>
          关联章节
          <SectionSelect sections={sections} value={sid} onChange={setSid} />
        </label>
      </div>
      <label>
        完成条件
        <textarea
          required
          maxLength={4000}
          value={criteria}
          onChange={(e) => setCriteria(e.target.value)}
          placeholder="例如：包含代码版本、测试环境、测量方法和原始记录"
        />
      </label>
      <Button type="submit" disabled={busy}>
        保存材料要求
      </Button>
    </form>
  );
}
function GapCard({
  gap,
  catalogue,
  onSaved,
}: {
  gap: Row;
  catalogue: Row[];
  onSaved: () => void;
}) {
  const { pid } = useApp();
  const [bindings, setBindings] = useState<string[]>(
    gap.bindings.map((r: Row) => r.type + ":" + r.id),
  );
  const [note, setNote] = useState(gap.note || ""),
    [query, setQuery] = useState("");
  const { busy, error, run } = useAssistantAction();
  const save = async (checked: boolean) => {
    const result = await run(
      () =>
        send(
          endpoint(pid, "gaps/" + encodeURIComponent(gap.id)),
          {
            expected_stamp: gap.stamp,
            bindings: bindings.map((key) => {
              const [type, id] = key.split(":");
              return { type, id };
            }),
            checked,
            note,
          },
          "PATCH",
        ),
      checked ? "已记录材料核对结果" : "材料绑定已保存",
    );
    if (result) onSaved();
  };
  const catalogueKeys = new Set(catalogue.map((r) => r.type + ":" + r.id));
  return (
    <article className="wa-card">
      <div className="wa-line">
        <div>
          <span className="wa-eyebrow">
            {gap.origin === "plan" ? "全文方案要求" : "手动材料要求"} ·{" "}
            {materialKinds[gap.kind] || gap.kind}
          </span>
          <h3>{gap.title}</h3>
        </div>
        <span className={"wa-pill " + (gap.state === "ready" ? "success" : "")}>
          {gap.state === "ready"
            ? "已满足"
            : gap.state === "stale"
              ? "来源变化，需复查"
              : "待补齐"}
        </span>
      </div>
      <p>{gap.section_titles.join("、") || "整个项目"}</p>
      <p className="wa-note">完成条件：{gap.criteria}</p>
      {gap.issues?.length > 0 && (
        <ul className="wa-warning">
          {gap.issues.map((s: string, i: number) => (
            <li key={i}>{s}</li>
          ))}
        </ul>
      )}
      <label className="wa-search">
        <Search size={15} />
        <input
          aria-label="筛选可绑定材料"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="筛选可绑定材料"
        />
      </label>
      <div
        className="wa-binding-list"
        role="group"
        aria-label={gap.title + "的材料"}
      >
        {catalogue
          .filter((r) =>
            (r.title + " " + r.kind)
              .toLowerCase()
              .includes(query.toLowerCase()),
          )
          .map((r) => {
            const key = r.type + ":" + r.id;
            return (
              <label key={key}>
                <input
                  type="checkbox"
                  checked={bindings.includes(key)}
                  onChange={(e) =>
                    setBindings((s) =>
                      e.target.checked
                        ? [...s, key]
                        : s.filter((k) => k !== key),
                    )
                  }
                />
                <span>
                  {r.title}
                  <small>
                    {r.type === "evidence" ? "已登记证据" : "原件"} · {r.kind}
                  </small>
                </span>
              </label>
            );
          })}
        {bindings
          .filter((k) => !catalogueKeys.has(k))
          .map((k) => (
            <label key={k}>
              <input
                type="checkbox"
                checked
                onChange={() => setBindings((s) => s.filter((v) => v !== k))}
              />
              <span>历史绑定 / 当前列表外：{k}</span>
            </label>
          ))}
      </div>
      <label className="wa-form">
        核对说明
        <textarea
          maxLength={4000}
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="说明哪些完成条件已满足、仍有哪些限制"
        />
      </label>
      <div className="wa-toolbar">
        <Button disabled={busy} onClick={() => void save(false)}>
          保存绑定
        </Button>
        {gap.origin === "manual" ? (
          <Button
            variant="primary"
            disabled={busy || !bindings.length || !note.trim()}
            onClick={() => void save(true)}
          >
            <CheckCircle2 size={15} />
            核对并确认满足
          </Button>
        ) : (
          <Button
            disabled={busy || !gap.bindings.length}
            onClick={async () => {
              const result = await run(
                () =>
                  send(
                    endpoint(
                      pid,
                      "gaps/" + encodeURIComponent(gap.id) + "/plan-candidate",
                    ),
                    { expected_stamp: gap.stamp },
                  ),
                "已生成补充材料的方案候选，请在全文方案中核验并采用",
              );
              if (result) openLocation(pid, { page: "outline" });
            }}
          >
            生成方案候选
          </Button>
        )}
        <Button onClick={() => openLocation(pid, { page: "materials" })}>
          查找原件
        </Button>
      </div>
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
    </article>
  );
}
