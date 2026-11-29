import { AlertCircle, LoaderCircle, RefreshCw } from "lucide-react";
export default function ResourceState({
  loading,
  error,
  onRetry,
  label = "正在读取内容…",
}: {
  loading?: boolean;
  error?: string;
  onRetry?: () => void;
  label?: string;
}) {
  if (error)
    return (
      <div className="resource-state resource-error" role="alert">
        <AlertCircle size={20} />
        <div>
          <strong>暂时无法读取内容</strong>
          <p>{error}</p>
        </div>
        {onRetry && (
          <button type="button" className="btn" onClick={onRetry}>
            <RefreshCw size={15} />
            重新读取
          </button>
        )}
      </div>
    );
  if (!loading) return null;
  return (
    <div className="resource-state" role="status" aria-live="polite">
      <LoaderCircle size={18} className="spin" />
      <span>{label}</span>
      <div className="resource-skeleton" aria-hidden="true">
        <i />
        <i />
        <i />
      </div>
    </div>
  );
}
