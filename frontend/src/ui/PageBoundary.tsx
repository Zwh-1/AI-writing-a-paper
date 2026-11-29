import { Component, type ErrorInfo, type ReactNode } from "react";
import { AlertTriangle, RotateCw } from "lucide-react";
export default class PageBoundary extends Component<
  { children: ReactNode; page: string; onHome: () => void },
  { error: string }
> {
  state = { error: "" };
  static getDerivedStateFromError(error: Error) {
    return { error: error.message || "页面暂时不可用" };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("工作区打开失败", error, info.componentStack);
  }
  componentDidUpdate(
    previous: Readonly<{
      children: ReactNode;
      page: string;
      onHome: () => void;
    }>,
  ) {
    if (previous.page !== this.props.page && this.state.error)
      this.setState({ error: "" });
  }
  render() {
    if (!this.state.error) return this.props.children;
    const moduleError =
      /dynamically imported|chunk|module script|Loading CSS/i.test(
        this.state.error,
      );
    return (
      <section className="page-recovery" role="alert">
        <AlertTriangle size={30} />
        <h1>此页面暂时无法打开</h1>
        <p>
          {moduleError
            ? "页面资源可能已更新。重新加载后会恢复当前项目和页面地址。"
            : "可以返回项目概览，或重新加载当前页面。后台任务请在任务中心核对。"}
        </p>
        <div className="actions">
          <button
            className="btn primary"
            onClick={() => window.location.reload()}
          >
            <RotateCw size={16} />
            重新加载页面
          </button>
          <button className="btn" onClick={this.props.onHome}>
            返回项目概览
          </button>
        </div>
        <details>
          <summary>查看错误详情</summary>
          <pre>{this.state.error}</pre>
        </details>
      </section>
    );
  }
}
