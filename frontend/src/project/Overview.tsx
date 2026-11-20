import { PageTitle } from "../ui/PageTitle";
import { useLoad } from "../core/useResource";
import { Button, Empty, Modal } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, kinds } from "../core/presentation";
import ResearchBriefEditor from "./ResearchBriefEditor";
import PaperFrontmatter from "./PaperFrontmatter";
import { ReadinessPanel } from "../Completion";
import { useState } from "react";
import { FolderOpen, ShieldCheck, PenLine, FlaskConical, ClipboardCheck, ArrowUpRight, ArrowRight, ChevronRight, Check, AlertTriangle } from "lucide-react";
import { send } from "../client";

export default function Overview() {
  const { project, pid, tick, setPage, act, archiveProject, refresh } = useApp();
  const [editing, setEditing] = useState(false);
  const { data: sections } = useLoad("/projects/" + pid + "/sections", tick);
  const stats = project.stats ?? {};
  const steps: [string, string, boolean][] = [
    ["materials", "整理资料", stats.files > 0],
    ["rules", "确认论文规则", !!project.rule_package_id],
    ["outline", "规划章节", stats.sections > 0],
    ["editor", "逐节写作", project.word_count > 0],
    ["review", "核查与交付", false],
  ];
  return (
    <>
      <PageTitle
        eyebrow="YOUR RESEARCH, IN ONE PLACE"
        title="把研究，写成有依据的论文。"
        description="先厘清要求与材料，再一步步完成论证、修改与交付。"
        actions={
          <>
            <Button onClick={archiveProject}>归档项目</Button>
            <Button onClick={() => setEditing(true)}>
              <PenLine size={15} />
              编辑研究简报
            </Button>
          </>
        }
      />
      <section className="hero">
        <div className="hero-content">
          <span className="hero-kicker">
            <span className="status-dot" />
            当前研究项目
          </span>
          <h2>{project.title}</h2>
          <p>
            {project.brief?.question ||
              "还没有填写研究问题。先用一句话说明：这篇论文具体要解决什么问题？"}
          </p>
          <div className="hero-tags">
            <span>{kinds[project.paper_type] ?? "研究论文"}</span>
            <span>目标 {Number(project.target_words).toLocaleString()} 字</span>
            <span>
              {project.rule_package_id ? "已加载生效规则包" : "论文规则待确认"}
            </span>
          </div>
          <Button
            variant="primary"
            onClick={() =>
              setPage(project.rule_package_id ? "editor" : "materials")
            }
          >
            {project.rule_package_id ? "进入写作工作台" : "开始整理资料"}
            <ArrowUpRight size={16} />
          </Button>
        </div>
        <div className="hero-visual">
          <div className="paper-sheet back" />
          <div className="paper-sheet">
            <div className="paper-seal">研</div>
            <div className="paper-line title" />
            <div className="paper-line short" />
            <div className="paper-section">01 / 研究与依据</div>
            {[1, 2, 3, 4, 5].map((i) => (
              <div key={i} className={`paper-line l${i}`} />
            ))}
            <div className="paper-citation">
              <Check size={13} />
              每一处依据，都有来处
            </div>
            <div className="paper-line" />
            <div className="paper-line short" />
          </div>
        </div>
      </section>
      <div className="metric-grid">
        {[
          [FolderOpen, "资料文件", stats.files ?? 0, "原件与版本保存在本机"],
          [
            ShieldCheck,
            "论文规则",
            stats.rules ?? 0,
            project.rule_package_id ? "已有生效规则包" : "等待整理与确认",
          ],
          [
            PenLine,
            "已写篇幅",
            (project.word_count ?? 0).toLocaleString(),
            "中文字符与英文单词合计",
          ],
          [FlaskConical, "研究事实", stats.facts ?? 0, "区分计划、实现与测量"],
        ].map(([Icon, label, value, detail]: any) => (
          <div className="metric-card" key={label}>
            <div className="metric-top">
              <span>{label}</span>
              <Icon size={19} />
            </div>
            <strong>{value}</strong>
            <small>{detail}</small>
          </div>
        ))}
      </div>
      <ReadinessPanel pid={pid} tick={tick} act={act} />
      <PaperFrontmatter key={pid} pid={pid} tick={tick} onChanged={refresh} />
      <div className="two-col">
        <section className="panel">
          <div className="section-heading">
            <h2>论文进程</h2>
            <span>按研究节奏推进</span>
          </div>
          <div className="steps">
            {steps.map(([id, label, done], i) => (
              <button key={String(id)} onClick={() => setPage(id)}>
                <span className={`step-number ${done ? "done" : ""}`}>
                  {done ? <Check size={16} /> : i + 1}
                </span>
                <div>
                  <strong>{label}</strong>
                  <small>{done ? "已具备基础材料" : "待完成"}</small>
                </div>
                <ChevronRight size={16} />
              </button>
            ))}
          </div>
        </section>
        <section className="panel">
          <div className="section-heading">
            <h2>接下来值得关注</h2>
            <span>缺口与复查</span>
          </div>
          {!project.rule_package_id && (
            <div className="notice">
              <ShieldCheck size={20} />
              <div>
                <strong>先发布适用的论文规则</strong>
                <p>
                  从 PPT 和规范中整理要求，核对冲突后，后续每次写作自动加载。
                </p>
                <button
                  className="text-button"
                  onClick={() => setPage("rules")}
                >
                  前往规则中心
                  <ArrowRight size={14} />
                </button>
              </div>
            </div>
          )}
          {sections
            ?.filter((s: Row) => s.stale)
            .slice(0, 3)
            .map((s: Row) => (
              <div className="notice" key={s.id}>
                <AlertTriangle size={18} />
                <div>
                  <strong>{s.title}</strong>
                  <p>{s.stale_reason}</p>
                </div>
              </div>
            ))}
          {project.findings?.slice(0, 3).map((f: Row) => (
            <div className="notice" key={f.id}>
              <ClipboardCheck size={18} />
              <div>
                <p>{f.message}</p>
              </div>
            </div>
          ))}
          {project.rule_package_id &&
            !project.findings?.length &&
            !sections?.some((s: Row) => s.stale) && (
              <Empty
                title="继续积累你的研究内容"
                detail="记录真实成果，再从材料充分的章节开始写作。"
              />
            )}
        </section>
      </div>
      {editing && (
        <Modal
          title="研究简报与项目信息"
          wide
          onClose={() => setEditing(false)}
        >
          <ResearchBriefEditor key={pid} project={project}
            onSave={async (data) => {
              const d = await act(
                () => send("/projects/" + pid, data, "PATCH"),
                "研究简报已保存，相关章节将提示复查",
              );
              if (d) setEditing(false);
              return !!d;
            }}
          />
        </Modal>
      )}
    </>
  );
}
