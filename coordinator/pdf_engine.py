"""Bounded PDFium parsing/text/rendering, with one process-wide native lock.

No native PDFium handle escapes the lock; returned raster bytes own their memory.
Parsing confirms an openable PDF/page count, not complete structural semantics.
"""
from contextlib import contextmanager
import importlib.util
import math
from threading import RLock

from .files import no_links

PDFIUM_LOCK=RLock()
MAX_RENDER_PIXELS=20_000_000


class PdfError(ValueError):pass


def available():
    try:return importlib.util.find_spec('pypdfium2') is not None
    except (ImportError,ValueError):return False


@contextmanager
def _document(path):
    path=no_links(path)
    if not path.is_file():raise PdfError('PDF_SOURCE_MISSING')
    if not available():raise PdfError('PDF_ENGINE_UNAVAILABLE')
    with PDFIUM_LOCK:
        import pypdfium2
        document=None
        try:
            document=pypdfium2.PdfDocument(str(path))
            if len(document)<1:raise PdfError('PDF_HAS_NO_READABLE_PAGES')
            yield document
        except pypdfium2.PdfiumError as error:
            raise PdfError('PDF_UNREADABLE: '+str(error)) from error
        finally:
            if document is not None:document.close()


def pdf_info(path):
    with _document(path) as document:
        return dict(page_count=len(document),pdf_validation='PDFIUM_PARSEABLE')


def extract_pages(path,pages=None):
    """Return [{page_index, page_number, text}], reading only requested pages."""
    with _document(path) as document:
        selected=range(len(document)) if pages is None else list(pages)
        result=[]
        for index in selected:
            if type(index) is not int or not 0<=index<len(document):raise PdfError('PDF_PAGE_OUT_OF_RANGE')
            page=document[index]
            try:
                textpage=page.get_textpage()
                try:text=textpage.get_text_range()
                finally:textpage.close()
                result.append(dict(page_index=index,page_number=index+1,text=text))
            finally:page.close()
        return result


def search_pages(path,query,*,cancel=None,page_index=None):
    """Yield detached page-search facts without locking out the PDF viewer.

    A native document stays local to this generator; every native access,
    including open/close, is serialized. No native handle is returned. The lock
    is released before each yield, so long searches can render and cancel.
    """
    if not isinstance(query,str) or not query.strip():raise PdfError('PDF_SEARCH_QUERY_REQUIRED')
    query=query.strip();path=no_links(path)
    if not path.is_file():raise PdfError('PDF_SOURCE_MISSING')
    if not available():raise PdfError('PDF_ENGINE_UNAVAILABLE')
    import pypdfium2
    document=None
    try:
        with PDFIUM_LOCK:
            document=pypdfium2.PdfDocument(str(path));total=len(document)
            if total<1:raise PdfError('PDF_HAS_NO_READABLE_PAGES')
        for index in (range(total) if page_index is None else (page_index,)):
            if cancel and cancel():raise InterruptedError('PDF_SEARCH_CANCELLED')
            with PDFIUM_LOCK:
                page=document[index]
                try:
                    textpage=page.get_textpage()
                    try:
                        text=textpage.get_text_range();rectangles=[];searcher=textpage.search(query,match_case=False)
                        try:
                            for _ in range(100):
                                match=searcher.get_next()
                                if match is None:break
                                textpage.count_rects()
                                for n in range(textpage.count_rects(*match)):rectangles.append(list(textpage.get_rect(n)))
                        finally:searcher.close()
                        start=text.casefold().find(query.casefold())
                        hit=dict(snippet=text[max(0,start-45):max(0,start)+len(query)+100],rectangles=rectangles,coordinate_space='PDF_POINTS') if start>=0 or rectangles else None
                        value=dict(page_index=index,page_number=index+1,page_count=total,text_present=bool(text.strip()),hit=hit)
                    finally:textpage.close()
                finally:page.close()
            yield value
    except pypdfium2.PdfiumError as error:raise PdfError('PDF_UNREADABLE: '+str(error)) from error
    finally:
        if document is not None:
            with PDFIUM_LOCK:document.close()


def _fit_scale(page_width, page_height, viewport, mode, rotation):
    """Calculate an honest one-pass PDFium scale, before raster allocation."""
    if mode not in ('width', 'window') or rotation not in (0, 90, 180, 270):
        raise PdfError('PDF_FIT_PARAMETERS_INVALID')
    if (not isinstance(viewport, (tuple, list)) or len(viewport) != 2
            or any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
                   for value in viewport)):
        raise PdfError('PDF_FIT_PARAMETERS_INVALID')
    width, height = (page_height, page_width) if rotation in (90, 270) else (page_width, page_height)
    if width <= 0 or height <= 0:
        raise PdfError('PDF_PAGE_DIMENSIONS_INVALID')
    w, h = viewport
    scale = max(1, w - 24) / width
    if mode == 'window':
        scale = min(scale, max(1, h - 24) / height)
    return max(.05, min(4, round(scale, 2)))


def render_page(path, page_index, scale=1.0, rotation=0, *, fit_mode=None, viewport=None):
    """Return independent raster bytes; fitted views render at final scale once.

    ``fit_mode`` and ``viewport`` are optional and do not alter existing clients.
    PDF content is never modified. The native document/bitmap are lock-scoped.
    """
    if (type(scale) not in (int,float) or not math.isfinite(scale) or not 0<scale<=4
            or type(rotation) is not int or rotation not in (0,90,180,270)
            or (fit_mode is not None and fit_mode not in ('width', 'window'))):
        raise PdfError('PDF_RENDER_PARAMETERS_INVALID')
    if fit_mode is not None and viewport is None:
        raise PdfError('PDF_FIT_PARAMETERS_INVALID')
    with _document(path) as document:
        if type(page_index) is not int or not 0<=page_index<len(document):raise PdfError('PDF_PAGE_OUT_OF_RANGE')
        page=document[page_index]
        try:
            width,height=page.get_size()
            effective=_fit_scale(width,height,viewport,fit_mode,rotation) if fit_mode else scale
            projected=(height,width) if rotation in (90,270) else (width,height)
            if math.ceil(projected[0]*effective)*math.ceil(projected[1]*effective)>MAX_RENDER_PIXELS:
                raise PdfError('PDF_RENDER_PIXEL_LIMIT')
            import pypdfium2.raw as raw
            bitmap=page.render(scale=effective,rotation=rotation,force_bitmap_format=raw.FPDFBitmap_BGRx)
            try:
                return dict(width=bitmap.width,height=bitmap.height,stride=bitmap.stride,
                            pixels=bytes(bitmap.buffer),format='BGRX',page_index=page_index,page_count=len(document),
                            render_scale=effective,page_size=(width,height))
            finally:bitmap.close()
        finally:page.close()
