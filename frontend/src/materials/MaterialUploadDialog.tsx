import { useRef, useState } from "react";
import { FolderOpen, LoaderCircle, Upload } from "lucide-react";
import { api } from "../client";
import WorkspaceDialog from "../workspace/WorkspaceDialog";
import { materialRoles, type WorkspaceAction } from "../workspace/types";
import {
  materialAccept,
  materialPath,
  selectImportFiles,
} from "./materialImport";

type Failure = { file: File; message: string };
type ImportReport = { imported: number; skipped: number; failures: Failure[] };

export default function MaterialUploadDialog({
  pid,
  act,
  onClose,
}: {
  pid: string;
  act: WorkspaceAction;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [advanced, setAdvanced] = useState(false);
  const [report, setReport] = useState<ImportReport | null>(null);
  const [progress, setProgress] = useState({ done: 0, total: 0, path: "" });
  const lock = useRef(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const { ready, skipped } = selectImportFiles(files, advanced);
  const choose = (input: HTMLInputElement) => {
    const selected = Array.from(input.files ?? []);
    if (selected.length) {
      setFiles(selected);
      setReport(null);
      setError("");
    }
    input.value = "";
  };
  return (
    <WorkspaceDialog title="添加项目资料" onClose={onClose} busy={busy}>
      <form
        className="material-upload-form"
        onSubmit={async (event) => {
          event.preventDefault();
          if (lock.current || !ready.length) return;
          const settings = new FormData(event.currentTarget);
          lock.current = true;
          setBusy(true);
          setError("");
          setReport(null);
          setProgress({ done: 0, total: ready.length, path: "" });
          try {
            const result = await act(async () => {
              const failures: Failure[] = [];
              let imported = 0;
              for (const [index, file] of ready.entries()) {
                setProgress({
                  done: index,
                  total: ready.length,
                  path: materialPath(file),
                });
                const form = new FormData();
                for (const [key, value] of settings) form.append(key, value);
                form.set("file", file, file.name);
                try {
                  await api(`/projects/${pid}/files`, {
                    method: "POST",
                    body: form,
                  });
                  imported++;
                } catch (cause) {
                  failures.push({
                    file,
                    message:
                      cause instanceof Error
                        ? cause.message
                        : "导入失败，请重试",
                  });
                }
                setProgress({
                  done: index + 1,
                  total: ready.length,
                  path: materialPath(file),
                });
              }
              return { imported, skipped: skipped.length, failures };
            }, "");
            if (result) {
              setReport(result);
              setFiles(result.failures.map((failure: Failure) => failure.file));
              if (files.length === 1 && !report && result.imported === 1)
                onClose();
            } else {
              setError("导入未完成，请检查提示后重试。");
            }
          } catch (cause) {
            setError(
              cause instanceof Error ? cause.message : "导入未完成，请重试。",
            );
          } finally {
            lock.current = false;
            setBusy(false);
          }
        }}
      >
        <div className="material-upload-file">
          <Upload size={27} />
          <strong>选择需要整理的原件或文件夹</strong>
          <span>
            文件夹内的子目录会一并读取，导入后按托管设置继续解析、总结和归类。
          </span>
          <div className="material-upload-pickers">
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => fileInput.current?.click()}
            >
              <Upload size={16} />
              选择文件（可多选）
            </button>
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => folderInput.current?.click()}
            >
              <FolderOpen size={16} />
              选择文件夹
            </button>
          </div>
          <input
            ref={fileInput}
            aria-label="选择文件"
            type="file"
            multiple
            accept={materialAccept}
            hidden
            disabled={busy}
            onChange={(event) => choose(event.currentTarget)}
          />
          <input
            ref={(node) => {
              folderInput.current = node;
              node?.setAttribute("webkitdirectory", "");
            }}
            aria-label="选择文件夹"
            type="file"
            multiple
            hidden
            disabled={busy}
            onChange={(event) => choose(event.currentTarget)}
          />
          <span>
            支持
            PDF、Word、PPTX、TXT、Markdown、CSV、XLSX、BIB、RIS、JSON；单个文件不超过
            120 MB。
          </span>
        </div>
        {files.length > 0 && !busy && (
          <div className="material-upload-selection">
            <p role="status">
              已选择 {files.length} 个文件，可导入 {ready.length} 个
              {skipped.length > 0 ? `，将跳过 ${skipped.length} 个` : ""}。
            </p>
            {ready.length > 0 && (
              <details>
                <summary>查看待导入文件（{ready.length}）</summary>
                <ul>
                  {ready.slice(0, 100).map((file, index) => (
                    <li key={index}>{materialPath(file)}</li>
                  ))}
                </ul>
                {ready.length > 100 && (
                  <p>另有 {ready.length - 100} 个文件，将一并导入。</p>
                )}
              </details>
            )}
            {skipped.length > 0 && (
              <details>
                <summary>查看跳过原因（{skipped.length}）</summary>
                <ul>
                  {skipped.slice(0, 100).map((item, index) => (
                    <li key={index}>
                      {item.path}：{item.reason}
                    </li>
                  ))}
                </ul>
                {skipped.length > 100 && (
                  <p>另有 {skipped.length - 100} 个文件不符合导入条件。</p>
                )}
              </details>
            )}
          </div>
        )}
        <label className="field">
          <span>原件识别方式</span>
          <select
            name="advanced_parsing"
            value={String(advanced)}
            onChange={(event) => setAdvanced(event.target.value === "true")}
            disabled={busy}
            aria-label="原件识别方式"
          >
            <option value="false">标准本地解析与 OCR</option>
            <option value="true">
              使用已配置的高级解析服务（PDF、PPTX、DOCX）
            </option>
          </select>
        </label>
        <p className="muted">
          本批文件统一使用下方用途与权限。高级解析完成后，在资料库“原文核对”预览并采用，后续规则整理、归纳和写作将使用该版本。
        </p>
        <details className="workspace-details">
          <summary>
            <strong>用途与使用权限</strong>
            <span>按需调整</span>
          </summary>
          <label className="field">
            <span>资料用途</span>
            <select name="role" defaultValue="rules" disabled={busy}>
              {Object.entries(materialRoles).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>允许模型读取的范围</span>
            <select
              name="egress"
              defaultValue="selected_content"
              disabled={busy}
            >
              <option value="selected_content">允许按任务发送选定片段</option>
              <option value="local_only">仅在本地使用</option>
              <option value="allowed">允许按任务使用</option>
            </select>
          </label>
        </details>
        {busy && (
          <div
            className="material-upload-progress"
            role="status"
            aria-live="polite"
          >
            <p>
              正在导入 {progress.done} / {progress.total}：{progress.path}
            </p>
            <progress value={progress.done} max={progress.total} />
          </div>
        )}
        {report && (
          <div className="material-upload-report" role="status">
            <p>
              本次导入成功 {report.imported} 个，失败 {report.failures.length}{" "}
              个，跳过 {report.skipped} 个。
              {report.imported > 0 && "文件已保存，解析结果请在资料库查看。"}
            </p>
            {report.failures.length > 0 && (
              <>
                <p>可点击下方按钮仅重试失败文件。</p>
                <ul>
                  {report.failures.map((failure, index) => (
                    <li key={index}>
                      {materialPath(failure.file)}：{failure.message}
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        <div className="actions">
          <button
            className="btn"
            type="button"
            disabled={busy}
            onClick={onClose}
          >
            {report ? "完成" : "取消"}
          </button>
          <button
            className="btn primary"
            type="submit"
            disabled={busy || ready.length === 0}
          >
            {busy ? (
              <LoaderCircle className="spin" size={15} />
            ) : (
              <Upload size={15} />
            )}{" "}
            {busy
              ? `正在导入 ${progress.done}/${progress.total}`
              : report?.failures.length
                ? `重试失败文件（${ready.length}）`
                : ready.length > 1
                  ? `导入并解析（${ready.length}）`
                  : "导入并解析"}
          </button>
        </div>
      </form>
    </WorkspaceDialog>
  );
}
