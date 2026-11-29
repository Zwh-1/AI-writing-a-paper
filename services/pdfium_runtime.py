"""All in-process PDFium calls share one lock; OCR runs outside this section."""
import threading
from functools import wraps
PDFIUM_LOCK=threading.RLock()

def serialized(function):
    @wraps(function)
    def call(*args,**kwargs):
        with PDFIUM_LOCK:return function(*args,**kwargs)
    return call


def render_page(source,number=0,scale=2):
    import pypdfium2 as pdfium
    with PDFIUM_LOCK:
        doc=pdfium.PdfDocument(source)
        try:
            if not 0<=number<len(doc):raise ValueError('页码超出原件范围')
            page=doc[number];bitmap=None
            try:
                size=[page.get_width(),page.get_height()];bitmap=page.render(scale=scale)
                image=bitmap.to_pil().copy().convert('RGB');return image,size
            finally:
                if bitmap is not None:bitmap.close()
                page.close()
        finally:doc.close()


def page_count(source):
    import pypdfium2 as pdfium
    with PDFIUM_LOCK:
        doc=pdfium.PdfDocument(source)
        try:return len(doc)
        finally:doc.close()


def page_text(source,number):
    import pypdfium2 as pdfium
    with PDFIUM_LOCK:
        doc=pdfium.PdfDocument(source)
        try:
            page=doc[number];text=page.get_textpage()
            try:return text.get_text_bounded()
            finally:text.close();page.close()
        finally:doc.close()
