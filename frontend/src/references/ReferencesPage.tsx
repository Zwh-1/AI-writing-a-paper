import SourceViewer from "../materials/SourceViewer";
import { WorkspaceLoading } from "../ui/PageTitle";
import { useApp } from "../core/WorkbenchContext";
import { Suspense } from "react";
import { ReferencesWorkspace } from "../ui/workspaces";

export default function References() {
  const { pid, tick, act } = useApp();
  return (
    <Suspense fallback={<WorkspaceLoading page="references" message="正在打开文献与知识…" />}>
      <ReferencesWorkspace
        key={pid}
        pid={pid}
        tick={tick}
        act={act}
        renderSource={(file, onClose) => <SourceViewer file={file} onClose={onClose} />}
      />
    </Suspense>
  );
}
