import { useApp } from "../core/WorkbenchContext";
import ProjectWorkspaceNavigation from "../workspace/ProjectWorkspaceNavigation";
import { type ReactNode } from "react";

export function PageTitle({
  eyebrow,
  title,
  description,
  actions,
  workspace,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
  workspace?: string;
}) {
  const { setPage } = useApp();
  return (
    <><div className="page-title">
      <div>
        <div className="eyebrow">{eyebrow ?? "PAPER WORKBENCH"}</div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      <div className="actions">{actions}</div>
    </div>{workspace && <ProjectWorkspaceNavigation page={workspace} onNavigate={setPage} />}</>
  );
}

export function WorkspaceLoading({ page, message }: { page: string; message: string }) {
  const { setPage } = useApp();
  return <><ProjectWorkspaceNavigation page={page} onNavigate={setPage} /><p role="status">{message}</p></>;
}
