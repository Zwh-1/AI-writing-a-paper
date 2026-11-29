"""Local extraction diagnostics; extraction and human approval are independent."""
from . import db
PARSER_VERSION = "0.6.0-literature-regions"

def key(fid): return "material_parse:" + fid

def save(fid, report):
    report["parser_version"] = PARSER_VERSION
    report["updated_at"] = db.now()
    db.set_setting(key(fid), report)

def summary(file, include_pages=False):
    stored = db.setting(key(file["id"]), {})
    if stored.get("sha256") != file["sha256"]: stored = {}
    states = stored.get("page_states", {})
    pages = db.rows("SELECT id,page_number,has_visual,review_state,length(trim(text)) AS chars FROM pages WHERE file_id=? ORDER BY page_number", (file["id"],))
    ocr_pages = {r["page_id"] for r in db.rows("SELECT DISTINCT page_id FROM sources WHERE file_id=? AND method='windows_ocr'", (file["id"],))}
    details = []
    for page in pages:
        state = dict(states.get(page["id"], {}))
        state.update({k:page[k] for k in ("id", "page_number", "review_state", "chars")})
        if "ocr_state" not in state:
            state["ocr_state"] = "legacy_ocr" if page["id"] in ocr_pages else "pending" if page["has_visual"] else "not_needed"
        state.setdefault("errors", [])
        if state['ocr_state']=='not_needed' and page['review_state']=='unreviewed' and (state.get('native_issues') or any(r.get('kind') in ('figure','formula') for r in state.get('visual_regions',[]))):
            state['ocr_state']='pending';state['ocr_requirement_changed']=True
        from .local_ocr import OCR_VERSION,recognition_runtime
        if state['ocr_state'] in ('complete','no_text') and page['review_state']=='unreviewed':
            signature=recognition_runtime(state.get('language','zh-Hans-CN'))['fingerprint']
            if state.get('ocr_version')!=OCR_VERSION or state.get('runtime',{}).get('fingerprint')!=signature:state['ocr_state']='legacy_ocr'
        state["machine_ocr_state"] = state["ocr_state"]
        if page["review_state"] in ("reviewed", "not_applicable") and state["ocr_state"] not in ("complete", "no_text", "not_needed"):
            state["ocr_state"] = "reviewed" if page["review_state"] == "reviewed" else "excluded"
        details.append(state)
    pending = sum(p["review_state"] == "unreviewed" and p["ocr_state"] in ("pending", "running", "legacy_ocr") for p in details)
    failed = sum(p["review_state"] == "unreviewed" and (p["ocr_state"] in ("failed", "partial", "unavailable") or bool(p["errors"]) or bool(p.get('native_issues')) and p['ocr_state'] not in ('complete','reviewed')) for p in details)
    completed = sum(p["machine_ocr_state"] in ("complete", "no_text") for p in details)
    excluded = sum(p["review_state"] == "not_applicable" for p in details)
    reviewed = sum(p["review_state"] == "reviewed" for p in details)
    if file["status"] in ("queued", "parsing", "failed"):
        state = file["status"]
    elif pending: state = "ocr_pending"
    elif failed: state = "partial"
    else: state = "extracted"
    labels = {"queued":"等待解析", "parsing":"正在解析", "failed":"解析失败", "ocr_pending":"待补图片识别", "partial":"解析有缺项", "extracted":"内容已提取"}
    result = {"state":state, "label":labels[state], "pages":len(pages), "ocr_pending_pages":pending, "ocr_failed_pages":failed, "ocr_completed_pages":completed, "reviewed_pages":reviewed, "excluded_pages":excluded, "unreviewed_pages":len(pages)-reviewed-excluded, "sparse_pages":sum(p["chars"] < 40 for p in details), "parser_version":stored.get("parser_version", "legacy"), "repair_needed":state in ("failed", "ocr_pending", "partial") or (file["extension"] in (".pptx", ".pdf", ".docx") and stored.get("native_version") != PARSER_VERSION), "external_requests":False, "updated_at":stored.get("updated_at")}
    head=db.one('SELECT p.id,p.engine,p.strategy FROM knowledge_heads h JOIN knowledge_parses p ON p.id=h.parse_id WHERE h.file_id=?',(file['id'],))
    from .document_structure import ENGINE
    native_old=bool(head and str(head['engine']).startswith('native-') and head['engine']!=ENGINE)
    result['repair_needed']=result['repair_needed'] or native_old
    result['repair_reasons']=[reason for condition,reason in [(native_old,'结构解析版本待迁移'),(stored.get('native_version')!=PARSER_VERSION,'原生提取版本待更新'),(pending>0,'存在待识别页面'),(failed>0,'存在提取失败或缺项')] if condition]
    result['quality_dimensions']={'text':state,'version':'migration_required' if result['repair_needed'] else 'current','reading_order':'reviewed' if reviewed+excluded==len(pages) and pages else 'needs_review','tables_and_formulas':'needs_original_review' if any(p.get('visual_regions') or p.get('warnings') for p in details) else 'not_assessed','semantic_support':'claim_specific_check_required'}
    result['warning_pages']=sum(bool(p.get('warnings')) for p in details)
    result['current_parse_id']=head['id'] if head else None
    if include_pages: result["page_states"] = details
    return result
