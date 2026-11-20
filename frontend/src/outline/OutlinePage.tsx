import { useApp } from "../core/WorkbenchContext";
import ProjectWorkspaceNavigation from "../workspace/ProjectWorkspaceNavigation";
import OutlineWorkspace from "./OutlineWorkspace";

export default function Outline() {
  const { pid, tick, act, setPage } = useApp();
  return (
    <OutlineWorkspace
      key={pid}
      pid={pid}
      tick={tick}
      act={act}
      navigation={<ProjectWorkspaceNavigation page="outline" onNavigate={setPage} />}
      onWrite={(sectionId) => {
        localStorage.setItem("paper_section", sectionId);
        setPage("editor");
      }}
    />
  );
}
