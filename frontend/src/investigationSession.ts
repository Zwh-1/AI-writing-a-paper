import type { Row } from "./workspace/types";

/** Older sessions may omit optional fields; keep every reader on one shape. */
export function normalizeInvestigation(session: Row): Row {
  const data = session.data && typeof session.data === "object" && !Array.isArray(session.data)
    ? session.data : {};
  return {
    ...session,
    data: {
      ...data,
      topic: typeof data.topic === "string" ? data.topic : "",
      goal: typeof data.goal === "string" ? data.goal : "quick_write",
      section_id: typeof data.section_id === "string" ? data.section_id : null,
      file_ids: Array.isArray(data.file_ids) ? data.file_ids : [],
    },
    tasks: Array.isArray(session.tasks) ? session.tasks : [],
  };
}
