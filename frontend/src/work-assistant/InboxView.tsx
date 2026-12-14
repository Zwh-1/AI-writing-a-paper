import { useEffect, useRef, useState } from "react";
import { Check, FolderInput, Sparkles, Upload } from "lucide-react";
import { useApp } from "../core/WorkbenchContext";
import { useLoad } from "../core/useResource";
import { Button, Empty } from "../ui/WorkbenchControls";
import MaterialUploadDialog from "../materials/MaterialUploadDialog";
import { materialAccept, selectImportFiles } from "../materials/materialImport";
import {
  AssistantStatus,
  endpoint,
  api,
  send,
  roles,
  openLocation,
  useAssistantAction,
  type Row,
} from "./shared";

export default function InboxView() {
  const { pid, tick, act, taskOpen, refresh } = useApp();
  const [offset, setOffset] = useState(0);
  const resource = useLoad(
    endpoint(pid, "inbox?offset=" + offset + "&limit=30"),
    tick,
  );
  const sections = useLoad("/projects/" + pid + "/sections", tick);
  const [decisions, setDecisions] = useState<Record<string, Row>>({});
  const [selected, setSelected] = useState<string[]>([]);
  const [upload, setUpload] = useState(false);
  const [drag, setDrag] = useState(false);
  const [progress, setProgress] = useState("");
  const input = useRef<HTMLInputElement>(null);
  const { busy, error, run } = useAssistantAction();
  useEffect(() => {
    setDecisions({});
    setSelected([]);
  }, [resource.data, pid]);
  const rows: Row[] = resource.data?.items || [];
  const decision = (r: Row) =>
    decisions[r.file_id] || {
      file_id: r.file_id,
      role: r.role,
      section_ids: r.section_ids,
      expected_stamp: r.stamp,
      note: "",
    };
  const patch = (r: Row, values: Row) =>
    setDecisions((d) => ({ ...d, [r.file_id]: { ...decision(r), ...values } }));
  const classify = async (model: boolean) => {
    const result = await run(
      () =>
        send(endpoint(pid, "inbox/classify"), { file_ids: selected, model }),
      model ? "模型分类任务已提交" : "本地建议已更新",
    );
    resource.reload();
    if (result?.task) void taskOpen(result.task);
  };
  const importFiles = async (files: File[]) => {
    const chosen = selectImportFiles(files, false);
    if (!chosen.ready.length) {
      setProgress("没有可导入的资料。支持 PDF、Word、图片、文本、表格等格式。");
      return;
    }
    await run(async () => {
      const failures: string[] = [];
      let count = 0;
      for (const [i, file] of chosen.ready.entries()) {
        setProgress(
          "正在导入 " +
            (i + 1) +
            " / " +
            chosen.ready.length +
            "：" +
            file.name,
        );
        const form = new FormData();
        form.set("file", file, file.name);
        form.set("role", "research");
        try {
          await api("/projects/" + pid + "/files", {
            method: "POST",
            body: form,
          });
          count++;
        } catch (e) {
          failures.push(
            file.name + "：" + (e instanceof Error ? e.message : "导入失败"),
          );
        }
      }
      setProgress(
        "已导入 " +
          count +
          " 份，跳过 " +
          chosen.skipped.length +
          " 份。" +
          (failures.length
            ? "失败：" + failures.join("；")
            : "解析完成后可更新分类建议。"),
      );
      refresh();
      resource.reload();
    }, "");
  };
  return (
    <div className="wa-stack">
      <section
        className={"wa-drop " + (drag ? "is-dragging" : "")}
        onDragOver={(e) => {
          e.preventDefault();
          setDrag(true);
        }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDrag(false);
          if (!busy) void importFiles(Array.from(e.dataTransfer.files));
        }}
        aria-label="资料拖放区"
      >
        <FolderInput size={30} />
        <div>
          <h3>把资料放进智能收件箱</h3>
          <p>
            拖入文件，解析后推荐用途、关联章节与处理方式。确认后写入资料中心。
          </p>
        </div>
        <Button disabled={busy} onClick={() => input.current?.click()}>
          <Upload size={15} />
          选择文件
        </Button>
        <Button disabled={busy} onClick={() => setUpload(true)}>
          导入文件夹
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={materialAccept}
          hidden
          onChange={(e) => {
            const files = Array.from(e.target.files || []);
            e.target.value = "";
            void importFiles(files);
          }}
        />
      </section>
      {progress && (
        <p role="status" className="wa-note">
          {progress}
        </p>
      )}
      {error && (
        <p role="alert" className="error-text">
          {error}
        </p>
      )}
      <AssistantStatus resource={resource}>
        <div className="wa-toolbar">
          <label>
            <input
              type="checkbox"
              aria-label="选择本页全部资料"
              checked={!!rows.length && selected.length === rows.length}
              onChange={(e) =>
                setSelected(e.target.checked ? rows.map((r) => r.file_id) : [])
              }
            />
            本页全选
          </label>
          <span>
            已选 {selected.length} 份 / 共 {resource.data?.total || 0} 份
          </span>
          <Button
            disabled={busy || !selected.length}
            onClick={() => void classify(false)}
          >
            更新本地建议
          </Button>
          <Button
            disabled={busy || !selected.length}
            onClick={() => void classify(true)}
          >
            <Sparkles size={15} />
            模型辅助分类
          </Button>
          <Button
            variant="primary"
            disabled={busy || !selected.length}
            onClick={async () => {
              const result = await run(
                () =>
                  send(endpoint(pid, "inbox/confirm"), {
                    decisions: rows
                      .filter((r) => selected.includes(r.file_id))
                      .map(decision),
                  }),
                "所选资料用途已确认",
              );
              if (result) resource.reload();
            }}
          >
            <Check size={15} />
            批量确认
          </Button>
        </div>
        <p className="muted">
          本地建议不使用模型。模型分类会按现有接口与预算计费，原文禁止外发的资料可使用本地分类。
        </p>
        {!rows.length && (
          <Empty
            title="收件箱还没有资料"
            detail="拖入原件或导入文件夹开始整理。"
          />
        )}
        <div className="wa-stack">
          {rows.map((r) => {
            const d = decision(r);
            return (
              <article className="wa-card" key={r.file_id}>
                <div className="wa-line">
                  <label className="wa-file-heading">
                    <input
                      type="checkbox"
                      checked={selected.includes(r.file_id)}
                      aria-label={"选择" + r.name}
                      onChange={(e) =>
                        setSelected((s) =>
                          e.target.checked
                            ? [...s, r.file_id]
                            : s.filter((id) => id !== r.file_id),
                        )
                      }
                    />
                    <strong>{r.name}</strong>
                  </label>
                  <span className={"wa-pill " + (r.confirmed ? "success" : "")}>
                    {r.confirmed
                      ? "已确认用途"
                      : r.method === "model"
                        ? "模型建议"
                        : "待确认"}
                  </span>
                </div>
                <p>{r.reason}</p>
                {r.fallback_reason && (
                  <p className="wa-warning">{r.fallback_reason}</p>
                )}
                <div className="wa-form-grid">
                  <label>
                    资料用途
                    <select
                      value={d.role}
                      onChange={(e) => patch(r, { role: e.target.value })}
                    >
                      {Object.entries(roles).map(([key, label]) => (
                        <option key={key} value={key}>
                          {label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    关联章节
                    <select
                      multiple
                      value={d.section_ids}
                      aria-label={r.name + "关联章节"}
                      onChange={(e) =>
                        patch(r, {
                          section_ids: Array.from(
                            e.target.selectedOptions,
                            (o) => o.value,
                          ),
                        })
                      }
                    >
                      {(sections.data || []).map((s: Row) => (
                        <option key={s.id} value={s.id}>
                          {s.title}
                        </option>
                      ))}
                    </select>
                    <small>可多选，作为整理提示。</small>
                  </label>
                </div>
                <p className="muted">
                  建议处理：{r.processing} ·{" "}
                  {r.status === "queued"
                    ? "等待解析"
                    : r.status === "parsing"
                      ? "正在解析"
                      : "可查看原件"}
                </p>
                <div className="actions">
                  <Button
                    onClick={() =>
                      openLocation(pid, {
                        page: "materials",
                        fileId: r.file_id,
                      })
                    }
                  >
                    查看原文
                  </Button>
                  {d.role === "supervisor" && (
                    <Button
                      onClick={() =>
                        openLocation(pid, {
                          page: "overview",
                          view: "assistant",
                          productType: "mentor",
                          fileId: r.file_id,
                        })
                      }
                    >
                      拆分导师意见
                    </Button>
                  )}
                </div>
              </article>
            );
          })}
        </div>
        <div className="wa-toolbar">
          <Button
            disabled={!offset}
            onClick={() => setOffset((v) => Math.max(0, v - 30))}
          >
            上一页
          </Button>
          <span>第 {Math.floor(offset / 30) + 1} 页</span>
          <Button
            disabled={offset + 30 >= (resource.data?.total || 0)}
            onClick={() => setOffset((v) => v + 30)}
          >
            下一页
          </Button>
        </div>
      </AssistantStatus>
      {upload && (
        <MaterialUploadDialog
          pid={pid}
          act={act}
          onClose={() => {
            setUpload(false);
            resource.reload();
          }}
        />
      )}
    </div>
  );
}
