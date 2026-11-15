type Row = Record<string, any>;
const maxAge = 24 * 60 * 60 * 1000;

export function readVisualSession(key: string): Row | null {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || "null");
    if (
      saved?.version !== 1 ||
      typeof saved.updatedAt !== "number" ||
      Date.now() - saved.updatedAt > maxAge ||
      !saved.target ||
      !saved.scope ||
      typeof saved.draft !== "string"
    )
      return null;
    if (
      ["title", "instruction", "explanation", "kind", "method"].some(
        (key) => typeof saved[key] !== "string",
      )
    )
      return null;
    return saved;
  } catch {
    return null;
  }
}

export function saveVisualSession(key: string, value: Row) {
  try {
    const text = JSON.stringify({
      ...value,
      version: 1,
      updatedAt: Date.now(),
    });
    if (text.length > 600000) return false;
    sessionStorage.setItem(key, text);
    return true;
  } catch {
    return false;
  }
}

export function clearVisualSession(key: string) {
  try {
    sessionStorage.removeItem(key);
  } catch {
    /* Editing still works with storage disabled. */
  }
}

export function visualNodes(spec: Row | null): Row[] {
  const list =
    spec?.nodes ||
    spec?.entities ||
    spec?.classes ||
    spec?.participants ||
    (Array.isArray(spec?.layers)
      ? spec.layers.flatMap((row: Row) =>
          Array.isArray(row?.components) ? row.components : [],
        )
      : []);
  return Array.isArray(list)
    ? list.filter(
        (row) =>
          row &&
          typeof row === "object" &&
          typeof row.id === "string" &&
          typeof row.label === "string",
      )
    : [];
}

export function parseVisualDraft(text: string): {
  spec: Row | null;
  error: string;
} {
  if (!text) return { spec: null, error: "" };
  try {
    const spec = JSON.parse(text);
    if (
      !spec ||
      typeof spec !== "object" ||
      Array.isArray(spec) ||
      typeof spec.kind !== "string"
    )
      throw new Error();
    const cell = (value: unknown) =>
      value === null ||
      typeof value === "string" ||
      (typeof value === "number" && Number.isFinite(value));
    if (
      (spec.title !== undefined && typeof spec.title !== "string") ||
      (spec.note !== undefined && typeof spec.note !== "string")
    )
      throw new Error();
    if (
      spec.kind === "three_line_table" &&
      (!Array.isArray(spec.headers) ||
        !spec.headers.length ||
        spec.headers.some((v: unknown) => typeof v !== "string") ||
        !Array.isArray(spec.rows) ||
        spec.rows.some(
          (row: unknown) =>
            !Array.isArray(row) ||
            row.length !== spec.headers.length ||
            row.some((v) => !cell(v)),
        ))
    )
      throw new Error();
    if (
      spec.layers &&
      (!Array.isArray(spec.layers) ||
        spec.layers.some((row: unknown) => !row || typeof row !== "object"))
    )
      throw new Error();
    return { spec, error: "" };
  } catch {
    return {
      spec: null,
      error: "结构格式暂不完整，请修正后保存；原图表保持已保存的版本。",
    };
  }
}

export function visualChanges(before: Row | null, after: Row | null): string[] {
  if (!before || !after) return [];
  const changes: string[] = [];
  if (before.title !== after.title)
    changes.push(`图题：${before.title || "空"} → ${after.title || "空"}`);
  if (before.kind === "three_line_table" && after.kind === before.kind) {
    if (before.rows.length !== after.rows.length)
      changes.push(`数据行：${before.rows.length} → ${after.rows.length}`);
    if (before.headers.length !== after.headers.length)
      changes.push(`列数：${before.headers.length} → ${after.headers.length}`);
    after.headers.forEach((value: string, ci: number) => {
      if (ci < before.headers.length && before.headers[ci] !== value)
        changes.push(`第${ci + 1}列表头：${before.headers[ci]} → ${value}`);
    });
    after.rows.forEach((row: string[], ri: number) =>
      row.forEach((value, ci) => {
        if (
          ri < before.rows.length &&
          ci < before.headers.length &&
          String(before.rows[ri][ci]) !== String(value)
        )
          changes.push(
            `第${ri + 1}行第${ci + 1}列：${before.rows[ri][ci]} → ${value}`,
          );
      }),
    );
    if ((before.note || "") !== (after.note || "")) changes.push("表注已修改");
  } else {
    const previous = new Map(
      visualNodes(before).map((node) => [node.id, node]),
    );
    for (const node of visualNodes(after)) {
      const old = previous.get(node.id);
      if (!old) changes.push(`新增节点：${node.label}`);
      else if (old.label !== node.label)
        changes.push(`节点文字：${old.label} → ${node.label}`);
      previous.delete(node.id);
    }
    previous.forEach((node) => changes.push(`删除节点：${node.label}`));
    if (
      JSON.stringify(before.edges || before.messages) !==
      JSON.stringify(after.edges || after.messages)
    )
      changes.push("连线或交互关系已修改");
    if (!changes.length && JSON.stringify(before) !== JSON.stringify(after))
      changes.push("图表结构细节已修改，可对照原图核对");
  }
  return changes;
}
