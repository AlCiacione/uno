import tkinter as tk

from .. import config
from ..core import state


class StatusUI:
    """Piccolo semaforo 20x20 in alto a destra: colore = stato di Uno."""

    def __init__(self):
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        w = self.root.winfo_screenwidth()
        self.root.geometry(f"20x20+{w - 40}+20")
        self.root.configure(bg='black')

        self.canvas = tk.Canvas(self.root, width=20, height=20, bg='black', highlightthickness=0)
        self.canvas.pack()
        self.circle = self.canvas.create_oval(2, 2, 18, 18, fill=config.UI_COLOR_IDLE, outline="")

        self.root.after(60, self._poll)

    def _poll(self):
        for color in state.poll_status():
            self.canvas.itemconfig(self.circle, fill=color)
        self.root.after(60, self._poll)

    def run(self):
        self.root.mainloop()
