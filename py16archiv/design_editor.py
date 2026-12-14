"""Tkinter editor for the in-game SFX screen (not the PDF cover)."""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path
from .canvas import load_p16canvas

from .design import COLOR_LABELS, DEFAULT_DESIGN, PRESETS, PREVIEW_PALETTE, normalize_design, draw_screen


def preview_color(index):
    return PREVIEW_PALETTE[index] if 0 <= index < len(PREVIEW_PALETTE) else '#777777'


class CanvasScreen:
    WIDTH, HEIGHT = 256, 224

    def __init__(self, canvas, scale=2):
        self.canvas, self.scale = canvas, scale
        self._image_key = None
        self._image = None

    def paint_canvas(self, design):
        key = (design['canvas'], design['canvas_transparent'], design['background'])
        if key != self._image_key:
            pixels = design['canvas']
            colors = [bytes.fromhex(preview_color(i)[1:]) for i in range(256)]
            if design['canvas_transparent']:
                colors[0] = colors[design['background']]
            w, h = int(self.WIDTH * self.scale), int(self.HEIGHT * self.scale)
            xs = [min(255, int(x / self.scale)) for x in range(w)]
            rows = [b''.join(colors[pixels[y * 256 + x]] for x in xs) for y in range(224)]
            data = b''.join(rows[min(223, int(y / self.scale))] for y in range(h))
            ppm = f'P6\n{w} {h}\n255\n'.encode('ascii') + data
            self._image = tk.PhotoImage(master=self.canvas, data=ppm, format='PPM')
            self._image_key = key
        self.canvas.create_image(0, 0, image=self._image, anchor='nw')

    def cls(self, color):
        self.canvas.delete('all')
        self.canvas.configure(bg=preview_color(color))

    def rectfill(self, x, y, w, h, color):
        s = self.scale
        self.canvas.create_rectangle(x * s, y * s, (x + w) * s, (y + h) * s, fill=preview_color(color), outline='')

    def text(self, value, x, y, color):
        s = self.scale
        self.canvas.create_text(
            x * s, y * s, text=value, anchor='nw', font=('Courier', -int(6 * s), 'bold'), fill=preview_color(color)
        )


class DesignEditor(ttk.Frame):
    def __init__(self, parent):
        super().__init__(parent, padding=10)
        self.vars = {
            key: tk.StringVar(self, str(value))
            for key, value in DEFAULT_DESIGN.items()
            if key in COLOR_LABELS or key == 'title'
        }
        self.canvas_pixels = b''
        self.canvas_name = tk.StringVar(self, 'No canvas loaded')
        self.canvas_transparent = tk.BooleanVar(self, True)
        self.show_header = tk.BooleanVar(self, True)
        self.stage = tk.StringVar(self, 'Ready to extract')
        self.role = tk.StringVar(self, 'background')
        self.swatches = {}
        self.message = tk.StringVar(self)
        ttk.Label(self, text='SFX screen designer', font=('TkDefaultFont', 14, 'bold')).pack(anchor='w')
        ttk.Label(self, text='Customize the extraction/start screen shown inside py-16.').pack(anchor='w', pady=(0, 8))
        top = ttk.Frame(self)
        top.pack(fill='x')
        ttk.Label(top, text='Title:').pack(side='left')
        ttk.Entry(top, textvariable=self.vars['title']).pack(side='left', fill='x', expand=True, padx=6)
        self.preset = tk.StringVar(self, 'Classic')
        presets = ttk.Combobox(top, values=list(PRESETS), textvariable=self.preset, state='readonly', width=12)
        presets.pack(side='left', padx=4)
        presets.bind('<<ComboboxSelected>>', lambda e: self.apply_preset(self.preset.get()))
        ttk.Button(top, text='Reset', command=lambda: self.apply_preset('Classic', reset_title=True)).pack(side='left')
        art = ttk.LabelFrame(self, text='Background artwork (.p16canvas)', padding=6)
        art.pack(fill='x', pady=(8, 0))
        ttk.Button(art, text='Import .p16canvas', command=self.import_canvas).grid(row=0, column=0, sticky='w')
        ttk.Button(art, text='Remove', command=self.remove_canvas).grid(row=0, column=1, padx=4)
        ttk.Label(art, textvariable=self.canvas_name, wraplength=380).grid(row=0, column=2, sticky='w')
        ttk.Checkbutton(art, text='Index 0 transparent', variable=self.canvas_transparent).grid(
            row=1, column=0, columnspan=2, sticky='w'
        )
        ttk.Checkbutton(art, text='Show title bar and title', variable=self.show_header).grid(
            row=1, column=2, sticky='w'
        )
        body = ttk.Frame(self)
        body.pack(fill='both', expand=True, pady=10)
        controls = ttk.LabelFrame(body, text='Palette indices', padding=6)
        controls.pack(side='left', fill='y', padx=(0, 10))
        for row, (key, label) in enumerate(COLOR_LABELS.items()):
            ttk.Radiobutton(controls, text=label, variable=self.role, value=key).grid(
                row=row, column=0, sticky='w', pady=3
            )
            ttk.Spinbox(controls, from_=0, to=255, width=4, textvariable=self.vars[key]).grid(row=row, column=1, padx=3)
            swatch = tk.Label(controls, width=2, relief='solid', bd=1)
            swatch.grid(row=row, column=2)
            swatch.bind('<Button-1>', lambda e, k=key: self.role.set(k))
            self.swatches[key] = swatch
        ttk.Label(controls, text='Select a role, then a color:').grid(
            row=10, column=0, columnspan=3, sticky='w', pady=(12, 4)
        )
        palette = ttk.Frame(controls)
        palette.grid(row=11, column=0, columnspan=3, sticky='w')
        for i, color in enumerate(PREVIEW_PALETTE):
            # Keep all index labels legible against their swatch.
            fg = '#000000' if i in (6, 7, 9, 10, 11, 12, 14, 15) else '#ffffff'
            tk.Button(
                palette,
                text=str(i),
                width=3,
                bg=color,
                fg=fg,
                activebackground=color,
                activeforeground=fg,
                command=lambda n=i: self.vars[self.role.get()].set(str(n)),
            ).grid(row=i // 4, column=i % 4, padx=1, pady=1)
        preview = ttk.LabelFrame(body, text='Live preview (256 × 224)', padding=6)
        preview.pack(side='left', fill='both', expand=True)
        stages = ttk.Combobox(
            preview,
            textvariable=self.stage,
            state='readonly',
            values=('Ready to extract', 'Extracting', 'Ready to start', 'Completed', 'Error'),
        )
        stages.pack(fill='x', pady=(0, 6))
        self.canvas = tk.Canvas(preview, width=384, height=336, highlightthickness=0)
        self.canvas.pack(anchor='center')
        self.screen = CanvasScreen(self.canvas, 1.5)
        # Tk font sizes must be integers; see CanvasScreen.text.
        ttk.Label(
            preview,
            text='Preview colors 0–15 are approximate.\nIndices 16–255 use a gray preview placeholder;\nactual colors come from the console palette.',
            justify='left',
            wraplength=380,
        ).pack(anchor='w', pady=8)
        ttk.Label(self, textvariable=self.message, foreground='#a32b2b', wraplength=680).pack(anchor='w')
        for var in (*self.vars.values(), self.stage, self.canvas_transparent, self.show_header):
            var.trace_add('write', self.refresh)
        self.refresh()

    def get_design(self):
        try:
            colors = {key: int(self.vars[key].get()) for key in COLOR_LABELS}
        except ValueError as exc:
            raise ValueError('Enter integer palette indices from 0 to 255.') from exc
        return normalize_design(
            dict(
                colors,
                title=self.vars['title'].get(),
                canvas=self.canvas_pixels,
                canvas_transparent=self.canvas_transparent.get(),
                show_header=self.show_header.get(),
            )
        )

    def import_canvas(self):
        path = filedialog.askopenfilename(
            parent=self, title='Import canvas', filetypes=[('P16 Canvas', '*.p16canvas'), ('All files', '*')]
        )
        if not path:
            return
        try:
            pixels = load_p16canvas(path)
        except (OSError, ValueError) as exc:
            messagebox.showerror('Invalid canvas', str(exc), parent=self)
            return
        self.canvas_pixels = pixels
        self.canvas_name.set(Path(path).name + ' (256 x 224)')
        self.refresh()

    def remove_canvas(self):
        self.canvas_pixels = b''
        self.canvas_name.set('No canvas loaded')
        self.refresh()

    def apply_preset(self, name, reset_title=False):
        design = dict(DEFAULT_DESIGN, **PRESETS[name])
        for key in COLOR_LABELS:
            self.vars[key].set(str(design[key]))
        if reset_title:
            self.vars['title'].set(design['title'])
            self.remove_canvas()
            self.canvas_transparent.set(True)
            self.show_header.set(True)
        self.preset.set(name)

    def refresh(self, *args):
        try:
            design = self.get_design()
        except ValueError as exc:
            self.message.set(str(exc))
            return
        self.message.set('')
        for key, widget in self.swatches.items():
            widget.configure(bg=preview_color(design[key]))
        state, text = {
            'Ready to extract': (0, 'PRESS Z OR (A) TO EXTRACT...'),
            'Extracting': (2, 'EXTRACTING...'),
            'Ready to start': (3, 'DONE! PRESS Z TO START'),
            'Completed': (4, 'DONE! 24 FILES EXTRACTED.'),
            'Error': (5, 'EXTRACT ERROR: FILE INTEGRITY CHECK FAILED'),
        }[self.stage.get()]
        draw_screen(self.screen, design, state, text, 'extracted_p16_example_game', self.screen.paint_canvas)
