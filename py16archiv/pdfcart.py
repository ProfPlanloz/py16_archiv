"""Write a cart straight into a PDF cartridge, without opening it in an editor.

Large SFX carts hold their whole payload in one line of code. Text editors and
IDEs often freeze on such a line; nothing here ever displays it.
"""

import base64
import io
import os
from pathlib import Path

MAX_IMAGES = 16  # same limits as the F7 editor of py-16
MAX_IMAGE_SIDE = 1000
MAX_IMAGE_BYTES = 300 * 1024
FONTS = ('helvetica', 'courier', 'times', 'pixel')


def _engine():
    # py16 is only needed here; its window is never shown.
    os.environ.setdefault('PYGAME_HIDE_SUPPORT_PROMPT', '1')
    os.environ['SDL_VIDEODRIVER'] = os.environ['SDL_AUDIODRIVER'] = 'dummy'
    try:
        import PIL  # noqa: F401
        import pypdf  # noqa: F401
        import reportlab  # noqa: F401
        from py16 import cart_pdf, core, state
    except ImportError as exc:
        raise RuntimeError(f'PDF export needs: pip install "py-16[pdf]" pillow ({exc})') from exc
    if getattr(state, 'sprite_sheet', None) is None:
        core._init_engine()
    return cart_pdf, core, state


def _color(value, palette):
    """Palette index (0-255) or #RRGGBB, which selects the nearest palette color."""
    text = str(value).strip()
    if text.startswith('#') and len(text) == 7:
        rgb = [int(text[i : i + 2], 16) for i in (1, 3, 5)]
        return min(range(len(palette)), key=lambda i: sum((a - b) ** 2 for a, b in zip(rgb, palette[i])))
    index = int(text)
    if not 0 <= index < len(palette):
        raise ValueError('Color must be 0-255 or #RRGGBB: ' + text)
    return index


def _native_size(img):
    """Undo an exact 2x-8x pixel upscale; the PDF export enlarges pictures itself."""
    for scale in range(8, 1, -1):
        if img.width % scale == 0 and img.height % scale == 0:
            small = img.resize((img.width // scale, img.height // scale), 0)
            if min(small.size) >= 32 and small.resize(img.size, 0).tobytes() == img.tobytes():
                return small
    return img


def _png(path, side, limit=None, keep_black=False):
    from PIL import Image

    with Image.open(path) as source:
        img = source.convert('RGBA')
    flat = Image.new('RGBA', img.size, (0, 0, 0, 255))
    flat.alpha_composite(img)
    img = _native_size(flat.convert('RGB'))
    if max(img.size) > side:
        img.thumbnail((side, side), Image.LANCZOS)
    if keep_black:
        # The cover treats pure black as transparent; keep it black.
        mask = img.convert('L').point(lambda v: 255 if v == 0 else 0)
        img.paste((1, 1, 1), mask=mask)
    while True:
        buffer = io.BytesIO()
        img.save(buffer, 'PNG', optimize=True)
        if limit is None or buffer.tell() <= limit or max(img.size) < 64:
            return base64.b64encode(buffer.getvalue()).decode('ascii')
        buffer = io.BytesIO()
        img.save(buffer, 'JPEG', quality=88)
        if buffer.tell() <= limit:
            return base64.b64encode(buffer.getvalue()).decode('ascii')
        img = img.resize((img.width * 3 // 4, img.height * 3 // 4), Image.LANCZOS)


def write_pdf(
    script,
    output,
    *,
    title=None,
    author=None,
    cover=None,
    shots=(),
    background=None,
    band=None,
    title_color=None,
    author_color=None,
    font=None,
    title_size=None,
):
    """Create the PDF cartridge and read it back. ``shots``: (path, caption) pairs."""
    if len(shots) > MAX_IMAGES:
        raise ValueError(f'At most {MAX_IMAGES} screenshots')
    cart_pdf, core, state = _engine()
    meta = {}
    if cover:
        meta.update(cover_style='custom', custom_image=_png(cover, 600, keep_black=True))
    for key, value in (
        ('color_bg', background),
        ('color_band', band),
        ('color_title_text', title_color),
        ('color_author_text', author_color),
    ):
        if value is not None:
            meta[key] = _color(value, core.PALETTE)
    if font:
        meta['font'] = font
    if title_size:
        meta['title_size'] = title_size
    if shots:
        meta['manual_images'] = [
            {'name': Path(path).name, 'data': _png(path, MAX_IMAGE_SIDE, MAX_IMAGE_BYTES), 'caption': caption}
            for path, caption in shots
        ]
    state.cart_code = script
    state.cart_code_file = None
    state.cart_meta = meta
    if hasattr(state, 'ce_lines'):
        state.ce_lines = script.split('\n')  # the export prefers the editor buffer
    temp = Path(output).with_name('.' + Path(output).name + '.part.pdf')
    try:
        if not cart_pdf.export_pdf(str(temp), title=title or cart_pdf._derive_title(str(output)), author=author):
            raise RuntimeError('py-16 could not write the PDF')
        import json
        from pypdf import PdfReader

        reader = PdfReader(str(temp))
        if json.loads(reader.attachments['cart.p16'][0])['code'] != script:
            raise RuntimeError('PDF check failed: embedded cart differs')
        pages = len(reader.pages)
        os.replace(temp, output)
    finally:
        temp.unlink(missing_ok=True)
    return pages
