"""Read-only checks of an exported whole-paper candidate and its delivery files.

Does not export, adopt, edit the manuscript, call a model, or certify truth.
Only the requested JSON report is written. A visual receipt must be supplied
after a person/agent has actually opened every rendered page image.
"""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import runner  # noqa: E402,F401 - use the application's dependency paths.
from docx import Document  # noqa: E402
import pypdfium2 as pdfium  # noqa: E402


INTERNAL_MARKER = re.compile(r"\[(?:cite|figref|source|evidence|knowledge_unit|document_reading):[^\]]*\]")


def normalized(value):
    return re.sub(r"\s+", "", value.replace("\u00ad", ""))


def title_core(value):
    return re.sub(r"^(?:第[一二三四五六七八九十百0-9]+章|[0-9]+)\s*", "", value)


def docx_text(path):
    doc = Document(path)
    # Includes paragraphs in tables, headers, footers, and the body without
    # requiring Word to start. PDF/visual checks remain a separate gate.
    with zipfile.ZipFile(path) as archive:
        members = [name for name in archive.namelist()
                   if name == "word/document.xml" or re.fullmatch(r"word/(?:header|footer)\d+\.xml", name)]
        from lxml import etree
        text = "\n".join("".join(etree.fromstring(archive.read(name)).xpath(
            "//*[local-name()='t']/text()")) for name in members)
    return doc, text


def audit(args):
    directory = args.delivery_dir.resolve()
    errors, warnings = [], []
    report = json.loads(args.candidate_report.read_text(encoding="utf-8"))
    with sqlite3.connect((ROOT / "data/workbench.sqlite3").as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = sqlite3.Row
        task = connection.execute("SELECT * FROM tasks WHERE id=?", (args.task_id,)).fetchone()
    if task is None:
        raise ValueError("Candidate task does not exist")
    payload = json.loads(task["payload"])
    candidate = json.loads(task["result"] or "{}")
    sections = payload["snapshot"]["sections"]
    items = candidate.get("paper_sections", [])
    if task["status"] != "succeeded" or candidate.get("complete") is not True:
        errors.append("The current task has not completed")
    if report.get("candidate_ready") is not True:
        errors.append("The candidate verification report is not ready")
    if report.get("task_id") != args.task_id or report.get("paper_hash") != candidate.get("paper_hash"):
        errors.append("The verification report belongs to another candidate version")
    if {item["section_id"] for item in items} != {section["id"] for section in sections} or len(items) != len(sections):
        errors.append("The actual candidate does not contain every planned section once")

    document_path, pdf_path = directory / "论文.docx", directory / "论文.pdf"
    text, normalized_docx = "", ""
    docx_metrics = {}
    if not document_path.is_file():
        errors.append("The DOCX deliverable is missing")
    else:
        doc, text = docx_text(document_path)
        normalized_docx = normalized(text)
        docx_metrics = {"paragraphs": len(doc.paragraphs), "tables": len(doc.tables),
                        "sections": len(doc.sections), "characters": len(text)}
        if INTERNAL_MARKER.search(text):
            errors.append("DOCX contains raw internal reference tokens")
        if '页码待更新' in text:
            errors.append('DOCX still contains unupdated table-of-contents page labels')
        for section in sections:
            if normalized(title_core(section["title"])) not in normalized_docx:
                errors.append("DOCX is missing a planned heading: " + section["title"])
        missing_segments = []
        for item in items:
            # Exported citation numbers replace the structured citation token.
            # Every long prose segment on either side must survive unchanged.
            segments = INTERNAL_MARKER.split(item.get("text", ""))
            for segment in segments:
                for passage in segment.splitlines():
                    compact = normalized(passage)
                    if len(compact) >= 30 and compact not in normalized_docx:
                        missing_segments.append({"section_id": item["section_id"], "excerpt": passage[:160]})
        if missing_segments:
            errors.append("Long prose segments were not found in the exported DOCX")
            docx_metrics["missing_prose_segments"] = missing_segments

    pdf_metrics, page_count = {}, 0
    if not pdf_path.is_file():
        errors.append("The PDF deliverable is missing")
    else:
        pdf = pdfium.PdfDocument(str(pdf_path))
        page_texts, page_sizes = [], []
        try:
            page_count = len(pdf)
            for index in range(page_count):
                page = pdf[index]
                page_sizes.append(list(page.get_size()))
                page_text = page.get_textpage()
                try:
                    page_texts.append(page_text.get_text_range())
                finally:
                    page_text.close()
                    page.close()
        finally:
            pdf.close()
        pdf_text = "\n".join(page_texts)
        compact_pdf = normalized(pdf_text)
        pdf_metrics = {"pages": page_count, "page_sizes_points": page_sizes,
                       "characters": len(pdf_text), "empty_text_pages": [i + 1 for i, t in enumerate(page_texts) if not t.strip()]}
        if not page_count or not compact_pdf:
            errors.append("The PDF has no readable pages/text")
        if INTERNAL_MARKER.search(pdf_text):
            errors.append("PDF contains raw internal reference tokens")
        if '页码待更新' in pdf_text:
            errors.append('PDF still contains unupdated table-of-contents page labels')
        for section in sections:
            if normalized(title_core(section["title"])) not in compact_pdf:
                errors.append("PDF is missing a planned heading: " + section["title"])
        if "\ufffd" in pdf_text:
            warnings.append("PDF extracted text contains Unicode replacement characters; inspect the affected glyphs")

    metadata_path = directory / "候选验收.json"
    if not metadata_path.is_file():
        errors.append("The delivery's candidate verification report is missing")
    else:
        shipped = json.loads(metadata_path.read_text(encoding="utf-8"))
        if shipped.get("paper_hash") != report.get("paper_hash") or shipped.get("task_id") != args.task_id:
            errors.append("The shipped verification report does not identify this candidate")
    export_report_path = directory / "检查报告.json"
    export_report = json.loads(export_report_path.read_text(encoding="utf-8")) if export_report_path.is_file() else {}
    if not export_report:
        errors.append("The export format report is missing")
    elif export_report.get("docx_property_checks", {}).get("fail", 0):
        errors.append("The DOCX format property checks contain failures")
    if export_report.get("pdf_status") != "generated":
        errors.append("PDF was not confirmed as a render of the DOCX by the native Office/LibreOffice export path")

    bundle_path = directory / "论文交付包.zip"
    zip_metrics = {}
    if not bundle_path.is_file():
        errors.append("The delivery ZIP is missing")
    else:
        with zipfile.ZipFile(bundle_path) as archive:
            damaged = archive.testzip()
            zip_metrics = {"files": len(archive.namelist()), "damaged_member": damaged}
            if damaged:
                errors.append("The delivery ZIP contains a damaged member")
            for name in ("论文.docx", "论文.pdf", "版本清单.json", "句子—论断—证据映射.json",
                         "候选验收.json", "审阅说明.md"):
                if not (directory / name).is_file():
                    errors.append("The delivery file is missing " + name)
                if name not in archive.namelist():
                    errors.append("The delivery ZIP is missing " + name)
                elif (directory / name).is_file() and archive.read(name) != (directory / name).read_bytes():
                    errors.append("The delivery ZIP contains a stale copy of " + name)

    visual = {"status": "pending", "expected_pages": page_count}
    if args.visual_receipt:
        receipt = json.loads(args.visual_receipt.read_text(encoding="utf-8"))
        required = set(range(1, page_count + 1))
        reviewed = {int(page["page"]) for page in receipt.get("pages", []) if page.get("inspected") is True and page.get("clean") is True}
        if not page_count or reviewed != required:
            errors.append("The visual receipt does not confirm every current PDF page")
        elif receipt.get("pdf_sha256") != hashlib.sha256(pdf_path.read_bytes()).hexdigest():
            errors.append("The visual receipt belongs to a different PDF")
        else:
            visual = {"status": "passed", "expected_pages": page_count,
                      "receipt": str(args.visual_receipt.resolve())}
    else:
        errors.append("All current PDF pages still require rendered-image inspection")
    inventory = [{"name": path.name, "bytes": path.stat().st_size,
                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                 for path in sorted(directory.iterdir()) if path.is_file() and path.resolve() != args.output.resolve()]
    return {"task_id": args.task_id, "paper_hash": report.get("paper_hash"),
            "ready_for_review_delivery": not errors, "human_fact_review": "pending",
            "section_count": len(items), "planned_sections": len(sections),
            "candidate_words": report.get("total_words"), "candidate_citations": report.get("total_citations"),
            "candidate_placeholders": report.get("total_placeholders"),
            "errors": errors, "warnings": warnings, "docx": docx_metrics,
            "pdf": pdf_metrics, "zip": zip_metrics, "visual_acceptance": visual,
            "inventory": inventory,
            "scope": "File completeness and prose preservation; no claim of factual truth, human approval, or manuscript adoption."}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--delivery-dir", required=True, type=Path)
    parser.add_argument("--candidate-report", required=True, type=Path)
    parser.add_argument("--visual-receipt", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    result = audit(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("ready_for_review_delivery", "section_count", "planned_sections", "errors", "warnings")}, ensure_ascii=False))
    return 0 if result["ready_for_review_delivery"] else 2


if __name__ == "__main__":
    raise SystemExit(main())

