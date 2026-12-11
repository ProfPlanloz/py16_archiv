"""SFX screen styles and a shared renderer for cartridge and desktop preview."""

from ._version import __version__

COLOR_LABELS = {
    'background': 'Background',
    'header': 'Title bar',
    'title_color': 'Title text',
    'text': 'Status text',
    'success': 'Success text',
    'error': 'Error text',
    'path': 'Target folder text',
    'button': 'Action button',
    'button_text': 'Button text',
}
DEFAULT_DESIGN = dict(
    title='P16ARCHIV SFX CART ' + __version__,
    background=1,
    header=8,
    title_color=7,
    text=7,
    success=11,
    error=8,
    path=6,
    button=12,
    button_text=7,
    canvas=b'',
    canvas_transparent=True,
    show_header=True,
)
PRESETS = {
    'Classic': {},
    'DOOM': dict(background=0, header=2, title_color=10, text=7, success=10, error=8, path=6, button=8, button_text=7),
    'Terminal': dict(
        background=0, header=3, title_color=11, text=11, success=11, error=8, path=6, button=3, button_text=7
    ),
    'Ocean': dict(
        background=1, header=12, title_color=7, text=7, success=11, error=14, path=6, button=13, button_text=7
    ),
    'Light': dict(background=7, header=1, title_color=7, text=0, success=3, error=2, path=5, button=1, button_text=7),
}
# Approximate conventional first 16 colors. The actual engine palette is not
# shipped with this package; higher indices have no assumed RGB mapping.
PREVIEW_PALETTE = [
    '#000000',
    '#1d2b53',
    '#7e2553',
    '#008751',
    '#ab5236',
    '#5f574f',
    '#c2c3c7',
    '#fff1e8',
    '#ff004d',
    '#ffa300',
    '#ffec27',
    '#00e436',
    '#29adff',
    '#83769c',
    '#ff77a8',
    '#ffccaa',
]


def normalize_design(design=None):
    if design is None:
        return DEFAULT_DESIGN.copy()
    if not isinstance(design, dict) or set(design) - set(DEFAULT_DESIGN):
        raise ValueError('Invalid SFX design fields')
    result = dict(DEFAULT_DESIGN, **design)
    title = result['title']
    if not isinstance(title, str) or not 1 <= len(title) <= 60 or any(not 32 <= ord(c) <= 126 for c in title):
        raise ValueError('Title must contain 1–60 printable ASCII characters')
    for key in COLOR_LABELS:
        if type(result[key]) is not int or not 0 <= result[key] <= 255:
            raise ValueError(key + ': palette index must be an integer from 0 to 255')
    if not isinstance(result['canvas'], bytes) or len(result['canvas']) not in (0, 256 * 224):
        raise ValueError('Canvas must be empty or 57344 bytes of palette indices')
    for key in ('canvas_transparent', 'show_header'):
        if type(result[key]) is not bool:
            raise ValueError(key + ': expected a boolean')
    return result


# Shared drawing source: only this fixed, trusted source is compiled for preview.
# Runtime uses existing py16 graphics calls; no GUI dependencies inside carts.
DRAW_SOURCE = '''def _draw_screen(p, design, state, status, dest, canvas_draw=None):
    p.cls(0 if design['canvas'] and not design['canvas_transparent'] else design['background'])
    if design['canvas'] and canvas_draw is not None:
        canvas_draw(design)
    if design['show_header']:
        p.rectfill(0, 0, p.WIDTH, 16, design['header'])
        p.text(design['title'], 4, 6, design['title_color'])
    status_color = design['error'] if state == 5 else design['success'] if state >= 3 else design['text']
    for i in range(0, min(len(status), 300), 60):
        p.text(status[i:i+60], 4, 30 + (i//60)*8, status_color)
    if state >= 3 and dest:
        p.text('TARGET FOLDER:', 4, 82, design['path'])
        for i in range(0, min(len(dest), 240), 60):
            p.text(dest[i:i+60], 4, 92 + (i//60)*8, design['path'])
    if state in (0, 3):
        p.rectfill(24, 176, 208, 24, design['button'])
        label = 'Z / A - EXTRACT' if state == 0 else 'Z / A - START GAME'
        p.text(label, (p.WIDTH - len(label)*4)//2, 185, design['button_text'])
'''
_scope = {}
exec(DRAW_SOURCE, _scope)
draw_screen = _scope['_draw_screen']
