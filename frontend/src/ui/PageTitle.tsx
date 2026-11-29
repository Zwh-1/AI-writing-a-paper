import { type ReactNode } from "react";
import ResourceState from "./ResourceState";
export function PageTitle({
  title,
  description,
  actions,
}: {
  eyebrow?: string;
  title: string;
  description?: string;
  actions?: ReactNode;
  workspace?: string;
}) {
  return (
    <div className="page-title">
      <div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </div>
  );
}
export function WorkspaceLoading({
  page,
  message,
}: {
  page: string;
  message: string;
}) {
  return (
    <section className="workspace-loading" data-loading-page={page}>
      <ResourceState loading label={message} />
    </section>
  );
}
