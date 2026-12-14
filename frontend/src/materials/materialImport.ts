export const materialExtensions = [
  ".png",
  ".jpg",
  ".jpeg",
  ".webp",
  ".bmp",
  ".pptx",
  ".pdf",
  ".docx",
  ".doc",
  ".txt",
  ".md",
  ".csv",
  ".xlsx",
  ".bib",
  ".ris",
  ".json",
];
export const materialAccept = materialExtensions.join(",");
const advancedExtensions = new Set([".pdf", ".pptx", ".docx"]);

export function materialPath(file: File) {
  return file.webkitRelativePath || file.name;
}

export function selectImportFiles(files: readonly File[], advanced: boolean) {
  const ready: File[] = [];
  const skipped: { path: string; reason: string }[] = [];
  for (const file of files) {
    const path = materialPath(file);
    const extension = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
    const reason = !materialExtensions.includes(extension)
      ? "不支持的文件格式"
      : file.size === 0
        ? "文件为空"
        : file.size > 120 * 1024 * 1024
          ? "文件超过 120 MB"
          : advanced && !advancedExtensions.has(extension)
            ? "高级解析仅支持 PDF、PPTX、DOCX，可切换标准解析后导入"
            : "";
    if (reason) skipped.push({ path, reason });
    else ready.push(file);
  }
  return { ready, skipped };
}
