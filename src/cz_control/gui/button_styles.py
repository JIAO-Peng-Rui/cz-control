"""Rounded ttk button chrome, without replacing native button behaviour.

Small transparent PNG tiles are stretched in nine slices. Corners keep their
radius at every button size; no Pillow dependency, files or network are needed.
"""

import base64
from functools import lru_cache
import struct
import tkinter as tk
import zlib


SIZE = 28
RADIUS = 9
SLICE = 10


@lru_cache(maxsize=3)
def _mask(inset: int) -> tuple[int, ...]:
    radius = RADIUS - inset
    result = []
    for y in range(SIZE):
        for x in range(SIZE):
            covered = 0
            for sy in range(4):
                for sx in range(4):
                    px, py = x + (sx + .5) / 4, y + (sy + .5) / 4
                    dx = max(inset + radius - px, px - (SIZE - inset - radius), 0)
                    dy = max(inset + radius - py, py - (SIZE - inset - radius), 0)
                    covered += (inset <= px <= SIZE - inset and inset <= py <= SIZE - inset
                                and dx * dx + dy * dy <= radius * radius)
            result.append(round(255 * covered / 16))
    return tuple(result)


def rounded_tile_png(fill: str, focus: str | None = None) -> bytes:
    """Return an antialiased RGBA tile; focus gets an inset rounded ring."""
    color = tuple(int(fill[i:i + 2], 16) for i in (1, 3, 5))
    ring_color = tuple(int(focus[i:i + 2], 16) for i in (1, 3, 5)) if focus else color
    outer = _mask(0)
    ring_outer, ring_inner = (_mask(2), _mask(4)) if focus else (outer, outer)
    rows = bytearray()
    for y in range(SIZE):
        rows.append(0)  # PNG filter: none
        for x in range(SIZE):
            i = y * SIZE + x
            ring = (ring_outer[i] - ring_inner[i]) / 255
            rows.extend(round(c * (1 - ring) + f * ring) for c, f in zip(color, ring_color))
            rows.append(outer[i])

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", SIZE, SIZE, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))


def install_button_styles(style, master, palettes, *, font, disabled_fill, disabled_text, surfaces):
    """Install styles once per application and retain all Tk image references."""
    existing = getattr(master, "_cz_button_images", None)
    if existing is not None:
        return existing
    images = []
    for index, (name, spec) in enumerate(palettes.items()):
        normal, hover, pressed, foreground, focus, padding, button_font = spec

        def tile(fill, ring=None):
            image = tk.PhotoImage(master=master, data=base64.b64encode(rounded_tile_png(fill, ring)).decode("ascii"))
            images.append(image)
            return image

        idle = tile(normal)
        disabled = tile(disabled_fill)
        down = tile(pressed)
        active_focus = tile(hover, focus)
        focused = tile(normal, focus)
        active = tile(hover)
        element = f"CZButton{index}.surface"
        style.element_create(element, "image", idle,
                             ("disabled", disabled), ("pressed", down),
                             ("active", "focus", active_focus), ("focus", focused), ("active", active),
                             border=SLICE, padding=0, width=0, height=0, sticky="nsew")
        style.layout(name, [(element, {"sticky":"nsew", "children":[
            ("Button.padding", {"sticky":"nsew", "children":[
                ("Button.label", {"sticky":"nsew"})]})]})])
        style.configure(name, font=button_font or font, padding=padding, anchor="center",
                        background=surfaces[1] if name.startswith("Workspace") else surfaces[2],
                        foreground=foreground, borderwidth=0,
                        relief="flat", shiftrelief=0)
        # ttk paints a rectangular background *before* the image. Keep that
        # backdrop equal to the parent, or transparent corners look square.
        backdrop = surfaces[1] if name.startswith("Workspace") else surfaces[2]
        style.map(name, background=[("disabled", backdrop), ("!disabled", backdrop)],
                  foreground=[("disabled", disabled_text), ("pressed", foreground), ("active", foreground)])
        for surface in surfaces:
            surface_style = f"CZSurface{surface[1:]}.{name}"
            style.configure(surface_style, background=surface)
            style.map(surface_style, background=[("disabled", surface), ("!disabled", surface)])

    def match_parent_surface(event):
        button = event.widget
        if isinstance(button, str):
            return  # a button Tk built itself (for example its own message box)
        name = str(button.cget("style") or "TButton")
        if name.startswith("CZSurface"):
            name = name.split(".", 1)[1]
        if name not in palettes:
            return
        parent = button.master
        surface = surfaces[2]
        while parent is not None:
            try:
                parent_style = str(parent.cget("style") or parent.winfo_class())
                candidate = style.lookup(parent_style, "background")
            except tk.TclError:
                try:
                    candidate = parent.cget("background")
                except tk.TclError:
                    candidate = ""
            if candidate in surfaces:
                surface = candidate
                break
            parent = getattr(parent, "master", None)
        target_style = f"CZSurface{surface[1:]}.{name}"
        # Mapping a workspace again must not invalidate button geometry when
        # its surface has not changed.
        if str(button.cget("style")) != target_style:
            button.configure(style=target_style)

    # Presentation only. Class bindings preserve all native commands, keyboard
    # activation and the explicit press/release bindings of hold-to-move arrows.
    master.bind_class("TButton", "<Map>", match_parent_surface, add="+")
    master._cz_button_images = tuple(images)
    return master._cz_button_images
