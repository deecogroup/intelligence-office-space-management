"""Fonts for billing's PDFs (`invoice_pdf`): the bundled DejaVu faces (full Vietnamese
coverage), registered once; the PDFs embed them so the accents render anywhere.

The monthly-list PDF that used to live here was never attached or served (DC-61 review 2.5):
the email attaches the vehicle list and the invoice from `invoice_pdf`.
"""

import importlib.resources

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

_FONT = "DejaVuSans"
_FONT_BOLD = "DejaVuSans-Bold"
_fonts_registered = False


def _ensure_fonts() -> None:
    """Register the bundled DejaVu faces once (idempotent, process-wide)."""
    global _fonts_registered
    if _fonts_registered:
        return
    fonts_dir = importlib.resources.files("deeco.modules.billing").joinpath("assets/fonts")
    for name, filename in ((_FONT, "DejaVuSans.ttf"), (_FONT_BOLD, "DejaVuSans-Bold.ttf")):
        with importlib.resources.as_file(fonts_dir.joinpath(filename)) as path:
            pdfmetrics.registerFont(TTFont(name, str(path)))
    pdfmetrics.registerFontFamily(_FONT, normal=_FONT, bold=_FONT_BOLD)
    _fonts_registered = True
