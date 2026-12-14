import { navigateWorkspace } from "../workspace/WorkspaceContext";
import ArchivedProjects from "../project/ArchivedProjects";
import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { useApp } from "../core/WorkbenchContext";
import ResearchSettings from "./ResearchSettings";
import ResearchSync from "./ResearchSync";
import RuntimeDiagnostics from "./RuntimeDiagnostics";
import SettingsWorkspace from "./SettingsWorkspace";
import PaperFrontmatter from "../project/PaperFrontmatter";
import { Suspense } from "react";
import { MCPWorkspace } from "../ui/workspaces";
import GptFallbackSettings from "../GptFallbackSettings";
import ImageGenerationSettings from "../ImageGenerationSettings";
import DeepSeekSettings from "../DeepSeekSettings";
import ExpenseLedger from "../ExpenseLedger";
import { FolderOpen, ShieldCheck, PenLine, Settings, FileText, Image, History, Sparkles, Activity, KeyRound } from "lucide-react";

export function ModelSettingsPage() {
  const { pid, refresh } = useApp();
  return <>
    <PageTitle title="模型与接口" description="统一管理写作、生图的服务地址、密钥与模型。" />
    <div className="preferences-intro"><KeyRound size={20} /><div><strong>先配置写作接口，再按需要添加备选和生图服务</strong><p>密钥加密保存在本机。保存配置与检测模型不会发起内容生成；计费测试由你手动执行。</p></div></div>
    <SettingsWorkspace key={pid || 'global'} compact sections={[
      { id: 'deepseek', label: 'DeepSeek 写作', description: '接口列表与当前模型', icon: PenLine, scope: '所有项目', content: <DeepSeekSettings onChanged={refresh} /> },
      { id: 'gpt', label: 'GPT 备选', description: '失败切换与图片输入', icon: ShieldCheck, scope: '所有项目', content: <GptFallbackSettings pid={pid} /> },
      { id: 'images', label: '图片生成', description: '生图专用接口与密钥', icon: Image, scope: '所有项目', content: <ImageGenerationSettings /> },
    ]} />
  </>;
}

export default function SettingsPage() {
  const { tick, pid, refresh } = useApp();
  const { data } = useLoad("/settings", tick);
  return (
    <>
      <PageTitle title="设置" description="按场景调整工作方式。模型地址与密钥在「模型与接口」管理。" />
      <SettingsWorkspace key={pid || 'global'} sections={[
        { id: 'images', label: '图片生成默认值', description: 'ChatGPT 优先与五次失败回退', keywords: '图片 生图 ChatGPT GPT 默认 失败 回退', icon: Image, scope: '所有项目 · 用于新任务', content: <ImageGenerationSettings /> },
        { id: 'writing', label: '写作与研究', description: '任务执行、取材与核验', keywords: 'AI 质量 检索 记忆 缓存 超时', icon: PenLine, scope: '所有项目 · 用于新任务', content: <><p className="settings-save-note">开关与选项修改后自动保存；需要单独保存的项目会显示保存按钮。</p><RuntimeDiagnostics pid={pid} view="preferences" /></> },
        { id: 'documents', label: '文档与绘图', description: '文献解析与 Python 运行', keywords: 'PDF OCR 识别 服务 Docker', icon: FileText, scope: '当前项目', content: pid ? <ResearchSettings pid={pid} area="documents" files={[]} onRefresh={async()=>{refresh();}} /> : <SettingsProjectNeeded /> },
        { id: 'frontmatter', label: '封面与声明', description: '论文导出时的包含选项', keywords: 'DOCX 封面 声明 导出 上传', icon: FileText, scope: '当前项目', content: pid ? <section className="panel"><h2>项目封面与声明</h2><p className="scope-note">文件与导出包含选项已集中到项目文件和排版页。</p><div className="actions"><button className="btn primary" onClick={() => navigateWorkspace(pid,{page:"overview",view:"files"})}>管理封面与声明文件</button><button className="btn" onClick={() => navigateWorkspace(pid,{page:"exports",view:"format"})}>设置导出包含选项</button></div></section> : <SettingsProjectNeeded /> },
        { id: 'tools', label: '外部工具', description: '服务连接、权限与额度', keywords: 'MCP API 接口 密钥 免费 授权', icon: Sparkles, scope: '当前项目', content: pid ? <Suspense fallback={<p>正在加载工具设置…</p>}><MCPWorkspace pid={pid} /></Suspense> : <SettingsProjectNeeded /> },
        { id: 'data', label: '数据与协作', description: '磁盘空间、记录与归档', keywords: '清理 缓存 存储 恢复 同步 图谱', icon: FolderOpen, scope: '本机与当前项目', content: <>{pid ? <><ResearchSettings pid={pid} area="storage" files={[]} onRefresh={async()=>{refresh();}} /><ResearchSync pid={pid} /></> : <SettingsProjectNeeded />}<ArchivedProjects showEmpty /></> },
        { id: 'expenses', label: '费用与账单', description: '调用费用、凭证与核对', keywords: '金额 预算 报价 币种', icon: History, scope: '当前项目', content: pid ? <ExpenseLedger pid={pid} tick={tick} onChanged={refresh} /> : <SettingsProjectNeeded /> },
        { id: 'about', label: '关于与诊断', description: '版本、运行状态与维护', keywords: '环境 路径 数据目录 错误 心跳', icon: Activity, scope: '当前设备', content: <>
      <div className="settings-layout">
        <section className="panel">
          <div className="section-heading"><h2>使用说明</h2><Settings size={17} /></div>
          <ol className="guide-list"><li>在左下方「模型与接口」管理服务商和密钥。</li><li>在「写作与研究」调整新任务的取材与核验方式。</li><li>在「数据与协作」清理缓存、导入记录或恢复归档项目。</li></ol>
          <div className="notice compact"><ShieldCheck size={18} /><p>原件在本机。API 调用会将选定资料发送给当前服务商，每份资料可设置为“仅限本地”。</p></div>
        </section>
        <section className="panel">
          <h3>本机环境</h3>
          <dl className="format-list">
            <div><dt>版本</dt><dd>{data?.version}</dd></div>
            <div><dt>密钥存储</dt><dd>{data?.credential.storage}</dd></div>
            <div><dt>文档渲染</dt><dd>{data?.renderer_available ? "可用" : "未安装"}</dd></div>
          </dl>
          <details><summary>数据目录</summary><code className="path-text">{data?.data_directory}</code></details>
        </section>
      </div>
      <RuntimeDiagnostics pid={pid} view="diagnostics" />
      </> },
      ]} />
    </>
  );
}

export function SettingsProjectNeeded() {
  return <div className="preferences-project-needed"><h3>先选择一个论文项目</h3><p>在左侧打开或新建项目后，即可管理这组设置。模型与接口与本机诊断可以直接使用。</p></div>;
}
