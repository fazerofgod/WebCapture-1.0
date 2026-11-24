"""Thème visuel de Web Capture : jetons, polices, icônes SVG, widgets.

Référence : docs/DESIGN_SYSTEM.md. Aucune dépendance hors bibliothèque
standard et Pillow. Le thème ttk de base est 'clam' car le thème natif
'aqua' de macOS ignore les couleurs de fond. Les widgets arrondis (boutons,
cartes, pastilles, interrupteurs, contrôle segmenté, tableau) sont dessinés
sur des Canvas ; les icônes sont des SVG à traits fins chargés nativement par
Tk 9 (repli : pictogramme PIL si le format SVG n'est pas disponible).
"""

from __future__ import annotations

import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

from site_map import PALETTE as BRANCH_PALETTE

# --- Jetons de couleur (DESIGN_SYSTEM.md) -------------------------------
CANVAS = "#F5F5F6"
SIDEBAR = "#FAFAFA"
SURFACE = "#FFFFFF"
SURFACE_MUTED = "#F5F5F5"
BORDER = "#E9EAEB"
BORDER_STRONG = "#D5D7DA"
INK = "#0A0D12"
TEXT_SECONDARY = "#535862"
# Écart volontaire avec #717680 (DESIGN_SYSTEM) : 4,37:1 sur la barre latérale et
# 4,18:1 sur les en-têtes de tableau < 4,5:1 exigé ; #6B7079 passe partout.
TEXT_TERTIARY = "#6B7079"
ACCENT = "#7F56D9"
ACCENT_SOFT = "#F4F3FF"
ACCENT_BORDER = "#D9D6FE"
SUCCESS, SUCCESS_SOFT = "#067647", "#ECFDF3"
WARNING, WARNING_SOFT = "#B54708", "#FFFAEB"
DANGER, DANGER_SOFT = "#B42318", "#FEF3F2"
INFO, INFO_SOFT = "#175CD3", "#EFF8FF"
NEUTRAL, NEUTRAL_SOFT = "#414651", "#F5F5F5"
DOT_OK = "#17B26A"
SHADOW = "#EEEFF1"
OFF_TRACK = "#E9EAEB"
DISABLED_TEXT = "#A4A7AE"
DISABLED_FILL = "#F5F5F5"

# Alias conservés pour le code de dessin existant (carte, inspecteur).
BG = CANVAS
TEXT = INK
MUTED = TEXT_SECONDARY
SURFACE_2 = SURFACE_MUTED
ACCENT_DARK = "#6941C6"
SUCCESS_TEXT = SUCCESS
EDGE = BORDER_STRONG
CONSOLE_BG = "#F5F5F6"
CONSOLE_FG = INK

# Échelle typographique en PIXELS (Tk applique un facteur ~1,33 aux tailles
# en points sur macOS : « 14 » s'affichait en ~19 px). Les tailles sont
# passées négatives à Tk, ce qui signifie « pixels » et évite cet agrandissement.
# Échelle resserrée : 11 (méta) · 13 (corps) · 14 (titre de section)
# · 20 (titre de page) · 22 (chiffre de statistique).
SIZE_SMALL, SIZE_BODY, SIZE_TITLE, SIZE_PAGE, SIZE_STAT = 11, 13, 14, 20, 22
# Espacements (4, 8, 12, 16, 24, 32).
SPACE_1, SPACE_2, SPACE_3, SPACE_4, SPACE_5, SPACE_6 = 4, 8, 12, 16, 24, 32
RADIUS_CARD, RADIUS_CONTROL, RADIUS_PILL = 12, 8, 6


def luminance(color: str) -> float:
    def channel(value):
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def contrast(foreground: str, background: str) -> float:
    a, b = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


# --- Statuts : libellé texte + glyphe + couleurs (jamais la couleur seule) --
def status_info(status: str | None, has_screenshot: bool = False) -> dict:
    """Retourne libellé, glyphe, icône et couleurs d'un statut."""
    table = {
        "captured": ("Capturée", "✓", SUCCESS, SUCCESS_SOFT, "image"),
        "analyzed": ("Analysée seulement", "◐", INFO, INFO_SOFT, "file"),
        "degraded": ("Capture dégradée", "⚠", WARNING, WARNING_SOFT, "alert"),
        "capture_error": ("Échec de capture", "✕", DANGER, DANGER_SOFT, "alert"),
        "blocked": ("Bloquée par robots", "⛔", NEUTRAL, NEUTRAL_SOFT, "lock"),
        "error": ("Erreur", "✕", DANGER, DANGER_SOFT, "alert"),
        "external": ("Destination externe", "↗", NEUTRAL, NEUTRAL_SOFT,
                     "external"),
        "resource": ("Ressource", "▤", INFO, INFO_SOFT, "file"),
        "duplicate": ("Doublon (redirection)", "⧉", NEUTRAL, NEUTRAL_SOFT,
                      "copy"),
        "pending": ("En attente", "…", NEUTRAL, NEUTRAL_SOFT, "file"),
        "not_analyzed": ("Non analysée", "○", NEUTRAL, NEUTRAL_SOFT, "file"),
        "live": ("En cours", "●", ACCENT, ACCENT_SOFT, "map"),
    }
    if status == "success":
        key = "captured" if has_screenshot else "analyzed"
    elif status in {"error", "blocked", "external", "resource", "duplicate",
                    "pending", "not_analyzed", "live", "capture_error",
                    "degraded"}:
        key = status
    else:
        key = "not_analyzed"
    label, glyph, fg, bg, icon = table[key]
    return {"key": key, "label": label, "glyph": glyph, "fg": fg, "bg": bg,
            "icon": icon, "text": f"{glyph} {label}"}


def status_style(key: str) -> dict:
    """Style d'un statut déjà résolu (clé retournée par ``status_info``)."""
    return status_info(key if key not in {"captured", "analyzed"} else
                       "success", key == "captured")


def ellipsize(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:max(1, limit - 1)] + "…"


def shorten_url(url: str, limit: int = 38) -> str:
    """Retire le schéma et tronque au milieu pour garder domaine et fin."""
    value = (url or "").split("://", 1)[-1]
    if len(value) <= limit:
        return value
    head = limit * 2 // 3
    return value[:head] + "…" + value[-(limit - head - 1):]


def fit_text(font, text: str, width: int) -> str:
    """Tronque ``text`` avec « … » pour tenir dans ``width`` pixels."""
    text = text or ""
    if width <= 0:
        return ""
    if font.measure(text) <= width:
        return text
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if font.measure(text[:middle] + "…") <= width:
            low = middle
        else:
            high = middle - 1
    return text[:low] + "…"


def _prefix_fit(font, text: str, width: int) -> int:
    """Plus grand nombre de caractères de ``text`` tenant dans ``width``."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if font.measure(text[:middle]) <= width:
            low = middle
        else:
            high = middle - 1
    return low


def wrap_lines(font, text: str, width: int, max_lines: int = 2,
               by_chars: bool = False) -> list:
    """Retour à la ligne mesuré (``font.measure``), au plus ``max_lines``.

    Par mots (coupure par caractères pour un mot plus large que la ligne), ou
    par caractères seuls (``by_chars``, URL). Si le texte dépasse, la dernière
    ligne se termine par « … » et tient dans ``width``.
    """
    text = " ".join((text or "").split())
    lines = []
    while text and len(lines) < max_lines:
        if len(lines) == max_lines - 1:
            lines.append(fit_text(font, text, width))
            break
        cut = _prefix_fit(font, text, width)
        if cut >= len(text):
            lines.append(text)
            break
        cut = max(cut, 1)
        if not by_chars:
            space = text.rfind(" ", 0, cut + 1)
            if space > 0:
                cut = space
        lines.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return lines


# --- Icônes SVG (traits fins 1,5 px, viewBox 24) ---------------------------
ICONS = {
    "home": '<path d="M3.5 10.5 12 3.5l8.5 7"/><path d="M5.5 9.5V20h13V9.5"/>'
            '<path d="M10 20v-5.5h4V20"/>',
    "chevron-right": '<path d="m9.5 6 6 6-6 6"/>',
    "chevron-down": '<path d="m6 9.5 6 6 6-6"/>',
    "chevron-up": '<path d="m6 14.5 6-6 6 6"/>',
    "search": '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
    "sliders": '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7"'
               ' r="2"/><circle cx="9" cy="17" r="2"/>',
    "map": '<circle cx="12" cy="5.5" r="2.5"/><circle cx="5.5" cy="18" r="2.5"'
           '/><circle cx="18.5" cy="18" r="2.5"/><path d="M12 8v3.5M12 11.5H5.'
           '5V15.5M12 11.5h6.5V15.5"/>',
    "file": '<path d="M14 3.5H7A1.5 1.5 0 0 0 5.5 5v14A1.5 1.5 0 0 0 7 20.5h10'
            'a1.5 1.5 0 0 0 1.5-1.5V8z"/><path d="M14 3.5V8h4.5"/>'
            '<path d="M9 13h6M9 16.5h4"/>',
    "alert": '<path d="M12 4 3.5 19h17z"/><path d="M12 10v4M12 16.8v.2"/>',
    "image": '<rect x="4" y="5" width="16" height="14" rx="2"/><circle cx="9" '
             'cy="10" r="1.5"/><path d="m4.5 17 4.5-4.5 3.5 3.5 2.5-2.5 4.5 4"'
             '/>',
    "export": '<path d="M12 15V4M8 8l4-4 4 4"/><path d="M5 13v5.5A1.5 1.5 0 0 '
              '0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V13"/>',
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "folder": '<path d="M3.5 7A1.5 1.5 0 0 1 5 5.5h4l2 2.5h8a1.5 1.5 0 0 1 1.5'
              ' 1.5V17a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 17z"/>',
    "external": '<path d="M9 5.5H6.5A1.5 1.5 0 0 0 5 7v10.5A1.5 1.5 0 0 0 6.5 '
                '19H17a1.5 1.5 0 0 0 1.5-1.5V15"/><path d="M13 4.5h6.5V11M19.5'
                ' 4.5 11 13"/>',
    "dots": '<circle cx="12" cy="5.5" r=".6"/><circle cx="12" cy="12" r=".6"/>'
            '<circle cx="12" cy="18.5" r=".6"/>',
    "sidebar": '<rect x="3.5" y="4.5" width="17" height="15" rx="2.5"/>'
               '<path d="M9.5 4.5v15"/>',
    "check": '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/>'
            '<path d="M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
    "copy": '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15'
            '.5 8.5V6A1.5 1.5 0 0 0 14 4.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0'
            ' 0 6 15.5h2.5"/>',
    "stop": '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    "maximize": '<path d="M4.5 9V4.5H9M15 4.5h4.5V9M19.5 15v4.5H15M9 19.5H4.5'
                'V15"/>',
    "minimize": '<path d="M9 4.5V9H4.5M15 4.5V9h4.5M19.5 15H15v4.5M4.5 15H9v'
                '4.5"/>',
    "play": '<path d="M8 5.5v13l10-6.5z"/>',
    "refresh": '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4'
               '.2h-4.2"/>',
    "lock": '<rect x="5.5" y="10.5" width="13" height="9" rx="2"/><path d="M8.'
            '5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
    "book": '<path d="M5 5.5A1.5 1.5 0 0 1 6.5 4H19v13.5H6.5A1.5 1.5 0 0 0 5 1'
            '9z"/><path d="M5 19a1.5 1.5 0 0 0 1.5 1.5H19v-3"/>',
    "globe": '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.5 '
             '2.3 3.5 5.2 3.5 8.5s-1 6.2-3.5 8.5c-2.5-2.3-3.5-5.2-3.5-8.5s1-6.'
             '2 3.5-8.5z"/>',
}


def svg_source(name: str, size: int, color: str) -> str:
    body = ICONS[name]
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" '
        f'height="{size}" viewBox="0 0 24 24" fill="none" stroke="{color}" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )


# --- Dessin ----------------------------------------------------------------
def rounded_rect(canvas, x1, y1, x2, y2, radius, **options):
    """Rectangle à coins arrondis (polygone lissé) sur un Canvas."""
    radius = max(0.0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    options.setdefault("smooth", True)
    return canvas.create_polygon(points, **options)


def card_with_shadow(canvas, x1, y1, x2, y2, radius, *, outline=BORDER,
                     width=1, fill=SURFACE, shadow=2, tags=()):
    """Carte arrondie avec ombre très légère (décalage + bordure)."""
    rounded_rect(canvas, x1, y1 + shadow, x2, y2 + shadow, radius,
                 fill=SHADOW, outline="", tags=tags)
    return rounded_rect(canvas, x1, y1, x2, y2, radius, fill=fill,
                        outline=outline, width=width, tags=tags)


def parent_background(parent, default=SURFACE):
    for option in ("bg", "background"):
        try:
            return str(parent.cget(option))
        except (tk.TclError, AttributeError):
            continue
    return default


class Button(tk.Canvas):
    """Bouton arrondi (rayon 8) : primary, secondary, ghost ou muted.

    Compatible avec l'usage ttk : ``configure(text=, state=)``, ``cget``,
    ``invoke()``. Focus clavier : Tab, Entrée, Espace.
    """

    COLORS = {
        # kind: (fond, texte, bordure, fond survol)
        "primary": (INK, "#FFFFFF", INK, "#2A2F38"),
        "secondary": (SURFACE, INK, BORDER_STRONG, SURFACE_MUTED),
        "ghost": (None, TEXT_SECONDARY, None, SURFACE_MUTED),
        "muted": (SURFACE_MUTED, INK, SURFACE_MUTED, BORDER),
    }

    def __init__(self, parent, theme, text="", command=None,
                 kind="secondary", icon=None, caret=False, state="normal",
                 height=36, padx=14, min_width=0, font=None, bg=None):
        self.theme = theme
        self._outer = bg or parent_background(parent)
        super().__init__(parent, bg=self._outer, highlightthickness=0, bd=0,
                         takefocus=1, height=height, width=1)
        self._text, self._command, self._kind = text, command, kind
        self._icon, self._caret, self._state = icon, caret, state
        self._height, self._padx, self._min = height, padx, min_width
        self._font = font or theme.bold
        self._hover = self._focus = self._pressed = False
        self._width = 1
        for sequence, handler in (
                ("<Enter>", self._enter), ("<Leave>", self._leave),
                ("<ButtonPress-1>", self._press),
                ("<ButtonRelease-1>", self._release),
                ("<FocusIn>", self._focus_in), ("<FocusOut>", self._focus_out),
                ("<Return>", self._key), ("<space>", self._key)):
            self.bind(sequence, handler)
        self._layout()

    # -- API ttk-like ---------------------------------------------------
    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        changed = False
        for key in ("text", "command", "kind", "icon", "caret", "state"):
            if key in kw:
                setattr(self, "_" + key, kw.pop(key))
                changed = True
        if "bg" in kw:
            self._outer = kw["bg"]
        if kw:
            super().configure(**kw)
        if changed:
            self._layout()

    config = configure

    def cget(self, key):
        mapping = {"text": self._text, "state": self._state,
                   "command": self._command, "kind": self._kind,
                   "icon": self._icon}
        return mapping[key] if key in mapping else super().cget(key)

    def invoke(self):
        if self._state == "normal" and self._command:
            return self._command()
        return None

    # -- rendu ----------------------------------------------------------
    def _layout(self):
        content = 0
        if self._icon:
            content += 16 + (8 if self._text else 0)
        content += self._font.measure(self._text) if self._text else 0
        if self._caret:
            content += 16 + 4
        self._width = max(self._min, self._padx * 2 + content)
        tk.Canvas.configure(self, width=self._width, height=self._height)
        self._draw()

    def _draw(self):
        self.delete("all")
        fill, fg, border, hover = self.COLORS[self._kind]
        disabled = self._state == "disabled"
        if disabled:
            fg = DISABLED_TEXT
            if self._kind == "primary":
                fill, border = "#A4A7AE", "#A4A7AE"
                fg = "#FFFFFF"
            elif self._kind != "ghost":
                fill = DISABLED_FILL
        elif self._hover and not self._pressed:
            fill = hover
        elif self._pressed:
            fill = BORDER if self._kind != "primary" else "#414651"
        if self._kind == "ghost" and not (self._hover and not disabled):
            fill = None
        width, height = self._width, self._height
        if fill is not None or border:
            rounded_rect(self, 1, 1, width - 1, height - 1, RADIUS_CONTROL,
                         fill=fill or self._outer, outline=border or "",
                         width=1)
        if self._focus and not disabled:
            rounded_rect(self, 1, 1, width - 1, height - 1, RADIUS_CONTROL,
                         fill="", outline=ACCENT, width=2)
        x = self._padx
        middle = height / 2
        if self._icon:
            icon_color = fg
            self.create_image(x, middle, anchor="w", image=self.theme.icon(
                self._icon, 16, icon_color))
            x += 16 + (8 if self._text else 0)
        if self._text:
            self.create_text(x, middle, anchor="w", text=self._text, fill=fg,
                             font=self._font)
            x += self._font.measure(self._text)
        if self._caret:
            self.create_image(x + 4, middle, anchor="w", image=self.theme.icon(
                "chevron-down", 16, fg))
        tk.Canvas.configure(
            self, cursor="" if disabled else "pointinghand")

    # -- événements -----------------------------------------------------
    def _enter(self, _e):
        self._hover = True
        self._draw()

    def _leave(self, _e):
        self._hover = self._pressed = False
        self._draw()

    def _press(self, _e):
        if self._state == "normal":
            self._pressed = True
            self._draw()

    def _release(self, event):
        was = self._pressed
        self._pressed = False
        self._draw()
        inside = 0 <= event.x <= self._width and 0 <= event.y <= self._height
        if was and inside:
            self.invoke()

    def _focus_in(self, _e):
        self._focus = True
        self._draw()

    def _focus_out(self, _e):
        self._focus = False
        self._draw()

    def _key(self, _e):
        self.invoke()
        return "break"


class Pill(tk.Canvas):
    """Pastille : texte (et point optionnel) sur fond arrondi."""

    def __init__(self, parent, theme, text="", fg=TEXT_SECONDARY,
                 bg=SURFACE_MUTED, dot=False, border=None, radius=None,
                 font=None, outer=None, height=24, padx=10):
        self.theme = theme
        super().__init__(parent, bg=outer or parent_background(parent),
                         highlightthickness=0, bd=0, height=height, width=1,
                         takefocus=0)
        self._font = font or theme.small_bold
        self._height, self._padx, self._radius = height, padx, radius
        self._state = (text, fg, bg, dot, border)
        self.render()

    def set(self, text=None, fg=None, bg=None, dot=None, border=None):
        t, f, b, d, o = self._state
        self._state = (t if text is None else text, f if fg is None else fg,
                       b if bg is None else bg, d if dot is None else dot,
                       o if border is None else (border or None))
        self.render()

    @property
    def text(self):
        return self._state[0]

    def render(self):
        text, fg, bg, dot, border = self._state
        self.delete("all")
        extra = 14 if dot else 0
        width = self._padx * 2 + extra + self._font.measure(text)
        height = self._height
        tk.Canvas.configure(self, width=width, height=height)
        radius = self._radius if self._radius is not None else height / 2
        rounded_rect(self, 1, 1, width - 1, height - 1, radius, fill=bg,
                     outline=border or bg, width=1)
        x = self._padx
        if dot:
            self.create_oval(x, height / 2 - 3, x + 6, height / 2 + 3,
                             fill=fg, outline="")
            x += 14
        self.create_text(x, height / 2, anchor="w", text=text, fill=fg,
                         font=self._font)


class Switch(tk.Canvas):
    """Interrupteur : piste ink (actif) / E9E9EA (inactif), pastille blanche."""

    # Proportions d'un interrupteur système : piste en pilule (extrémités
    # en vrais demi-cercles), pastille circulaire avec 2 px de marge.
    W, H = 44, 26
    PAD = 2
    # Marge intérieure du canvas : piste, ombre, liseré et anneau de focus
    # restent entièrement dans ses limites (jamais rogné).
    MARGIN = 2
    # Style iOS en noir/gris : piste ink (actif) / gris clair (inactif),
    # grande pastille blanche avec ombre douce et liseré.
    ON, OFF = INK, "#E9E9EA"
    OFF_EDGE = "#DCDCE0"
    KNOB_EDGE, KNOB_SHADOW, KNOB_SHADOW_SOFT = "#E3E3E8", "#C7C7CC", "#DADADF"
    FRAMES, FRAME_MS = 6, 20

    def __init__(self, parent, variable, bg=None, command=None):
        super().__init__(parent, width=self.W + 2 * self.MARGIN,
                         height=self.H + 2 * self.MARGIN, bd=0,
                         bg=bg or parent_background(parent),
                         highlightthickness=0, takefocus=1, cursor="pointinghand")
        self.variable, self.command = variable, command
        self._focus = False
        self._trace = variable.trace_add("write", lambda *_: self._sync())
        self.bind("<Button-1>", self.toggle)
        self.bind("<space>", self.toggle)
        self.bind("<Return>", self.toggle)
        self.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self.bind("<Destroy>", self._destroyed)
        self._sync()

    def _destroyed(self, event):
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace)
            except (tk.TclError, ValueError):
                pass

    def _set_focus(self, value):
        self._focus = value
        self._sync()

    def _pill(self, x1, y1, x2, y2, color):
        """Pilule exacte : deux disques + rectangle (pas de polygone lissé)."""
        d = y2 - y1
        self.create_oval(x1, y1, x1 + d, y2, fill=color, outline=color)
        self.create_oval(x2 - d, y1, x2, y2, fill=color, outline=color)
        self.create_rectangle(x1 + d / 2, y1, x2 - d / 2, y2,
                              fill=color, outline=color)

    def _knob_x(self, on):
        knob = self.H - 2 * self.PAD
        m = self.MARGIN
        return m + (self.W - self.PAD - knob if on else self.PAD)

    def toggle(self, _event=None):
        start = self._knob_x(bool(self.variable.get()))
        self._anim_from = start
        self.variable.set(not bool(self.variable.get()))
        if self.command:
            self.command()
        return "break"

    def _sync(self):
        try:
            on = bool(self.variable.get())
        except tk.TclError:
            return
        target = self._knob_x(on)
        start = getattr(self, "_anim_from", None)
        self._anim_from = None
        if start is None or start == target:
            self._draw(on, target)
            return
        # Glissement de la pastille (≈ 120 ms), couleur basculée d'emblée.
        steps = self.FRAMES
        for i in range(1, steps + 1):
            x = start + (target - start) * (1 - (1 - i / steps) ** 2)
            self.after(i * self.FRAME_MS,
                       lambda x=x, on=on: self._draw(on, x))

    def _draw(self, on, x):
        try:
            self.delete("all")
        except tk.TclError:
            return
        m, pad = self.MARGIN, self.PAD
        w, h = self.W, self.H
        cw, ch = w + 2 * m, h + 2 * m
        track = self.ON if on else self.OFF
        if self._focus:
            # Anneau de focus de 2 px, dans les limites du canvas.
            self._pill(1, 1, cw - 2, ch - 2, ACCENT)
            self._pill(m, m, m + w - 1, m + h - 1, track)
        elif on:
            self._pill(m, m, m + w - 1, m + h - 1, track)
        else:
            # Piste inactive : liseré gris très léger autour du gris clair.
            self._pill(m, m, m + w - 1, m + h - 1, self.OFF_EDGE)
            self._pill(m + 1, m + 1, m + w - 2, m + h - 2, track)
        knob = h - 2 * pad
        top = m + pad
        # Ombre douce (deux couches décalées vers le bas), puis la pastille.
        self.create_oval(x - 0.5, top + 0.5, x + knob + 0.5, top + knob + 1.5,
                         fill=self.KNOB_SHADOW_SOFT, outline="")
        self.create_oval(x, top + 0.8, x + knob, top + knob + 1,
                         fill=self.KNOB_SHADOW, outline="")
        self.create_oval(x, top, x + knob, top + knob,
                         fill="#FFFFFF", outline=self.KNOB_EDGE, width=0.6)


class ThinScrollbar(tk.Canvas):
    """Barre de défilement fine sans flèches (API de ``Scrollbar``).

    Piste transparente, curseur en pilule ; vide quand tout est visible.
    """

    SIZE, MARGIN, MIN_THUMB = 10, 2, 24
    COLOR, HOVER, DRAG = "#C7C7CC", "#A9A9AF", "#8E8E93"

    def __init__(self, parent, command=None, orient="vertical", bg=None,
                 **_options):
        self.orient = "horizontal" if str(orient).startswith("h") else "vertical"
        size = {"width": self.SIZE} if self.orient == "vertical" \
            else {"height": self.SIZE}
        super().__init__(parent, bd=0, highlightthickness=0,
                         bg=bg or parent_background(parent), **size)
        self.command = command
        self.first, self.last = 0.0, 1.0
        self._hover = self._dragging = False
        self._grab = 0.0
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Enter>", lambda _e: self._state(hover=True))
        self.bind("<Leave>", lambda _e: self._state(hover=False))
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<MouseWheel>", self._wheel)

    # API Scrollbar
    def set(self, first, last):
        self.first, self.last = float(first), float(last)
        self._draw()

    def get(self):
        return self.first, self.last

    def configure(self, cnf=None, **kw):
        if "command" in kw:
            self.command = kw.pop("command")
        return super().configure(cnf, **kw) if (cnf or kw) else None

    config = configure

    @property
    def hidden(self):
        return self.first <= 0 and self.last >= 1

    # géométrie
    def _length(self):
        return self.winfo_height() if self.orient == "vertical" \
            else self.winfo_width()

    def _thumb(self):
        """Début et fin du curseur en pixels le long de l'axe."""
        track = max(1, self._length() - 2 * self.MARGIN)
        size = max(self.MIN_THUMB, (self.last - self.first) * track)
        size = min(size, track)
        span = track - size
        denom = max(1e-9, 1 - (self.last - self.first))
        start = self.MARGIN + span * min(1.0, max(0.0, self.first / denom))
        return start, start + size

    def _draw(self):
        try:
            self.delete("all")
        except tk.TclError:
            return
        if self.hidden:
            return
        start, end = self._thumb()
        m = self.MARGIN
        d = self.SIZE - 2 * m
        color = self.DRAG if self._dragging else \
            self.HOVER if self._hover else self.COLOR
        opts = {"fill": color, "outline": color}
        if self.orient == "vertical":
            self.create_oval(m, start, m + d, start + d, **opts)
            self.create_oval(m, end - d, m + d, end, **opts)
            self.create_rectangle(m, start + d / 2, m + d, end - d / 2, **opts)
        else:
            self.create_oval(start, m, start + d, m + d, **opts)
            self.create_oval(end - d, m, end, m + d, **opts)
            self.create_rectangle(start + d / 2, m, end - d / 2, m + d, **opts)

    def _state(self, hover):
        self._hover = hover
        self._draw()

    def _axis(self, event):
        return event.y if self.orient == "vertical" else event.x

    def _press(self, event):
        if self.hidden or not self.command:
            return
        pos = self._axis(event)
        start, end = self._thumb()
        if start <= pos <= end:
            self._dragging, self._grab = True, pos - start
            self._draw()
        else:
            self.command("scroll", 1 if pos > end else -1, "pages")

    def _motion(self, event):
        if not self._dragging or not self.command:
            return
        track = max(1, self._length() - 2 * self.MARGIN)
        self.command("moveto", (self._axis(event) - self._grab
                                - self.MARGIN) / track)

    def _release(self, _event):
        self._dragging = False
        self._draw()

    def _wheel(self, event):
        target = getattr(self.command, "__self__", None)
        if target is None or not event.delta:
            return
        step = -1 if event.delta > 0 else 1
        scroll = target.yview_scroll if self.orient == "vertical" \
            else target.xview_scroll
        scroll(step * max(1, abs(int(event.delta)) // 4), "units")


class Segmented(tk.Canvas):
    """Contrôle segmenté à compteurs (conteneur muted, segment actif blanc)."""

    HEIGHT = 40

    def __init__(self, parent, theme, variable, options, bg=None,
                 command=None):
        self.theme = theme
        super().__init__(parent, bg=bg or parent_background(parent), bd=0,
                         highlightthickness=0, takefocus=1, height=self.HEIGHT,
                         width=1)
        self.variable, self.options, self.command = variable, list(options), command
        self.counts: dict = {}
        self._spans: list = []
        self._focus = False
        self._trace = variable.trace_add("write", lambda *_: self.render())
        self.bind("<Button-1>", self._click)
        self.bind("<Left>", lambda _e: self._step(-1))
        self.bind("<Right>", lambda _e: self._step(1))
        self.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self.bind("<Destroy>", self._destroyed)
        self.render()

    def _destroyed(self, event):
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace)
            except (tk.TclError, ValueError):
                pass

    def _set_focus(self, value):
        self._focus = value
        self.render()

    def set_counts(self, counts):
        if counts != self.counts:
            self.counts = dict(counts)
            self.render()

    def _select(self, value):
        self.variable.set(value)
        if self.command:
            self.command(value)

    def _click(self, event):
        self.focus_set()
        for x1, x2, value in self._spans:
            if x1 <= event.x <= x2:
                self._select(value)
                return

    def _step(self, delta):
        values = [value for value, _ in self.options]
        try:
            index = values.index(self.variable.get())
        except ValueError:
            index = 0
        self._select(values[max(0, min(len(values) - 1, index + delta))])
        return "break"

    def render(self):
        try:
            current = self.variable.get()
        except tk.TclError:
            return
        self.delete("all")
        theme = self.theme
        x, self._spans, layout = 4, [], []
        for value, label in self.options:
            font = theme.bold if value == current else theme.body
            text_w = font.measure(label)
            count = self.counts.get(value)
            badge_w = (theme.small.measure(str(count)) + 14
                       if count is not None else 0)
            width = 16 + text_w + (8 + badge_w if badge_w else 0) + 16
            layout.append((value, label, font, x, width, count, badge_w))
            self._spans.append((x, x + width, value))
            x += width + 2
        total = x + 2
        tk.Canvas.configure(self, width=total)
        rounded_rect(self, 0, 0, total - 1, self.HEIGHT - 1, RADIUS_CONTROL,
                     fill=SURFACE_MUTED, outline=ACCENT if self._focus
                     else BORDER, width=2 if self._focus else 1)
        for value, label, font, x1, width, count, badge_w in layout:
            active = value == current
            if active:
                card_with_shadow(self, x1, 4, x1 + width, self.HEIGHT - 5, 6,
                                 outline=BORDER, shadow=1)
            cursor_x = x1 + 16
            self.create_text(cursor_x, self.HEIGHT / 2, anchor="w", text=label,
                             font=font, fill=INK if active else TEXT_SECONDARY)
            if count is not None:
                bx = cursor_x + font.measure(label) + 8
                rounded_rect(self, bx, self.HEIGHT / 2 - 10, bx + badge_w,
                             self.HEIGHT / 2 + 10, 10,
                             fill=SURFACE_MUTED if active else SURFACE,
                             outline=BORDER)
                self.create_text(bx + badge_w / 2, self.HEIGHT / 2,
                                 text=str(count), font=theme.small,
                                 fill=TEXT_SECONDARY)


class Card(tk.Canvas):
    """Carte bordée (rayon 12) ; le contenu va dans ``card.body``.

    ``expand=False`` : la hauteur suit le contenu ; ``expand=True`` : le
    contenu suit la taille allouée à la carte.
    """

    def __init__(self, parent, outer=None, fill=SURFACE, border=BORDER,
                 radius=RADIUS_CARD, inset=5, expand=False, width=1,
                 height=None):
        # Hauteur initiale > inset : sinon la fenêtre interne reste hors de
        # la zone visible du Canvas et n'est jamais affichée.
        height = height or 2 * inset + 2
        super().__init__(parent, bg=outer or parent_background(parent), bd=0,
                         highlightthickness=0, takefocus=0, width=width,
                         height=height)
        self.fill, self.border, self.radius = fill, border, radius
        self.inset, self.expand = inset, expand
        self.body = tk.Frame(self, bg=fill)
        self._window = self.create_window(inset, inset, window=self.body,
                                          anchor="nw")
        self.bind("<Configure>", self._on_canvas)
        if not expand:
            self.body.bind("<Configure>", self._on_body)

    def _on_canvas(self, event):
        self._size = (event.width, event.height)
        self.redraw()

    def redraw(self):
        width, height = getattr(self, "_size", (1, 1))
        self.delete("frame")
        rounded_rect(self, 1, 1, width - 1, height - 1, self.radius,
                     fill=self.fill, outline=self.border, width=1,
                     tags="frame")
        self.tag_lower("frame")
        inner_w = max(1, width - 2 * self.inset)
        if self.expand:
            self.itemconfigure(self._window, width=inner_w,
                               height=max(1, height - 2 * self.inset))
        else:
            self.itemconfigure(self._window, width=inner_w)

    def _on_body(self, _event):
        wanted = self.body.winfo_reqheight() + 2 * self.inset
        if int(float(self.cget("height"))) != wanted:
            tk.Canvas.configure(self, height=wanted)


class ScrollFrame(tk.Frame):
    """Zone défilante verticale ; le contenu va dans ``scroll.body``."""

    _registry: list = []

    def __init__(self, parent, bg=SURFACE):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0,
                                yscrollincrement=20)
        self.bar = ThinScrollbar(self, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.bar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.body = tk.Frame(self.canvas, bg=bg)
        self._window = self.canvas.create_window((0, 0), window=self.body,
                                                 anchor="nw")
        self.body.bind("<Configure>", self._resize)
        self.canvas.bind("<Configure>", self._resize)
        ScrollFrame._registry.append(self)
        self.bind("<Destroy>", self._destroyed)
        root = self.winfo_toplevel()
        if not getattr(root, "_wc_wheel", False):
            root._wc_wheel = True
            root.bind_all("<MouseWheel>", ScrollFrame._wheel, add="+")

    def _destroyed(self, event):
        if event.widget is self and self in ScrollFrame._registry:
            ScrollFrame._registry.remove(self)

    def _resize(self, _event=None):
        width = max(1, self.canvas.winfo_width())
        self.canvas.itemconfigure(self._window, width=width)
        bbox = self.canvas.bbox("all")
        height = max(self.body.winfo_reqheight(), self.canvas.winfo_height())
        self.canvas.configure(scrollregion=(0, 0, width, height))
        del bbox

    @staticmethod
    def _wheel(event):
        path = str(event.widget)
        for frame in list(ScrollFrame._registry):
            try:
                base = str(frame.canvas)
                if path == base or path.startswith(base + "."):
                    if frame.body.winfo_reqheight() > frame.canvas.winfo_height():
                        step = max(-8, min(8, -int(event.delta)))
                        frame.canvas.yview_scroll(step or (-1 if event.delta > 0 else 1),
                                                  "units")
                    return
            except tk.TclError:
                continue


class StatCard(Card):
    """Carte de statistique : légende, grand chiffre, pastille de tendance."""

    def __init__(self, parent, theme, caption):
        super().__init__(parent, outer=SURFACE)
        self.value = None
        body = self.body
        inner = tk.Frame(body, bg=SURFACE)
        inner.pack(fill="x", padx=SPACE_3, pady=SPACE_2)
        tk.Label(inner, text=caption, bg=SURFACE, fg=TEXT_TERTIARY,
                 font=theme.small, anchor="w").pack(fill="x")
        row = tk.Frame(inner, bg=SURFACE)
        row.pack(fill="x")
        self.value_label = tk.Label(row, text="0", bg=SURFACE, fg=INK,
                                    font=theme.stat, anchor="w")
        self.value_label.pack(side="left")
        self.trend = Pill(row, theme, text=" ", fg=TEXT_SECONDARY,
                          bg=SURFACE_MUTED, height=22, outer=SURFACE,
                          font=theme.small, padx=8)
        self.trend.pack(side="right")

    def set(self, value, note=None, kind="neutral"):
        if value != self.value:
            self.value = value
            self.value_label.configure(text=str(value))
        fg, bg = {"neutral": (TEXT_SECONDARY, SURFACE_MUTED),
                  "success": (SUCCESS, SUCCESS_SOFT),
                  "danger": (DANGER, DANGER_SOFT),
                  "info": (INFO, INFO_SOFT)}[kind]
        if note is not None and (note != self.trend.text
                                 or kind != getattr(self, "_kind", None)):
            self._kind = kind
            self.trend.set(text=note, fg=fg, bg=bg)


class NavItem(tk.Canvas):
    """Entrée de barre latérale : icône, libellé, indication à droite."""

    HEIGHT = 40

    def __init__(self, parent, theme, text, icon, command, bg=SIDEBAR):
        self.theme = theme
        super().__init__(parent, bg=bg, bd=0, highlightthickness=0,
                         takefocus=1, height=self.HEIGHT, width=1,
                         cursor="pointinghand")
        self.text, self.icon, self.command, self._outer = text, icon, command, bg
        self.state = "normal"
        self.active = False
        self.compact = False   # rail d'icônes : icône seule + point de statut
        self.badge = None   # (texte, genre)
        self._hover = self._focus = False
        self.bind("<Configure>", lambda _e: self.render())
        self.bind("<Enter>", lambda _e: self._set("_hover", True))
        self.bind("<Leave>", lambda _e: self._set("_hover", False))
        self.bind("<FocusIn>", lambda _e: self._set("_focus", True))
        self.bind("<FocusOut>", lambda _e: self._set("_focus", False))
        self.bind("<Button-1>", lambda _e: self.invoke())
        self.bind("<Return>", lambda _e: self.invoke())
        self.bind("<space>", lambda _e: self.invoke())

    def _set(self, name, value):
        setattr(self, name, value)
        self.render()

    def invoke(self):
        if self.state == "normal":
            self.command()

    def configure(self, cnf=None, **kw):
        if cnf:
            kw = {**cnf, **kw}
        if "state" in kw:
            self.state = kw.pop("state")
            tk.Canvas.configure(self, cursor="pointinghand"
                                if self.state == "normal" else "")
            self.render()
        if "text" in kw:
            self.text = kw.pop("text")
            self.render()
        if kw:
            super().configure(**kw)

    config = configure

    def cget(self, key):
        if key == "state":
            return self.state
        if key == "text":
            return self.text
        return super().cget(key)

    def set_active(self, value):
        if self.active != bool(value):
            self.active = bool(value)
            self.render()

    def set_badge(self, text, kind="muted"):
        badge = (text, kind) if text else None
        if badge != self.badge:
            self.badge = badge
            self.render()

    def set_compact(self, value):
        if self.compact != bool(value):
            self.compact = bool(value)
            self.render()

    def _render_compact(self, width, height, middle):
        """Icône de 20 px centrée ; le statut devient un point sur l'icône."""
        theme = self.theme
        disabled = self.state != "normal"
        center = width / 2
        self.create_image(center, middle, anchor="center", image=theme.icon(
            self.icon, 20, DISABLED_TEXT if disabled else (
                INK if self.active else TEXT_SECONDARY)))
        if self.badge and self.badge[1] != "text":
            kind = self.badge[1]
            color = {"ok": DOT_OK, "live": ACCENT}.get(kind, INK)
            cx, cy = center + 10, middle - 10
            self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5,
                             fill=SURFACE if self.active else SIDEBAR,
                             outline="")
            self.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill=color,
                             outline="")

    def render(self):
        self.delete("all")
        width = max(self.winfo_width(), 1)
        if width < 20:
            return
        height = self.HEIGHT
        theme = self.theme
        if self.active:
            card_with_shadow(self, 0, 1, width - 1, height - 3, RADIUS_CONTROL,
                             outline=BORDER, shadow=1)
        elif self._hover:
            rounded_rect(self, 0, 1, width - 1, height - 3, RADIUS_CONTROL,
                         fill=SURFACE_MUTED, outline="")
        if self._focus:
            rounded_rect(self, 1, 2, width - 2, height - 4, RADIUS_CONTROL,
                         fill="", outline=ACCENT, width=2)
        middle = (height - 2) / 2
        if self.compact:
            self._render_compact(width, height, middle)
            return
        disabled = self.state != "normal"
        self.create_image(16, middle, anchor="w", image=theme.icon(
            self.icon, 18, DISABLED_TEXT if disabled else (
                INK if self.active else TEXT_SECONDARY)))
        self.create_text(44, middle, anchor="w", text=self.text, font=theme.body,
                         fill=DISABLED_TEXT if disabled else INK)
        if self.badge:
            text, kind = self.badge
            if kind == "text":
                self.create_text(width - 14, middle, anchor="e", text=text,
                                 font=theme.small, fill=TEXT_TERTIARY)
            elif kind == "ok":
                self.create_oval(width - 16 - theme.small.measure(text) - 12,
                                 middle - 3, width - 16 - theme.small.measure(
                                     text) - 6, middle + 3, fill=DOT_OK,
                                 outline="")
                self.create_text(width - 12, middle, anchor="e", text=text,
                                 font=theme.small, fill=TEXT_SECONDARY)
            elif kind == "live":
                self.create_oval(width - 16 - theme.small.measure(text) - 12,
                                 middle - 3, width - 16 - theme.small.measure(
                                     text) - 6, middle + 3, fill=ACCENT,
                                 outline="")
                self.create_text(width - 12, middle, anchor="e", text=text,
                                 font=theme.small_bold, fill=ACCENT)
            else:
                pill_w = theme.small.measure(text) + 14
                rounded_rect(self, width - 12 - pill_w, middle - 10,
                             width - 12, middle + 10, 10, fill=SURFACE,
                             outline=BORDER)
                self.create_text(width - 12 - pill_w / 2, middle, text=text,
                                 font=theme.small, fill=TEXT_SECONDARY)


class SearchField(Card):
    """Champ de recherche : loupe, saisie, placeholder et touche ⌘F."""

    def __init__(self, parent, theme, variable, placeholder="Rechercher",
                 width=240):
        super().__init__(parent, border=BORDER_STRONG, radius=RADIUS_CONTROL,
                         expand=True, width=width, height=40, inset=3)
        self.theme, self.placeholder_text = theme, placeholder
        self._variable, self._trace = None, None
        body = self.body
        body.columnconfigure(1, weight=1)
        tk.Label(body, image=theme.icon("search", 16, TEXT_TERTIARY),
                 bg=SURFACE).grid(row=0, column=0, padx=(SPACE_2, SPACE_1),
                                  sticky="ns")
        self.entry = tk.Entry(
            body, bg=SURFACE, fg=INK, font=theme.body, relief="flat", bd=0,
            highlightthickness=0, insertbackground=INK,
            selectbackground=ACCENT_SOFT, selectforeground=INK)
        self.entry.grid(row=0, column=1, sticky="ew", pady=SPACE_1)
        self.hint = tk.Label(body, text=placeholder, bg=SURFACE,
                             fg=TEXT_TERTIARY, font=theme.body, anchor="w")
        self.hint.place(in_=self.entry, x=0, y=0, relheight=1, relwidth=1)
        self.hint.bind("<Button-1>", lambda _e: self.entry.focus_set())
        Pill(body, theme, text="⌘F", fg=TEXT_TERTIARY, bg=SURFACE,
             border=BORDER_STRONG, radius=RADIUS_PILL, height=22, padx=6,
             font=theme.small, outer=SURFACE).grid(
            row=0, column=2, padx=(SPACE_1, SPACE_2))
        self.entry.bind("<FocusIn>", lambda _e: self.configure_border(ACCENT))
        self.entry.bind("<FocusOut>", lambda _e: self.configure_border(
            BORDER_STRONG))
        self.bind_variable(variable)

    def configure_border(self, color):
        self.border = color
        self.redraw()

    def bind_variable(self, variable, placeholder=None):
        if self._variable is not None and self._trace:
            try:
                self._variable.trace_remove("write", self._trace)
            except (tk.TclError, ValueError):
                pass
        self._variable = variable
        if placeholder:
            self.hint.configure(text=placeholder)
        self.entry.configure(textvariable=variable)
        self._trace = variable.trace_add("write", lambda *_: self._sync())
        self._sync()

    def _sync(self):
        try:
            empty = not self._variable.get()
        except tk.TclError:
            return
        if empty:
            self.hint.place(in_=self.entry, x=0, y=0, relheight=1, relwidth=1)
            self.hint.lift()
        else:
            self.hint.place_forget()

    def focus_entry(self):
        self.entry.focus_set()
        self.entry.selection_range(0, "end")


class RichTable(tk.Frame):
    """Tableau à lignes riches (icône ronde, titre + URL, pastille de statut,
    niveau, action) dessiné sur Canvas et virtualisé.

    Expose le sous-ensemble de l'API ``ttk.Treeview`` utilisé par
    l'application : insert/delete/item/exists/get_children/selection*/see/bind.
    ``values`` d'une ligne : (niveau, texte de statut, url, clé de statut,
    capture disponible).
    """

    ROW_H = 60
    HEAD_H = 40
    ACTION_W, LEVEL_W, STATUS_W = 84, 84, 196

    def __init__(self, parent, theme, headings=("Page", "Statut", "Niveau"),
                 on_action=None):
        super().__init__(parent, bg=SURFACE)
        self.theme, self.headings, self.on_action = theme, headings, on_action
        self.order: list[str] = []
        self.rows: dict[str, dict] = {}
        self.chosen: set[str] = set()
        self.anchor: str | None = None
        self._job = None
        self._select_handlers: list = []
        self._select_job = None
        # « Retenter la capture » : retry_state(iid) -> {"state", "tip",
        # "error"} ou None ; on_retry(iid) lance l'action (liste des pages).
        self.retry_state = None
        self.on_retry = None
        self._tip = None
        self._tip_iid = None
        self.head = tk.Canvas(self, height=self.HEAD_H, bg=SURFACE_MUTED,
                              highlightthickness=0, bd=0)
        self.head.pack(fill="x")
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x")
        holder = tk.Frame(self, bg=SURFACE)
        holder.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(holder, bg=SURFACE, highlightthickness=0, bd=0,
                                takefocus=1, yscrollincrement=20)
        self.scroll = ThinScrollbar(holder, command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _e: self._on_resize())
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<Leave>", lambda _e: self._hide_tip())
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Up>", lambda e: self._move(-1, e))
        self.canvas.bind("<Down>", lambda e: self._move(1, e))
        self.canvas.bind("<Home>", lambda e: self._move(-10 ** 9, e))
        self.canvas.bind("<End>", lambda e: self._move(10 ** 9, e))
        for modifier in ("Command", "Control"):
            self.canvas.bind(f"<{modifier}-a>", self._select_all)
        self.canvas.bind("<Key>", lambda _e: None)

    # -- API Treeview ---------------------------------------------------
    def bind(self, sequence=None, func=None, add=None):
        if sequence == "<<TreeviewSelect>>" and func is not None:
            self._select_handlers.append(func)
            return None
        return self.canvas.bind(sequence, func, add)

    def get_children(self, item=""):
        return tuple(self.order)

    def exists(self, iid):
        return str(iid) in self.rows

    def insert(self, parent, index, iid=None, text="", values=(), **_):
        iid = str(iid if iid is not None else len(self.order))
        position = len(self.order) if index == "end" else int(index)
        self.rows[iid] = {"text": text, "values": tuple(values)}
        self.order.insert(position, iid)
        self._schedule()
        return iid

    def delete(self, *items):
        for iid in items:
            iid = str(iid)
            if iid in self.rows:
                del self.rows[iid]
                self.order.remove(iid)
                self.chosen.discard(iid)
        self._schedule()

    def item(self, iid, option=None, **changes):
        row = self.rows[str(iid)]
        if changes:
            row.update({k: v for k, v in changes.items()
                        if k in {"text", "values"}})
            self._schedule()
            return None
        return row[option] if option else dict(row)

    def selection(self):
        return tuple(iid for iid in self.order if iid in self.chosen)

    def selection_set(self, *items):
        flat = self._flatten(items)
        self.chosen = {i for i in flat if i in self.rows}
        self.anchor = flat[0] if flat and flat[0] in self.rows else None
        self._changed()

    def selection_add(self, *items):
        self.chosen |= {i for i in self._flatten(items) if i in self.rows}
        self._changed()

    def selection_remove(self, *items):
        self.chosen -= set(self._flatten(items))
        self._changed()

    @staticmethod
    def _flatten(items):
        flat = []
        for item in items:
            if isinstance(item, (list, tuple, set)):
                flat.extend(str(i) for i in item)
            else:
                flat.append(str(item))
        return flat

    def see(self, iid):
        iid = str(iid)
        if iid not in self.rows:
            return
        self.update_idletasks()
        index = self.order.index(iid)
        top, bottom = index * self.ROW_H, (index + 1) * self.ROW_H
        view_top = self.canvas.canvasy(0)
        view_bottom = view_top + self.canvas.winfo_height()
        total = max(len(self.order) * self.ROW_H, self.canvas.winfo_height())
        if top < view_top:
            self.canvas.yview_moveto(top / total)
        elif bottom > view_bottom:
            self.canvas.yview_moveto(
                max(0, bottom - self.canvas.winfo_height()) / total)
        self._schedule()

    # -- sélection et interactions ---------------------------------------
    def _changed(self):
        """Redessine et notifie (asynchrone, comme ttk.Treeview)."""
        self._schedule()
        if self._select_job is None and self._select_handlers:
            try:
                self._select_job = self.after_idle(self._emit_select)
            except tk.TclError:
                self._select_job = None

    def _emit_select(self):
        self._select_job = None
        for handler in list(self._select_handlers):
            handler(None)

    def _row_at(self, y):
        index = int(self.canvas.canvasy(y) // self.ROW_H)
        return index if 0 <= index < len(self.order) else None

    def refresh(self):
        """Redessine les lignes visibles (état d'action modifié)."""
        self._schedule()

    def action_at(self, x, y):
        """(iid, action) si (x, y) est sur l'icône « Retenter », sinon None."""
        index = self._row_at(y)
        if index is None or self.retry_state is None:
            return None
        iid = self.order[index]
        values = self.rows[iid]["values"]
        if len(values) > 4 and values[4]:
            return None
        width = self.canvas.winfo_width()
        if not self._columns(width)["action"] <= x <= width:
            return None
        action = self.retry_state(iid)
        return (iid, action) if action else None

    def _hide_tip(self):
        self._tip_iid = None
        if self._tip is not None:
            self._tip.hide()

    def _hover(self, event):
        found = self.action_at(event.x, event.y)
        cursor = "pointinghand" if found and found[1]["state"] == "enabled" \
            else ""
        try:
            self.canvas.configure(cursor=cursor)
        except tk.TclError:
            return
        if not found:
            self._hide_tip()
            return
        iid, action = found
        if self._tip_iid == iid and self._tip and self._tip.visible:
            return
        if self._tip is None:
            self._tip = Tooltip(self.winfo_toplevel(), self.theme)
        self._tip_iid = iid
        text = action.get("tip", "")
        if action.get("error"):
            text += "\n" + action["error"]
        self._tip.show(text, event.x_root, event.y_root)

    def _click(self, event):
        self.canvas.focus_set()
        index = self._row_at(event.y)
        if index is None:
            return
        iid = self.order[index]
        found = self.action_at(event.x, event.y)
        if found:
            # L'icône « Retenter » n'agit pas sur la sélection.
            if found[1]["state"] == "enabled" and self.on_retry:
                self.on_retry(iid)
            return
        toggle = bool(event.state & 0x4 or event.state & 0x8)
        if event.state & 0x1 and self.anchor in self.rows:
            low, high = sorted((self.order.index(self.anchor), index))
            self.chosen = set(self.order[low:high + 1])
        elif toggle:
            self.chosen ^= {iid}
            self.anchor = iid
        else:
            self.chosen = {iid}
            self.anchor = iid
        columns = self._columns(self.canvas.winfo_width())
        values = self.rows[iid]["values"]
        action_hit = (event.x >= columns["action"] and len(values) > 4
                      and values[4])
        self._changed()
        if action_hit and self.on_action:
            self.on_action(iid)

    def _move(self, delta, event=None):
        if not self.order:
            return "break"
        current = (self.order.index(self.anchor)
                   if self.anchor in self.rows else (-1 if delta > 0 else 0))
        target = max(0, min(len(self.order) - 1, current + delta))
        iid = self.order[target]
        if event is not None and event.state & 0x1 and self.anchor in self.rows:
            low, high = sorted((self.order.index(self.anchor), target))
            self.chosen = set(self.order[low:high + 1])
        else:
            self.chosen = {iid}
            self.anchor = iid
        self.see(iid)
        self._changed()
        return "break"

    def _select_all(self, _event=None):
        self.chosen = set(self.order)
        self._changed()
        return "break"

    def _wheel(self, event):
        step = max(-8, min(8, -int(event.delta)))
        self.canvas.yview_scroll(step or (-1 if event.delta > 0 else 1),
                                 "units")
        self._schedule()

    # -- rendu ------------------------------------------------------------
    def _columns(self, width):
        level = width - self.ACTION_W - self.LEVEL_W
        return {"status": level - self.STATUS_W, "level": level,
                "action": width - self.ACTION_W}

    def _on_resize(self):
        self._draw_head()
        self._schedule()

    def _schedule(self):
        if self._job is None:
            try:
                self._job = self.after_idle(self._draw)
            except tk.TclError:
                self._job = None

    def _draw_head(self):
        head, theme = self.head, self.theme
        head.delete("all")
        width = max(self.canvas.winfo_width(), self.winfo_width(), 1)
        columns = self._columns(width)
        middle = self.HEAD_H / 2
        head.create_text(20, middle, anchor="w", text=self.headings[0],
                         font=theme.small, fill=TEXT_TERTIARY)
        head.create_text(columns["status"], middle, anchor="w",
                         text=self.headings[1], font=theme.small,
                         fill=TEXT_TERTIARY)
        head.create_text(columns["level"] + self.LEVEL_W / 2, middle,
                         text=self.headings[2], font=theme.small,
                         fill=TEXT_TERTIARY)

    def _draw(self):
        self._job = None
        try:
            canvas = self.canvas
            width, height = canvas.winfo_width(), canvas.winfo_height()
        except tk.TclError:
            return
        canvas.delete("all")
        count = len(self.order)
        canvas.configure(scrollregion=(0, 0, width,
                                       max(count * self.ROW_H, height)))
        top = canvas.canvasy(0)
        first = max(0, int(top // self.ROW_H))
        last = min(count, int((top + height) // self.ROW_H) + 2)
        for index in range(first, last):
            self._draw_row(index, index * self.ROW_H, width)

    def _draw_row(self, index, y, width):
        canvas, theme = self.canvas, self.theme
        iid = self.order[index]
        row = self.rows[iid]
        values = tuple(row["values"]) + (None,) * 5
        depth, _text, url, key, shot = values[:5]
        columns = self._columns(width)
        selected = iid in self.chosen
        height = self.ROW_H
        if selected:
            canvas.create_rectangle(0, y, width, y + height, fill=ACCENT_SOFT,
                                    outline="")
        canvas.create_line(0, y + height - 1, width, y + height - 1,
                           fill=BORDER)
        style = status_style(key or "not_analyzed")
        canvas.create_oval(20, y + 12, 56, y + 48, fill=SURFACE_MUTED,
                           outline=BORDER)
        canvas.create_image(38, y + 30, image=theme.icon(
            style["icon"], 16, style["fg"] if style["key"] in {
                "error", "capture_error", "degraded"} else TEXT_SECONDARY))
        room = columns["status"] - 72 - 16
        canvas.create_text(72, y + 22, anchor="w", font=theme.body, fill=INK,
                           text=fit_text(theme.body, row["text"] or url or "",
                                         room))
        if url:
            canvas.create_text(72, y + 42, anchor="w", font=theme.small,
                               fill=TEXT_TERTIARY,
                               text=fit_text(theme.small, shorten_url(url, 90),
                                             room))
        label = style["label"]
        pill_w = min(self.STATUS_W - 12, theme.small_bold.measure(label) + 34)
        rounded_rect(canvas, columns["status"], y + 18, columns["status"]
                     + pill_w, y + 42, 12, fill=style["bg"], outline="")
        canvas.create_oval(columns["status"] + 10, y + 27, columns["status"]
                           + 16, y + 33, fill=style["fg"], outline="")
        canvas.create_text(columns["status"] + 24, y + 30, anchor="w",
                           text=fit_text(theme.small_bold, label, pill_w - 30),
                           font=theme.small_bold, fill=style["fg"])
        if depth is not None and depth != "":
            canvas.create_text(columns["level"] + self.LEVEL_W / 2, y + 30,
                               text=f"Niv. {depth}", font=theme.small,
                               fill=TEXT_SECONDARY)
        if shot:
            canvas.create_image(columns["action"] + self.ACTION_W / 2, y + 30,
                                image=theme.icon("external", 16,
                                                 TEXT_TERTIARY))
        elif self.retry_state is not None:
            action = self.retry_state(iid)
            cx = columns["action"] + self.ACTION_W / 2
            if action and action["state"] in {"running", "queued"}:
                canvas.create_text(
                    cx, y + 30, font=theme.small, fill=TEXT_TERTIARY,
                    text="Capture…" if action["state"] == "running"
                    else "En file…")
            elif action:
                off = action["state"] != "enabled"
                canvas.create_oval(
                    cx - 14, y + 16, cx + 14, y + 44,
                    fill=DISABLED_FILL if off else SURFACE,
                    outline=BORDER if off else BORDER_STRONG)
                canvas.create_image(cx, y + 30, image=theme.icon(
                    "refresh", 16,
                    DISABLED_TEXT if off else TEXT_SECONDARY))


class Tooltip:
    """Infobulle légère aux couleurs du design system (fenêtre sans bord).

    ``show(text, x_root, y_root)`` la place dans l'écran ; ``hide()`` la ferme.
    """

    def __init__(self, root, theme, wraplength=360):
        self.root, self.theme, self.wraplength = root, theme, wraplength
        self.window = None
        self.label = None
        self.text = ""

    def show(self, text, x_root, y_root):
        self.text = text
        if self.window is None:
            self.window = tk.Toplevel(self.root, bg=BORDER_STRONG)
            self.window.withdraw()
            self.window.overrideredirect(True)
            try:
                self.window.attributes("-topmost", True)
            except tk.TclError:
                pass
            self.label = tk.Label(
                self.window, bg=INK, fg="#FFFFFF", font=self.theme.small,
                justify="left", wraplength=self.wraplength, padx=8, pady=5)
            self.label.pack(padx=1, pady=1)
        self.label.configure(text=text)
        self.window.update_idletasks()
        w, h = self.window.winfo_reqwidth(), self.window.winfo_reqheight()
        x, y = x_root + 12, y_root + 18
        left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
        right = left + self.root.winfo_width()
        bottom = top + self.root.winfo_height()
        if right - left < 200 or bottom - top < 100:   # fenêtre non affichée
            left, top = 0, 0
            right, bottom = (self.root.winfo_screenwidth(),
                             self.root.winfo_screenheight())
        x = max(left, min(x, right - w - 4))
        if y + h > bottom - 4:
            y = max(top, y_root - h - 10)
        self.window.geometry(f"+{int(x)}+{int(y)}")
        self.window.deiconify()
        self.window.lift()

    def hide(self):
        self.text = ""
        if self.window is not None:
            self.window.withdraw()

    @property
    def visible(self):
        return bool(self.window is not None and self.text
                    and self.window.state() != "withdrawn")


def attach_tooltip(widget, tooltip, text, delay=450):
    """Infobulle au survol de ``widget`` ; ``text`` : chaîne ou fonction.

    Le texte courant est lisible via ``tooltip_text(widget)``. Passer ``None``
    (ou une chaîne vide) désactive l'infobulle sans retirer les liaisons.
    """
    getter = text if callable(text) else (lambda: text)
    widget._tooltip_getter = getter
    state = {"job": None}

    def cancel(_event=None):
        if state["job"] is not None:
            try:
                widget.after_cancel(state["job"])
            except (tk.TclError, ValueError):
                pass
            state["job"] = None
        tooltip.hide()

    def show(x, y):
        state["job"] = None
        value = getter()
        if value and widget.winfo_exists():
            tooltip.show(value, x, y)

    def enter(event):
        cancel()
        if getter():
            state["job"] = widget.after(
                delay, lambda x=event.x_root, y=event.y_root: show(x, y))

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", cancel, add="+")
    widget.bind("<ButtonPress>", cancel, add="+")


def tooltip_text(widget) -> str:
    getter = getattr(widget, "_tooltip_getter", None)
    return (getter() or "") if getter else ""


class Theme:
    """Polices résolues sur le root, icônes et styles ttk."""

    def __init__(self, root):
        self.root = root
        self.family = self._pick_family(root)
        self.mono_family = "Menlo"
        self._icons: dict = {}

        def make(size, weight="normal", family=None):
            # Taille négative = pixels (voir SIZE_* ci-dessus).
            return tkfont.Font(root, family=family or self.family,
                               size=-abs(size), weight=weight)
        self.small = make(SIZE_SMALL)
        self.small_bold = make(SIZE_SMALL, "bold")
        self.body = make(SIZE_BODY)
        self.bold = make(SIZE_BODY, "bold")
        self.title = make(SIZE_TITLE, "bold")
        self.page_title = make(SIZE_PAGE, "bold")
        self.stat = self.display = make(SIZE_STAT, "bold")
        self.mono = make(SIZE_SMALL, family=self.mono_family)
        self.link = make(SIZE_BODY)
        self.link.configure(underline=True)
        self.apply(root)

    @staticmethod
    def _pick_family(root):
        for name in (".AppleSystemUIFont", "Helvetica Neue"):
            try:
                probe = tkfont.Font(root, family=name, size=-SIZE_BODY)
                if probe.actual("family") == name:
                    return name
            except tk.TclError:
                continue
        return "Helvetica"

    # -- icônes -----------------------------------------------------------
    def icon(self, name, size=16, color=TEXT_SECONDARY):
        """Icône SVG (traits fins) mise en cache ; repli PIL si SVG absent."""
        key = (name, size, color)
        image = self._icons.get(key)
        if image is None:
            try:
                image = tk.PhotoImage(master=self.root, format="svg",
                                      data=svg_source(name, size, color))
            except tk.TclError:
                image = self._fallback_icon(size, color)
            self._icons[key] = image
        return image

    def _fallback_icon(self, size, color):
        picture = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(picture)
        draw.ellipse((size * .25, size * .25, size * .75, size * .75),
                     outline=color, width=1)
        return ImageTk.PhotoImage(picture, master=self.root)

    # -- styles ttk -------------------------------------------------------
    def apply(self, root):
        root.configure(bg=SURFACE)
        style = ttk.Style(root)
        style.theme_use("clam")
        root.option_add("*TCombobox*Listbox.background", SURFACE)
        root.option_add("*TCombobox*Listbox.foreground", INK)
        root.option_add("*TCombobox*Listbox.selectBackground", ACCENT_SOFT)
        root.option_add("*TCombobox*Listbox.selectForeground", INK)
        root.option_add("*TCombobox*Listbox.font", self.body)
        flat = {"lightcolor": BORDER_STRONG, "darkcolor": BORDER_STRONG,
                "bordercolor": BORDER_STRONG, "relief": "flat"}

        style.configure(".", font=self.body, background=SURFACE,
                        foreground=INK, troughcolor=OFF_TRACK,
                        focuscolor=ACCENT, selectbackground=ACCENT_SOFT,
                        selectforeground=INK, **flat)
        style.configure("TFrame", background=SURFACE)
        style.configure("TLabel", background=SURFACE, foreground=INK)
        style.configure("TSeparator", background=BORDER)
        style.configure("TButton", background=SURFACE, foreground=INK,
                        padding=(SPACE_3, SPACE_2), anchor="center", **flat)

        # Champs (rayon non disponible sous clam : bordure fine uniforme)
        style.configure("TEntry", fieldbackground=SURFACE, foreground=INK,
                        padding=SPACE_2, insertcolor=INK, **flat)
        style.map("TEntry", bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", ACCENT)],
                  darkcolor=[("focus", ACCENT)])
        style.configure("TCombobox", fieldbackground=SURFACE,
                        background=SURFACE, foreground=INK,
                        arrowcolor=TEXT_SECONDARY, padding=SPACE_2, **flat)
        style.map("TCombobox",
                  fieldbackground=[("readonly", SURFACE),
                                   ("disabled", SURFACE_MUTED)],
                  foreground=[("readonly", INK)],
                  background=[("active", SURFACE_MUTED)],
                  bordercolor=[("focus", ACCENT)],
                  lightcolor=[("focus", ACCENT)],
                  darkcolor=[("focus", ACCENT)])
        style.configure("TSpinbox", fieldbackground=SURFACE, foreground=INK,
                        arrowcolor=TEXT_SECONDARY, background=SURFACE,
                        padding=SPACE_2, **flat)
        style.configure("TCheckbutton", background=SURFACE, foreground=INK,
                        indicatorbackground=SURFACE, indicatorforeground="#FFFFFF",
                        indicatormargin=(0, 0, SPACE_2, 0))
        style.map("TCheckbutton",
                  indicatorbackground=[("selected", INK), ("!selected", SURFACE)],
                  background=[("active", SURFACE)])

        # Défilement, progression
        for orient in ("Vertical", "Horizontal"):
            style.configure(f"{orient}.TScrollbar", background=BORDER_STRONG,
                            troughcolor=SURFACE, bordercolor=SURFACE,
                            lightcolor=BORDER_STRONG, darkcolor=BORDER_STRONG,
                            arrowcolor=TEXT_SECONDARY, arrowsize=12,
                            gripcount=0)
            style.map(f"{orient}.TScrollbar",
                      background=[("active", TEXT_TERTIARY),
                                  ("pressed", TEXT_TERTIARY)])
        style.configure("TProgressbar", troughcolor=OFF_TRACK, background=INK,
                        bordercolor=OFF_TRACK, lightcolor=INK, darkcolor=INK,
                        thickness=6)
        style.configure("TPanedwindow", background=SURFACE)
        return style
