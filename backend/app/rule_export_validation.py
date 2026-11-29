"""Final-file verification and rule-aware output capabilities."""
import hashlib,subprocess
from pathlib import Path

def refresh_pdf(docx,pdf,tool,report):
    try:
        if tool=='office-com':
            from .office_renderer import render_path
            report['final_office_render']=render_path(docx,pdf,'docx')
        elif tool:
            result=subprocess.run([tool,'--headless','--convert-to','pdf','--outdir',str(Path(pdf).parent),str(docx)],capture_output=True,timeout=120)
            if result.returncode:raise ValueError(result.stderr.decode(errors='replace')[:500])
        else:raise ValueError('最终Word副本没有可用的同源PDF渲染器')
        if not Path(pdf).is_file():raise ValueError('最终PDF未生成')
        report['pdf_status']='generated_from_final_docx';report['pdf_source_sha256']=hashlib.sha256(Path(docx).read_bytes()).hexdigest()
        return True
    except Exception as error:
        report['pdf_status']='final_docx_render_failed';report['pdf_error']=str(error)[:800]
        # An earlier PDF must never masquerade as the final Word version.
        if Path(pdf).is_file():Path(pdf).rename(Path(pdf).with_suffix('.superseded.pdf'))
        return False
