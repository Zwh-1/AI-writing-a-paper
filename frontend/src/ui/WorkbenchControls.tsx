import { stateLabel } from "../core/presentation";
import { type ReactNode } from "react";
import { BookOpen, X } from "lucide-react";

export function Button({
  children,
  onClick,
  variant = "",
  disabled = false,
  type = "button",
  className = "",
}: {
  children: ReactNode;
  onClick?: () => void;
  variant?: string;
  disabled?: boolean;
  type?: "button" | "submit";
  className?: string;
}) {
  return (
    <button
      type={type}
      className={`btn ${variant} ${className}`}
      onClick={onClick}
      disabled={disabled}
    >
      {children}
    </button>
  );
}

export function Badge({ value, tone }: { value: string; tone?: string }) {
  return (
    <span
      className={`badge ${tone ?? (["succeeded", "ready", "reviewed", "confirmed", "pass", "human_confirmed", "acknowledged"].includes(value) ? "green" : ["failed", "fail", "outcome_unknown"].includes(value) ? "red" : ["running", "queued", "candidate", "unreviewed", "unknown", "pending"].includes(value) ? "amber" : "")}`}
    >
      {stateLabel[value] ?? value}
    </span>
  );
}

export function Empty({
  title,
  detail,
  children,
}: {
  title: string;
  detail?: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      <BookOpen size={32} />
      <h3>{title}</h3>
      {detail && <p>{detail}</p>}
      {children}
    </div>
  );
}

export function Modal({
  title,
  children,
  onClose,
  wide = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  wide?: boolean;
}) {
  return (
    <div
      className="overlay"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <section className={`modal ${wide ? "wide" : ""}`} role="dialog" aria-modal="true" aria-label={title}>
        <header>
          <h2>{title}</h2>
          <button className="icon-button" onClick={onClose} aria-label="关闭窗口">
            <X size={19} />
          </button>
        </header>
        <div className="modal-body">{children}</div>
      </section>
    </div>
  );
}

export function Field({
  label,
  children,
  hint,
}: {
  label: string;
  children: ReactNode;
  hint?: string;
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <small>{hint}</small>}
    </label>
  );
}

export function JsonDetail({ value }: { value: unknown }) {
  return <pre className="technical">{JSON.stringify(value, null, 2)}</pre>;
}
