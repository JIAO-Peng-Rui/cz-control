"""Scrollable forms that keep larger text accessible on smaller screens."""

import tkinter as tk
from tkinter import ttk


class ScrollablePanel(ttk.Frame):
    def __init__(
        self, parent: tk.Misc, *, width: int, height: int,
        background: str, content_style: str = "TFrame",
    ) -> None:
        super().__init__(parent)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(
            self, width=width, height=height, background=background,
            highlightthickness=0, bd=0,
        )
        self.canvas.grid(row=0, column=0, sticky="nsew")
        # Keep trackpad/wheel scrolling without permanent scrollbar chrome.
        self.content = ttk.Frame(self.canvas, style=content_style)
        self._window = self.canvas.create_window(0, 0, window=self.content, anchor="nw")
        self.canvas.bind("<Configure>", self._resize_content)
        self.content.bind("<Configure>", self._update_region)
        self._top = self.winfo_toplevel()
        self._wheel_binding = self._top.bind("<MouseWheel>", self._wheel, add=True)
        self.bind("<Destroy>", self._destroy_binding, add=True)

    def _resize_content(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window, width=max(1, event.width))

    def _update_region(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _wheel(self, event: tk.Event) -> str | None:
        widget = event.widget
        # A toplevel binding sees its descendants, so filter by ownership.
        while widget is not None and widget is not self:
            widget = getattr(widget, "master", None)
        if widget is None or not event.delta:
            return None
        # Let multiline logs/instructions scroll themselves.
        if isinstance(event.widget, tk.Text):
            return None
        region = self.canvas.bbox("all")
        if region is None or region[3] <= self.canvas.winfo_height():
            return None
        steps = int(-event.delta / 120) or (-1 if event.delta > 0 else 1)
        self.canvas.yview_scroll(steps, "units")
        return "break"

    def _destroy_binding(self, event: tk.Event) -> None:
        if event.widget is self:
            self._top.unbind("<MouseWheel>", self._wheel_binding)
