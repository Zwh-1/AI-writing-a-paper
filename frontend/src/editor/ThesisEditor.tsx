import MarkdownEditor from "./MarkdownEditor";
import "./thesisTables.css";
import { createPortal } from "react-dom";
import { useLoad } from "../core/useResource";
import { Button } from "../ui/WorkbenchControls";
import { useApp } from "../core/WorkbenchContext";
import { Row, parse } from "../core/presentation";
import SentenceLocator from "../SentenceLocator";
import type { ViewMutationRecord } from "@tiptap/pm/view";
import EditorTools from "./EditorTools";
import { InlineMath, CommentRanges } from "./EditorExtensions";
import katex from "katex";
import { useState, useEffect, useRef } from "react";
import { useEditor, EditorContent } from "@tiptap/react";
import { Node, Extension, mergeAttributes } from "@tiptap/core";
import StarterKit from "@tiptap/starter-kit";
import { Table, TableView } from "@tiptap/extension-table";
import TableRow from "@tiptap/extension-table-row";
import TableHeader from "@tiptap/extension-table-header";
import TableCell from "@tiptap/extension-table-cell";
import {
  Check,
  Image,
  LockKeyhole,
  Sparkles,
  AlertTriangle,
  Save,
  Bold,
  Italic,
  Heading2,
  List,
  Quote,
  Link,
  Table2,
} from "lucide-react";
import { LockedNodes } from "../editorLocks";
import { registerWriter, downloadDraft } from "./saveCoordinator";
import { apiUrl, api, send } from "../client";
import type { RevisionRecord } from "../api/domain.generated";

const StableIds = Extension.create({
  name: "stableIds",
  addGlobalAttributes() {
    return [
      {
        types: [
          "paragraph",
          "heading",
          "blockquote",
          "codeBlock",
          "table",
          "tableRow",
          "tableCell",
          "tableHeader",
          "bulletList",
          "orderedList",
          "listItem",
          "citation",
        ],
        attributes: {
          sourceIds: { default: [], renderHTML: () => ({}) },
          sourceRefs: { default: [], renderHTML: () => ({}) },
          factIds: { default: [], renderHTML: () => ({}) },
          evidenceIds: { default: [], renderHTML: () => ({}) },
          knowledgeUnitIds: { default: [], renderHTML: () => ({}) },
          documentReadingIds: { default: [], renderHTML: () => ({}) },
          knowledgeClaimIds: { default: [], renderHTML: () => ({}) },
          wikiVersionIds: { default: [], renderHTML: () => ({}) },
          wikiBlockIds: { default: [], renderHTML: () => ({}) },
          claimEvidence: { default: [], renderHTML: () => ({}) },
          claimMapping: { default: null, renderHTML: () => ({}) },
          describesFigureId: {
            default: "",
            parseHTML: (e: HTMLElement) =>
              e.getAttribute("data-describes-figure") || "",
            renderHTML: (a: Row) =>
              a.describesFigureId
                ? { "data-describes-figure": a.describesFigureId }
                : {},
          },
          nodeId: {
            default: null,
            parseHTML: (e: HTMLElement) => e.getAttribute("data-node-id"),
            renderHTML: (a: Row) =>
              a.nodeId ? { "data-node-id": a.nodeId } : {},
          },
        },
      },
    ];
  },
});

const Citation = Node.create({
  name: "citation",
  inline: true,
  group: "inline",
  atom: true,
  addAttributes() {
    return {
      citationId: {
        default: "",
        parseHTML: (e: HTMLElement) => e.getAttribute("data-citation") || "",
      },
      nodeId: {
        default: null,
        parseHTML: (e: HTMLElement) => e.getAttribute("data-node-id"),
      },
    };
  },
  parseHTML() {
    return [{ tag: "span[data-citation]" }];
  },
  renderHTML({ HTMLAttributes }) {
    return [
      "span",
      mergeAttributes(HTMLAttributes, {
        "data-citation": HTMLAttributes.citationId,
        class: "citation-node",
      }),
      citationLabels[HTMLAttributes.citationId]
        ? `[${citationLabels[HTMLAttributes.citationId]}]`
        : "[引用待核对]",
    ];
  },
  addNodeView() {
    return ({ node }) => {
      let current = node;
      const dom = document.createElement("span");
      dom.className = "citation-node";
      dom.contentEditable = "false";
      const sync = () => {
        dom.textContent = citationLabels[current.attrs.citationId]
          ? `[${citationLabels[current.attrs.citationId]}]`
          : "[引用待核对]";
        dom.dataset.citation = current.attrs.citationId;
        dom.dataset.nodeId = current.attrs.nodeId || "";
        dom.title =
          citationTitles[current.attrs.citationId] || "文献信息待核对";
      };
      sync();
      window.addEventListener("paper-reference-index", sync);
      return {
        dom,
        update(next: any) {
          if (next.type.name !== "citation") return false;
          current = next;
          sync();
          return true;
        },
        ignoreMutation: () => true,
        destroy() {
          window.removeEventListener("paper-reference-index", sync);
        },
      };
    };
  },
});

let citationLabels: Record<string, number> = {};

let citationTitles: Record<string, string> = {};

let artifactImages: Record<string, string> = {};

let figureLabels: Record<string, string> = {};

let activeFigureSection = "";

export function figureReferenceLabel(attrs: Row) {
  if (attrs.targetSectionId)
    return figureLabels[attrs.targetSectionId + ":" + attrs.targetId];
  const matches = Object.entries(figureLabels).filter(
    ([key]) => key.includes(":") && key.endsWith(":" + attrs.targetId),
  );
  return matches.length === 1 ? matches[0][1] : undefined;
}

const CrossReference = Node.create({
  name: "crossReference",
  inline: true,
  group: "inline",
  atom: true,
  addAttributes() {
    return {
      targetId: {
        default: "",
        parseHTML: (e: HTMLElement) =>
          e.getAttribute("data-figure-reference") || "",
      },
      targetSectionId: {
        default: "",
        parseHTML: (e: HTMLElement) =>
          e.getAttribute("data-target-section") || "",
      },
      nodeId: {
        default: null,
        parseHTML: (e: HTMLElement) => e.getAttribute("data-node-id"),
      },
    };
  },
  parseHTML() {
    return [{ tag: "span[data-figure-reference]" }];
  },
  renderHTML({ HTMLAttributes }) {
    return [
      "span",
      {
        "data-figure-reference": HTMLAttributes.targetId,
        "data-target-section": HTMLAttributes.targetSectionId,
        class: "paper-crossref",
      },
      figureReferenceLabel(HTMLAttributes) || "[图表引用待核对]",
    ];
  },
  addNodeView() {
    return ({ node }) => {
      let current = node;
      const dom = document.createElement("span");
      dom.className = "paper-crossref";
      dom.contentEditable = "false";
      const sync = () => {
        dom.textContent =
          figureReferenceLabel(current.attrs) || "[图表引用待核对]";
        dom.dataset.figureReference = current.attrs.targetId;
        dom.dataset.targetSection = current.attrs.targetSectionId;
      };
      sync();
      window.addEventListener("paper-figure-index", sync);
      return {
        dom,
        update(next: any) {
          if (next.type.name !== "crossReference") return false;
          current = next;
          sync();
          return true;
        },
        ignoreMutation: () => true,
        destroy() {
          window.removeEventListener("paper-figure-index", sync);
        },
      };
    };
  },
});

class ThesisTableView extends TableView {
  private indexListener = () => this.syncAttributes();
  constructor(...args: ConstructorParameters<typeof TableView>) {
    super(...args);
    this.syncAttributes();
    window.addEventListener("paper-figure-index", this.indexListener);
  }
  syncAttributes() {
    this.table.dataset.tableStyle = this.node.attrs.tableStyle || "three-line";
    const label =
      figureLabels[activeFigureSection + ":" + this.node.attrs.nodeId];
    this.table.dataset.caption = this.node.attrs.caption || "";
    if (this.table.dataset.caption) {
      const caption = this.table.caption || this.table.createCaption();
      caption.textContent =
        (label ? label + " " : "") + this.table.dataset.caption;
      caption.contentEditable = "false";
    }
    this.table.dataset.note = this.node.attrs.note || "";
  }
  update(node: Parameters<TableView["update"]>[0]) {
    const updated = super.update(node);
    if (updated) this.syncAttributes();
    return updated;
  }
  ignoreMutation(mutation: ViewMutationRecord) {
    if (
      this.table.caption &&
      (mutation.target === this.table.caption ||
        this.table.caption.contains(mutation.target))
    )
      return true;
    if (mutation.type === "selection") return false;
    if (
      mutation.type === "childList" &&
      mutation.target === this.table &&
      [
        ...Array.from(mutation.addedNodes),
        ...Array.from(mutation.removedNodes),
      ].every((node) => node.nodeName === "CAPTION")
    )
      return true;
    return super.ignoreMutation(mutation);
  }
  destroy() {
    window.removeEventListener("paper-figure-index", this.indexListener);
  }
}

const ThesisTableRow = TableRow.extend({
  renderHTML({ node, HTMLAttributes }) {
    let header = node.childCount > 0;
    node.forEach((cell) => {
      if (cell.type.name !== "tableHeader") header = false;
    });
    return [
      "tr",
      mergeAttributes(HTMLAttributes, { "data-header-row": String(header) }),
      0,
    ];
  },
});

const ThesisTable = Table.extend({
  addAttributes() {
    return {
      ...this.parent?.(),
      tableStyle: {
        default: "three-line",
        parseHTML: (element: HTMLElement) =>
          element.getAttribute("data-table-style") || "three-line",
        renderHTML: (attrs: Row) => ({ "data-table-style": attrs.tableStyle }),
      },
      caption: {
        default: "",
        parseHTML: (element: HTMLElement) =>
          element.getAttribute("data-caption") || "",
        renderHTML: (attrs: Row) => ({ "data-caption": attrs.caption }),
      },
      note: {
        default: "",
        parseHTML: (element: HTMLElement) =>
          element.getAttribute("data-note") || "",
        renderHTML: (attrs: Row) => ({ "data-note": attrs.note }),
      },
      artifactId: {
        default: null,
        parseHTML: (element: HTMLElement) =>
          element.getAttribute("data-table-artifact"),
        renderHTML: (attrs: Row) =>
          attrs.artifactId ? { "data-table-artifact": attrs.artifactId } : {},
      },
      columnWidths: { default: null, renderHTML: () => ({}) },
      fontSize: { default: null, renderHTML: () => ({}) },
      bodyAlignment: { default: null, renderHTML: () => ({}) },
      pageBreakRows: { default: null, renderHTML: () => ({}) },
    };
  },
});

const Figure = Node.create({
  name: "figure",
  group: "block",
  atom: true,
  addAttributes() {
    return {
      artifactId: { default: "" },
      assetVersionId: { default: "" },
      svgSha256: { default: null, renderHTML: () => ({}) },
      caption: { default: "" },
      nodeId: { default: null },
      diagramType: { default: "" },
      figurePurpose: { default: "" },
      explanationNodeId: { default: "" },
      relatedSectionIds: { default: [] },
    };
  },
  parseHTML() {
    return [{ tag: "figure[data-artifact]" }];
  },
  renderHTML({ HTMLAttributes }) {
    return [
      "figure",
      { "data-artifact": HTMLAttributes.artifactId },
      [
        "img",
        {
          src: HTMLAttributes.assetVersionId
            ? apiUrl(`/asset-versions/${HTMLAttributes.assetVersionId}/file`)
            : (artifactImages[HTMLAttributes.artifactId] ?? ""),
          alt: HTMLAttributes.caption,
        },
      ],
      ["figcaption", {}, HTMLAttributes.caption || "研究图表"],
    ];
  },
  addNodeView() {
    return ({ node }) => {
      let current = node;
      const dom = document.createElement("figure"),
        img = document.createElement("img"),
        caption = document.createElement("figcaption"),
        edit = document.createElement("button");
      edit.type = "button";
      edit.className = "iv-image-edit";
      edit.contentEditable = "false";
      edit.textContent = "修改图片";
      const editVisual = (event: MouseEvent) => {
        event.preventDefault();
        event.stopPropagation();
        window.dispatchEvent(
          new CustomEvent("paper-visual-edit", {
            detail: {
              node_id: current.attrs.nodeId,
              section_id: activeFigureSection,
            },
          }),
        );
      };
      edit.addEventListener("click", editVisual);
      dom.append(img, caption, edit);
      const sync = () => {
        dom.dataset.artifact = current.attrs.artifactId;
        dom.dataset.nodeId = current.attrs.nodeId;
        img.src = current.attrs.assetVersionId
          ? apiUrl(`/asset-versions/${current.attrs.assetVersionId}/file`)
          : (artifactImages[current.attrs.artifactId] ?? "");
        img.alt = current.attrs.caption;
        const label =
          figureLabels[activeFigureSection + ":" + current.attrs.nodeId];
        caption.textContent =
          (label ? label + " " : "") + (current.attrs.caption || "研究图表");
      };
      sync();
      window.addEventListener("paper-figure-index", sync);
      return {
        dom,
        stopEvent: (event: Event) =>
          edit.contains(event.target as globalThis.Node),
        update(next: any) {
          if (next.type.name !== "figure") return false;
          current = next;
          sync();
          return true;
        },
        ignoreMutation: () => true,
        destroy() {
          window.removeEventListener("paper-figure-index", sync);
          edit.removeEventListener("click", editVisual);
        },
      };
    };
  },
});

const Formula = Node.create({
  name: "formula",
  group: "block",
  atom: true,
  addAttributes() {
    return {
      expression: { default: "" },
      latex: { default: "" },
      omml: { default: "" },
      nodeId: { default: null },
    };
  },
  parseHTML() {
    return [{ tag: "div[data-formula]" }];
  },
  renderHTML({ HTMLAttributes }) {
    const element = document.createElement("div");
    element.setAttribute("data-formula", "true");
    element.className = "formula-node";
    const expression = HTMLAttributes.latex || HTMLAttributes.expression;
    if (expression)
      katex.render(expression, element, {
        throwOnError: false,
        trust: false,
        displayMode: true,
      });
    else element.textContent = "Word 原生复杂公式（导出保留）";
    return element;
  },
});

const Footnote = Node.create({
  name: "footnote",
  inline: true,
  group: "inline",
  atom: true,
  addAttributes() {
    return { noteText: { default: "" }, nodeId: { default: null } };
  },
  parseHTML() {
    return [{ tag: "span[data-footnote]" }];
  },
  renderHTML({ HTMLAttributes }) {
    return [
      "span",
      {
        "data-footnote": "true",
        class: "footnote-node",
        title: HTMLAttributes.noteText,
      },
      "[脚注]",
    ];
  },
});

export function editorDocument(document: Row) {
  const body = document?.content ?? [];
  return body.length && body[body.length - 1].type !== "paragraph"
    ? {
        ...document,
        content: [
          ...body,
          { type: "paragraph", attrs: { nodeId: crypto.randomUUID() } },
        ],
      }
    : document;
}

export default function RichEditor({
  content,
  assistantTarget,
  refs,
  artifacts,
  facts,
  onSaveState,
  onGenerate,
  operation,
  setOperation,
  instruction,
  setInstruction,
}: any) {
  const { act, notify, pid, tick, refresh } = useApp();
  const isEnglishAbstract = content.section.kind === "abstract_en";
  const [markdownOpen, setMarkdownOpen] = useState(false);
  const [contextRevision, setContextRevision] = useState(0);
  const writingContext = useLoad(
    isEnglishAbstract
      ? null
      : "/sections/" + content.section.id + "/writing-context",
    tick + contextRevision,
  );
  const liveInputs = useLoad(
    `/projects/${pid}/writing-live`,
    tick + contextRevision,
  );
  const [citationRevision, setCitationRevision] = useState(0);
  const [remoteConflict, setRemoteConflict] = useState(false);
  const manuscript =
    writingContext.data?.section_id === content.section.id
      ? writingContext.data
      : null;
  activeFigureSection = content.section.id;
  const figureIndex = useLoad(
    "/projects/" + pid + "/figure-index",
    tick + contextRevision,
  );
  const [crossTarget, setCrossTarget] = useState("");
  useEffect(() => {
    const rows = figureIndex.data?.figures ?? [];
    figureLabels = {};
    for (const row of rows) {
      figureLabels[row.section_id + ":" + row.node_id] = row.label;
      figureLabels[row.node_id] = row.label;
    }
    window.dispatchEvent(new Event("paper-figure-index"));
  }, [figureIndex.data, artifacts]);
  const revision = useRef(content.section.current_revision_id),
    dirty = useRef(false),
    saving = useRef(false),
    generation = useRef(0),
    timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const seenRevisions = useRef(new Set([content.section.current_revision_id]));
  const [status, setStatus] = useState("已保存"),
    [refId, setRefId] = useState(""),
    [figureId, setFigureId] = useState(""),
    [factId, setFactId] = useState(""),
    [locks, setLocks] = useState<string[]>(content.locks ?? []);
  const [words, setWords] = useState(0);
  const [draftStorageError, setDraftStorageError] = useState("");
  const draftStorageFailed = useRef(false);
  const savingPromise = useRef<Promise<boolean> | null>(null);
  const [selectionOnly, setSelectionOnly] = useState(false);
  const editorRef = useRef<any>(null);
  const lockIdsRef = useRef<string[]>(locks);
  lockIdsRef.current = locks;
  artifactImages = {
    ...artifactImages,
    ...Object.fromEntries(
      artifacts
        .filter((a: Row) => a.sha256 && a.kind === "figure")
        .map((a: Row) => [a.id, apiUrl("/images/" + a.sha256)]),
    ),
  };
  const updateState = (s: string) => {
    setStatus(s);
    onSaveState(s);
  };
  const saveNow = (): Promise<boolean> => {
    if (savingPromise.current) return savingPromise.current;
    const work = (async () => {
      const ed = editorRef.current;
      if (!ed || ed.isDestroyed) return !dirty.current;
      saving.current = true;
      try {
        while (dirty.current) {
          const version = generation.current;
          const selection = {
            from: ed.state.selection.from,
            to: ed.state.selection.to,
          };
          updateState("保存中…");
          const d = await send<RevisionRecord>(
            "/sections/" + content.section.id + "/content",
            { document: ed.getJSON(), base_revision_id: revision.current },
            "PUT",
          );
          revision.current = d.id;
          seenRevisions.current.add(d.id);
          setContextRevision((value) => value + 1);
          if (generation.current === version) {
            dirty.current = false;
            ed.commands.setContent(editorDocument(parse(d.document)), {
              emitUpdate: false,
            });
            const max = ed.state.doc.content.size;
            ed.commands.setTextSelection({
              from: Math.min(selection.from, max),
              to: Math.min(selection.to, max),
            });
            try {
              localStorage.removeItem("paper_emergency_" + content.section.id);
            } catch {}
          }
        }
        updateState("已保存");
        return true;
      } catch (error) {
        updateState("保存失败，请重试或下载草稿副本");
        notify((error as Error).message, true);
        return false;
      } finally {
        saving.current = false;
      }
    })();
    savingPromise.current = work;
    void work.finally(() => {
      if (savingPromise.current === work) savingPromise.current = null;
    });
    return work;
  };
  const flushRef = useRef(saveNow);
  flushRef.current = saveNow;
  useEffect(
    () =>
      registerWriter(content.section.id, {
        dirty: () => dirty.current || saving.current,
        flush: () => flushRef.current(),
      }),
    [content.section.id],
  );
  const editor = useEditor({
    extensions: [
      StarterKit,
      LockedNodes.configure({ getLocks: () => lockIdsRef.current }),
      StableIds,
      Citation,
      CrossReference,
      Figure,
      Formula,
      InlineMath,
      CommentRanges,
      Footnote,
      ThesisTable.configure({ resizable: true, View: ThesisTableView }),
      ThesisTableRow,
      TableHeader,
      TableCell,
    ],
    content: editorDocument(content.document),
    editorProps: {
      attributes: { class: "paper-editor", "aria-label": "论文正文编辑器" },
    },
    onUpdate: ({ editor }) => {
      setCitationRevision((value) => value + 1);
      dirty.current = true;
      try {
        localStorage.setItem(
          "paper_emergency_" + content.section.id,
          JSON.stringify({
            document: editor.getJSON(),
            base_revision_id: revision.current,
            saved_at: Date.now(),
          }),
        );
        if (draftStorageFailed.current) {
          draftStorageFailed.current = false;
          setDraftStorageError("");
        }
      } catch {
        draftStorageFailed.current = true;
        setDraftStorageError(
          "本机应急草稿暂时无法保存。离开页面前将先保存到项目库；保存失败时可下载副本。",
        );
      }
      generation.current++;
      updateState("有未保存修改");
      setWords(editor.getText().length);
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => saveNow(), 1300);
    },
  });
  editorRef.current = editor;
  useEffect(() => {
    if (!editor || !liveInputs.data) return;
    const live = liveInputs.data;
    const numbers: Record<string, number> = {};
    const collect = (node: Row): string[] => [
      ...(node.type === "citation" ? [node.attrs.citationId] : []),
      ...(node.content ?? []).flatMap(collect),
    ];
    for (const section of live.sections ?? []) {
      const ids =
        section.id === content.section.id
          ? collect(editor.getJSON())
          : (section.citation_ids ?? []);
      for (const id of ids) {
        if (!numbers[id]) numbers[id] = Object.keys(numbers).length + 1;
      }
    }
    citationLabels = numbers;
    citationTitles = Object.fromEntries(
      (live.references ?? []).map((r: Row) => [
        r.id,
        r.metadata?.title || r.metadata?.citation_raw || "文献信息待核对",
      ]),
    );
    window.dispatchEvent(new Event("paper-reference-index"));
    const fmt =
      live.formats_by_section?.[content.section.id]?.config ||
      live.format?.config;
    if (fmt) {
      const dom = editor.view.dom;
      dom.style.fontFamily = `"${fmt.latin_font}","${fmt.font}",serif`;
      dom.style.fontSize = `${fmt.font_size}pt`;
      dom.style.lineHeight = fmt.line_spacing_points
        ? `${fmt.line_spacing_points}pt`
        : String(fmt.line_spacing);
      dom.style.textAlign = fmt.alignment || "justify";
      dom.style.setProperty("--paper-first-line", `${fmt.first_line_chars}em`);
      dom.style.setProperty(
        "--paper-heading-font",
        `"${fmt.heading_font}",serif`,
      );
      dom.style.setProperty(
        "--paper-citation-position",
        fmt.reference_superscript ? "super" : "baseline",
      );
      dom.style.setProperty(
        "--paper-citation-size",
        fmt.reference_superscript ? ".75em" : "1em",
      );
      for (const level of [1, 2, 3]) {
        const heading = live.format?.components?.[`heading_${level}`] ?? {};
        dom.style.setProperty(
          `--paper-h${level}-font`,
          `"${heading.font || fmt.heading_font}",serif`,
        );
        dom.style.setProperty(
          `--paper-h${level}-size`,
          `${heading.font_size ?? ({ 1: 16, 2: 14, 3: 12 } as Record<number, number>)[level]}pt`,
        );
        dom.style.setProperty(
          `--paper-h${level}-align`,
          heading.alignment || "left",
        );
        dom.style.setProperty(
          `--paper-h${level}-indent`,
          `${heading.left_indent_chars ?? 0}em`,
        );
      }
    }
  }, [editor, liveInputs.data, citationRevision]);
  useEffect(() => {
    if (editor && !editor.isDestroyed)
      editor.view.dispatch(editor.state.tr.setMeta("locksChanged", Date.now()));
  }, [editor, locks]);
  useEffect(() => {
    if (!editor) return;
    const attach = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      if (detail.sectionId !== content.section.id) return;
      if (!editor.isActive("paragraph")) {
        notify("请先把光标放到正文段落内", true);
        return;
      }
      const ids = editor.getAttributes("paragraph").sourceIds ?? [];
      editor
        .chain()
        .focus()
        .updateAttributes("paragraph", {
          sourceIds: Array.from(new Set([...ids, detail.sourceId])),
        })
        .run();
      notify("已将原文依据关联到当前段落");
    };
    window.addEventListener("paper-attach-source", attach);
    return () => window.removeEventListener("paper-attach-source", attach);
  }, [editor]);

  const recoveredDraft = useRef(false);
  useEffect(() => {
    if (!editor || recoveredDraft.current) return;
    recoveredDraft.current = true;
    const raw = localStorage.getItem("paper_emergency_" + content.section.id);
    if (raw) {
      try {
        const draft = JSON.parse(raw);
        if (
          confirm(
            "发现上次未保存到项目库的本机草稿，是否恢复到编辑区？恢复后请核对再保存。",
          )
        ) {
          editor.commands.setContent(draft.document);
          dirty.current = true;
          updateState("有未保存修改");
        } else localStorage.removeItem("paper_emergency_" + content.section.id);
      } catch {}
    }
    const warn = (event: BeforeUnloadEvent) => {
      if (dirty.current) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [editor]);

  useEffect(() => {
    if (
      content.section.current_revision_id !== revision.current &&
      seenRevisions.current.has(content.section.current_revision_id)
    )
      return;
    if (
      content.section.current_revision_id !== revision.current &&
      (dirty.current || saving.current)
    ) {
      setRemoteConflict(true);
      return;
    }
    if (
      content.section.current_revision_id !== revision.current &&
      !dirty.current &&
      !saving.current
    ) {
      editor?.commands.setContent(editorDocument(content.document), {
        emitUpdate: false,
      });
      revision.current = content.section.current_revision_id;
      seenRevisions.current.add(content.section.current_revision_id);
      setRemoteConflict(false);
      setLocks(content.locks ?? []);
    }
  }, [content.section.current_revision_id, editor]);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  const lockCurrent = async () => {
    if (!(await saveNow())) return;
    const { from } = editor!.state.selection;
    let nodeId = "";
    editor!.state.doc.nodesBetween(
      from,
      Math.min(from + 1, editor!.state.doc.content.size),
      (n: any) => {
        if (n.type.name === "paragraph" && !nodeId) nodeId = n.attrs.nodeId;
      },
    );
    if (!nodeId) {
      notify("请把光标放在已保存的段落内", true);
      return;
    }
    const updated = locks.includes(nodeId)
      ? locks.filter((x) => x !== nodeId)
      : [...locks, nodeId];
    const d = await act(
      () =>
        send(
          "/sections/" + content.section.id + "/locks",
          { node_ids: updated },
          "PUT",
        ),
      "锁定状态已更新",
    );
    if (d) setLocks(updated);
  };
  const composer = (
    <section className="ai-composer" aria-label="本节辅助写作">
      <div>
        <Sparkles size={17} />
        <strong>{isEnglishAbstract ? "英文摘要翻译" : "辅助本节写作"}</strong>
        <span>
          {isEnglishAbstract
            ? "直接翻译已保存的中文摘要"
            : "按项目上下文设置处理当前章"}
        </span>
      </div>
      {remoteConflict && (
        <p className="alert" role="alert">
          正文在其他窗口已更新，本机未保存修改已保留。请核对版本差异后再保存，避免覆盖新内容。
        </p>
      )}
      {liveInputs.data && (
        <div className="writing-live-summary" aria-label="写作关联依据">
          <span>
            已连接
            {liveInputs.data.repository?.target_snapshot_id
              ? "项目代码 · "
              : ""}
            {liveInputs.data.material_count} 份资料 ·{" "}
            {liveInputs.data.reference_count} 篇文献 ·{" "}
            {liveInputs.data.figures?.length ?? 0} 个正文图表
          </span>
          <small>资料与格式变更会同步刷新，生成时读取当前项目依据。</small>
          {liveInputs.data.repository?.target_snapshot_id && (
            <Button
              onClick={() =>
                act(
                  () => send(`/projects/${pid}/writing-live/refresh-project`),
                  "项目依据已更新，后续写作将使用新版本",
                )
              }
            >
              更新项目依据
            </Button>
          )}
        </div>
      )}
      {!isEnglishAbstract && (
        <div className="writing-context" aria-label="全文上下文">
          {manuscript?.can_load ? (
            <details>
              <summary>
                {manuscript.scope === "current_and_dependencies"
                  ? `分层上下文：完整读取 ${manuscript.provided_section_ids?.length ?? 0} 章 · ${manuscript.catalogue_section_ids?.length ?? 0} 章提供导航`
                  : manuscript.saved_sections
                    ? `全文上下文：${manuscript.saved_sections}/${manuscript.total_sections} 章已有正文 · ${manuscript.characters.toLocaleString()} 字`
                    : "全文上下文：尚无已保存正文，目前只有提纲与研究资料"}
              </summary>
              <p className="muted">
                {manuscript.scope === "current_and_dependencies"
                  ? "当前章和依赖章提供完整正文，其他章节提供版本目录及部分完整段落作为导航。实际读取范围随候选保存。"
                  : "生成、修改、润写、扩写、压缩均读取以下章节的完整已保存正文。只输出当前章或选区的候选。"}
              </p>
              <ul>
                {manuscript.sections.map((item: Row) => (
                  <li key={item.section_id}>
                    {item.title} ·{" "}
                    {item.has_content
                      ? `${item.characters.toLocaleString()} 字`
                      : "尚无正文"}
                    {manuscript.catalogue_section_ids?.includes(item.section_id)
                      ? " · 导航"
                      : ""}
                  </li>
                ))}
              </ul>
            </details>
          ) : (
            <p className="muted" role="status">
              {manuscript?.message ||
                writingContext.error ||
                "正在检查已保存全文…"}
            </p>
          )}
        </div>
      )}
      {!isEnglishAbstract && operation === "polish" && (
        <p className="muted" role="note">
          润写按独立规范改善措辞、句式与衔接，保留事实、数值、限定条件和引用。可在写作规范中单独勾选“润写”并发布适用条款。
          {!editor?.getText().trim() && "请先保存需要润写的正文。"}
        </p>
      )}
      <textarea
        value={instruction}
        onChange={(e) => setInstruction(e.target.value)}
        placeholder={
          isEnglishAbstract
            ? "可补充专业术语的英文译法或英文表达偏好。"
            : operation === "polish"
              ? "例如：改善句式与衔接，保持原有事实、数值和结论。"
              : "例如：结合已有资料补充方案比较，保留所有已确认事实。"
        }
        rows={3}
      />
      {!isEnglishAbstract && (
        <label className="checkbox">
          <input
            type="checkbox"
            checked={selectionOnly}
            onChange={(e) => setSelectionOnly(e.target.checked)}
          />
          仅改写当前/选中的连续段落，其余正文保持原样
        </label>
      )}
      <div className="composer-bottom">
        <select
          aria-label="写作操作"
          value={operation}
          onChange={(e) => setOperation(e.target.value)}
        >
          {(isEnglishAbstract
            ? [["translate", "翻译中文摘要"]]
            : [
                ["generate", "生成本节"],
                ["revise", "定向修改"],
                ["polish", "润写"],
                ["expand", "扩写"],
                ["compress", "压缩"],
                ["translate", "翻译"],
              ]
          ).map(([k, v]) => (
            <option key={k} value={k}>
              {v}
            </option>
          ))}
        </select>
        <Button
          variant="primary"
          disabled={
            !isEnglishAbstract &&
            ((!!manuscript && !manuscript.can_load) ||
              (operation === "polish" && !editor?.getText().trim()))
          }
          onClick={async () => {
            if (saving.current) {
              notify("请等待保存完成");
              return;
            }
            const selected: string[] = [];
            if (!isEnglishAbstract && selectionOnly && editor) {
              const { from, to } = editor.state.selection;
              editor.state.doc.forEach((node, pos) => {
                if (
                  node.type.name === "paragraph" &&
                  pos < Math.max(to, from + 1) &&
                  pos + node.nodeSize > from
                )
                  selected.push(node.attrs.nodeId);
              });
              if (!selected.length) {
                notify("请先选择要改写的连续正文段落", true);
                return;
              }
            }
            if (await saveNow()) {
              if (!isEnglishAbstract) {
                try {
                  const latestContext = await api(
                    "/sections/" + content.section.id + "/writing-context",
                  );
                  writingContext.set(latestContext);
                  if (!latestContext.can_load) {
                    notify(latestContext.message, true);
                    return;
                  }
                } catch (error) {
                  notify((error as Error).message, true);
                  return;
                }
              }
              if (!isEnglishAbstract && selectionOnly && editor) {
                selected.length = 0;
                const { from, to } = editor.state.selection;
                editor.state.doc.forEach((node, pos) => {
                  if (
                    node.type.name === "paragraph" &&
                    pos < Math.max(to, from + 1) &&
                    pos + node.nodeSize > from
                  )
                    selected.push(node.attrs.nodeId);
                });
              }
              if (
                !isEnglishAbstract &&
                selectionOnly &&
                (!selected.length || selected.some((id) => !id))
              ) {
                notify("选区已失效，请重新选择需要修改的段落", true);
                return;
              }
              await onGenerate(
                !isEnglishAbstract && selectionOnly ? selected : [],
              );
            }
          }}
        >
          <Sparkles size={15} />
          {isEnglishAbstract
            ? "翻译中文摘要"
            : operation === "polish"
              ? "生成润写候选"
              : "生成候选稿"}
        </Button>
      </div>
    </section>
  );
  return (
    <>
      <div className="editor-heading">
        <div>
          <span className="eyebrow">CHAPTER</span>
          <h2>{content.section.title}</h2>
        </div>
        {!markdownOpen && (
          <Button
            onClick={async () => {
              if (await saveNow()) setMarkdownOpen(true);
            }}
          >
            Markdown 编辑
          </Button>
        )}
        <span className="save-status">
          <Check size={12} />
          {status}
        </span>
      </div>
      {markdownOpen ? (
        <MarkdownEditor
          key={content.section.id}
          pid={pid}
          sid={content.section.id}
          refs={refs}
          figures={figureIndex.data?.figures || []}
          assets={artifacts}
          close={() => setMarkdownOpen(false)}
          onSaved={(saved) => {
            revision.current = saved.id;
            seenRevisions.current.add(saved.id);
            dirty.current = false;
            editor?.commands.setContent(editorDocument(parse(saved.document)), {
              emitUpdate: false,
            });
            updateState("已保存");
            setContextRevision((v) => v + 1);
            refresh();
          }}
        />
      ) : (
        <>
          {!!content.section.stale && (
            <details className="editor-stale-summary">
              <summary>本节依据或计划有变化，请核对相关内容。</summary>
              <p>{content.section.stale_reason}</p>
            </details>
          )}
          {assistantTarget ? (
            createPortal(composer, assistantTarget)
          ) : (
            <details className="editor-ai-panel">
              <summary>辅助本节写作</summary>
              {composer}
            </details>
          )}
          <div className="editor-toolbar">
            <button
              title="加粗"
              onClick={() => editor?.chain().focus().toggleBold().run()}
            >
              <Bold size={15} />
            </button>
            <button
              title="斜体"
              onClick={() => editor?.chain().focus().toggleItalic().run()}
            >
              <Italic size={15} />
            </button>
            <button
              title="二级标题"
              onClick={() =>
                editor?.chain().focus().toggleHeading({ level: 2 }).run()
              }
            >
              <Heading2 size={17} />
            </button>
            <button
              title="列表"
              onClick={() => editor?.chain().focus().toggleBulletList().run()}
            >
              <List size={17} />
            </button>
            <button
              title="引文"
              onClick={() => editor?.chain().focus().toggleBlockquote().run()}
            >
              <Quote size={16} />
            </button>
            <button
              title="插入表格"
              onClick={() =>
                editor
                  ?.chain()
                  .focus()
                  .insertTable({ rows: 3, cols: 3, withHeaderRow: true })
                  .run()
              }
            >
              <Table2 size={16} />
            </button>
            <button title="锁定或解锁当前段落" onClick={lockCurrent}>
              <LockKeyhole size={16} />
            </button>
            {editor?.isActive("table") && (
              <label title="留空由 Word 自动分页并重复连续表头；填写数据行号可手动分段并添加续表题，不含表头。PDF 按实际分页自动补续表题。">
                续表起始行
                <input
                  aria-label="续表起始数据行"
                  style={{ width: 100 }}
                  placeholder="如 21,41"
                  defaultValue={(
                    editor.getAttributes("table").pageBreakRows ?? []
                  ).join(",")}
                  onBlur={(e) => {
                    const values = e.target.value
                      .split(/[,，\s]+/)
                      .filter(Boolean)
                      .map(Number);
                    if (values.every((x) => Number.isInteger(x) && x >= 2))
                      editor
                        .chain()
                        .focus()
                        .updateAttributes("table", { pageBreakRows: values })
                        .run();
                  }}
                />
              </label>
            )}
            <span className="toolbar-divider" />
            <select
              aria-label="选择引用文献"
              value={refId}
              onChange={(e) => setRefId(e.target.value)}
            >
              <option value="">插入引用…</option>
              {refs.map((r: Row) => (
                <option key={r.id} value={r.id}>
                  {parse(r.metadata).title ?? "未命名"}
                </option>
              ))}
            </select>
            <button
              title="插入所选引用"
              disabled={!refId}
              onClick={() =>
                editor
                  ?.chain()
                  .focus()
                  .insertContent({
                    type: "citation",
                    attrs: { citationId: refId, nodeId: crypto.randomUUID() },
                  })
                  .run()
              }
            >
              <Link size={16} />
            </button>
            <button title="保存" onClick={() => saveNow()}>
              <Save size={16} />
            </button>
          </div>
          {(draftStorageError || status.startsWith("保存失败")) && (
            <div className="warning" role="alert">
              <p>{draftStorageError || status}</p>
              <Button onClick={() => void saveNow()}>重试保存</Button>
              <Button
                onClick={() =>
                  downloadDraft(
                    content.section.id,
                    editorRef.current?.getJSON(),
                  )
                }
              >
                下载草稿副本
              </Button>
            </div>
          )}
          <div className="paper-canvas">
            <SentenceLocator
              pid={pid}
              revisionId={revision.current}
              editor={editor}
              disabled={dirty.current}
            />
            <EditorContent editor={editor} />
          </div>
          <EditorTools
            pid={pid}
            sectionId={content.section.id}
            editor={editor}
            getRevision={() => revision.current}
            ensureSaved={saveNow}
            assets={artifacts}
            files={liveInputs.data?.materials || []}
            onDocumentAdopted={(saved) => {
              revision.current = saved.id;
              seenRevisions.current.add(saved.id);
              dirty.current = false;
              editor?.commands.setContent(
                editorDocument(parse(saved.document)),
                {
                  emitUpdate: false,
                },
              );
              localStorage.removeItem("paper_emergency_" + content.section.id);
              updateState("已保存");
              setContextRevision((value) => value + 1);
              refresh();
            }}
            onArtifact={(artifact) => {
              artifactImages[artifact.artifact_id] = apiUrl(
                `/projects/${pid}/studio/assets/${artifact.artifact_id}`,
              );
              window.dispatchEvent(new Event("paper-figure-index"));
              refresh();
            }}
          />
          <div className="actions" style={{ padding: "12px 20px" }}>
            <Button
              onClick={async () => {
                if (await saveNow())
                  await act(
                    () =>
                      send("/sections/" + content.section.id + "/reviewed", {
                        revision_id: revision.current,
                        note: "用户在工作台审阅当前版本",
                      }),
                    "已记录当前正文版本的人工审阅",
                  );
              }}
            >
              登记本节人工审阅
            </Button>
          </div>
          <div className="editor-stats">
            <span>
              约 {words || content.revision?.text?.length || 0} 字符 · 目标{" "}
              {content.section.target_words}
            </span>
            <span>{locks.length} 个锁定段落</span>
          </div>
          <div className="inline-resource">
            <select
              aria-label="选择图表交叉引用"
              value={crossTarget}
              onChange={(e) => setCrossTarget(e.target.value)}
            >
              <option value="">选择图表交叉引用…</option>
              {(figureIndex.data?.figures ?? []).map((row: Row) => (
                <option
                  key={row.section_id + ":" + row.node_id}
                  value={row.section_id + ":" + row.node_id}
                >
                  {row.label} {row.caption || "【题名待补】"}
                </option>
              ))}
            </select>
            <Button
              disabled={!crossTarget}
              onClick={() => {
                const split = crossTarget.indexOf(":"),
                  targetSectionId = crossTarget.slice(0, split),
                  targetId = crossTarget.slice(split + 1);
                if (
                  !editor
                    ?.chain()
                    .focus()
                    .insertContent({
                      type: "crossReference",
                      attrs: {
                        targetSectionId,
                        targetId,
                        nodeId: crypto.randomUUID(),
                      },
                    })
                    .run()
                )
                  notify("请将光标放入可编辑的正文段落后插入引用", true);
              }}
            >
              插入图表引用
            </Button>
            <select
              aria-label="选择关联事实"
              value={factId}
              onChange={(e) => setFactId(e.target.value)}
            >
              <option value="">关联研究事实…</option>
              {facts?.map((f: Row) => (
                <option key={f.id} value={f.id}>
                  {f.label}
                </option>
              ))}
            </select>
            <Button
              disabled={!factId}
              onClick={() => {
                if (!editor?.isActive("paragraph")) {
                  notify("请先将光标放入正文段落", true);
                  return;
                }
                const current = editor.getAttributes("paragraph").factIds ?? [];
                editor
                  .chain()
                  .focus()
                  .updateAttributes("paragraph", {
                    factIds: Array.from(new Set([...current, factId])),
                  })
                  .run();
                notify("研究事实已关联到当前段落");
              }}
            >
              关联事实
            </Button>
            <select
              aria-label="选择研究图表"
              value={figureId}
              onChange={(e) => setFigureId(e.target.value)}
            >
              <option value="">选择已上传图表…</option>
              {artifacts
                .filter((a: Row) => a.kind === "figure")
                .map((a: Row) => (
                  <option key={a.id} value={a.id}>
                    {a.name}
                  </option>
                ))}
            </select>
            <Button
              disabled={!figureId}
              onClick={() => {
                const a = artifacts.find((x: Row) => x.id === figureId);
                editor
                  ?.chain()
                  .focus()
                  .insertContent({
                    type: "figure",
                    attrs: {
                      artifactId: a.id,
                      caption: a.name,
                      nodeId: crypto.randomUUID(),
                    },
                  })
                  .run();
              }}
            >
              <Image size={15} />
              插图
            </Button>
            <Button
              onClick={async () => {
                const expression = prompt(
                  "输入LaTeX公式（转换为可编辑Word公式）",
                );
                if (!expression) return;
                const converted = await act(
                  () => send("/advanced/math/convert", { latex: expression }),
                  "已转换为原生Word公式",
                );
                if (converted)
                  editor
                    ?.chain()
                    .focus()
                    .insertContent({
                      type: "formula",
                      attrs: {
                        expression,
                        latex: expression,
                        omml: converted.omml,
                        nodeId: crypto.randomUUID(),
                      },
                    })
                    .run();
              }}
            >
              公式
            </Button>
            <Button
              onClick={() => {
                const text = prompt("输入当前文字位置的脚注内容");
                if (text)
                  editor
                    ?.chain()
                    .focus()
                    .insertContent({
                      type: "footnote",
                      attrs: { noteText: text, nodeId: crypto.randomUUID() },
                    })
                    .run();
              }}
            >
              脚注
            </Button>
          </div>
        </>
      )}
    </>
  );
}
