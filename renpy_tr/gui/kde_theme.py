"""KDE Plasma (Breeze Dark / dynamic kdeglobals) theme engine and reusable widgets for Tkinter/ttk."""

from __future__ import annotations

import configparser
import os
import shutil
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font as tkfont, ttk
from typing import Any, Dict, Optional, Tuple, Union


DEFAULT_UI_FONT_SIZE = 12


BREEZE_DARK_DEFAULTS: Dict[str, Any] = {
    "window_bg": "#1b1e20",
    "window_alt": "#292c30",
    "view_bg": "#141618",
    "view_alt": "#1d1f22",
    "button_bg": "#292c30",
    "button_hover": "#31363b",
    "button_active": "#222529",
    "header_bg": "#292c30",
    "sidebar_bg": "#171a1c",
    "card_bg": "#22262a",
    "accent": "#3daee9",
    "accent_hover": "#52b8ec",
    "accent_pressed": "#2c97cf",
    "accent_alt": "#1e5774",
    "selection_fg": "#fcfcfc",
    "fg": "#fcfcfc",
    "fg_muted": "#a1a9b1",
    "disabled_fg": "#6b727a",
    "positive": "#27ae60",
    "positive_hover": "#2ecc71",
    "warning": "#f67400",
    "negative": "#da4453",
    "negative_hover": "#e45c69",
    "border": "#3b4045",
    "font_family": (
        "Segoe UI"
        if sys.platform == "win32"
        else ("Helvetica Neue" if sys.platform == "darwin" else "Noto Sans")
    ),
    "font_size": 10,
    "mono_family": (
        "Consolas"
        if sys.platform == "win32"
        else ("Menlo" if sys.platform == "darwin" else "DejaVu Sans Mono")
    ),
}


def _rgb_to_hex(raw: str) -> Optional[str]:
    """Convert a KDE 'R,G,B' (or 'R,G,B,A') string to '#rrggbb'."""
    if not raw:
        return None
    parts = [p.strip() for p in raw.split(",")]
    if len(parts) < 3:
        return None
    try:
        r, g, b = (max(0, min(255, int(float(parts[i])))) for i in range(3))
    except (ValueError, TypeError):
        return None
    return f"#{r:02x}{g:02x}{b:02x}"


def _hex_to_rgb(color: str) -> Tuple[int, int, int]:
    c = color.lstrip("#")
    if len(c) != 6:
        return (41, 44, 48)
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _mix_hex(hex_a: str, hex_b: str, weight_b: float) -> str:
    """Linearly blend two '#rrggbb' colors."""
    w = max(0.0, min(1.0, weight_b))
    r1, g1, b1 = _hex_to_rgb(hex_a)
    r2, g2, b2 = _hex_to_rgb(hex_b)
    r = int(round(r1 * (1.0 - w) + r2 * w))
    g = int(round(g1 * (1.0 - w) + g2 * w))
    b = int(round(b1 * (1.0 - w) + b2 * w))
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _parse_kde_font(raw: str, default_family: str, default_size: int) -> Tuple[str, int]:
    """Parse Qt/KDE font string like 'Noto Sans,10,-1,5,50,0,0,0,0,0'."""
    if not raw:
        return default_family, default_size
    parts = [p.strip() for p in raw.split(",")]
    family = parts[0] if parts and parts[0] else default_family
    size = default_size
    if len(parts) >= 2:
        try:
            parsed_size = int(round(float(parts[1])))
            if 7 <= parsed_size <= 24:
                size = parsed_size
        except (ValueError, TypeError):
            pass
    return family, size


def load_kde_palette(kdeglobals_path: Optional[Union[str, Path]] = None) -> Dict[str, Any]:
    """Load active KDE Plasma colors and font from ~/.config/kdeglobals with Breeze Dark defaults."""
    palette: Dict[str, Any] = dict(BREEZE_DARK_DEFAULTS)
    path = Path(kdeglobals_path) if kdeglobals_path is not None else Path.home() / ".config" / "kdeglobals"

    if not path.is_file():
        return palette

    parser = configparser.RawConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # preserve case
    try:
        parser.read(path, encoding="utf-8")
    except Exception:
        return palette

    def get_color(section: str, key: str) -> Optional[str]:
        if parser.has_option(section, key):
            return _rgb_to_hex(parser.get(section, key))
        return None

    # Window
    if c := get_color("Colors:Window", "BackgroundNormal"):
        palette["window_bg"] = c
    if c := get_color("Colors:Window", "BackgroundAlternate"):
        palette["window_alt"] = c
    if c := get_color("Colors:Window", "ForegroundNormal"):
        palette["fg"] = c
    if c := get_color("Colors:Window", "ForegroundInactive"):
        palette["fg_muted"] = c
    if c := get_color("Colors:Window", "ForegroundPositive"):
        palette["positive"] = c
    if c := get_color("Colors:Window", "ForegroundNeutral"):
        palette["warning"] = c
    if c := get_color("Colors:Window", "ForegroundNegative"):
        palette["negative"] = c

    # View
    if c := get_color("Colors:View", "BackgroundNormal"):
        palette["view_bg"] = c
    if c := get_color("Colors:View", "BackgroundAlternate"):
        palette["view_alt"] = c

    # Button
    if c := get_color("Colors:Button", "BackgroundNormal"):
        palette["button_bg"] = c

    # Header
    if c := get_color("Colors:Header", "BackgroundNormal"):
        palette["header_bg"] = c

    # Selection / Accent
    if c := get_color("Colors:Selection", "BackgroundNormal"):
        palette["accent"] = c
    elif c := get_color("Colors:Button", "DecorationHover"):
        palette["accent"] = c

    if c := get_color("Colors:Selection", "ForegroundNormal"):
        palette["selection_fg"] = c
    if c := get_color("Colors:Selection", "BackgroundAlternate"):
        palette["accent_alt"] = c

    # Derived Breeze interaction & surface shades
    if palette["button_bg"] != BREEZE_DARK_DEFAULTS["button_bg"]:
        palette["button_hover"] = _mix_hex(palette["button_bg"], palette["fg"], 0.08)
        palette["button_active"] = _mix_hex(palette["button_bg"], "#000000", 0.14)
    if palette["accent"] != BREEZE_DARK_DEFAULTS["accent"]:
        palette["accent_hover"] = _mix_hex(palette["accent"], "#ffffff", 0.14)
        palette["accent_pressed"] = _mix_hex(palette["accent"], "#000000", 0.16)

    palette["sidebar_bg"] = _mix_hex(palette["view_bg"], palette["window_bg"], 0.45)
    palette["card_bg"] = _mix_hex(palette["window_bg"], palette["button_bg"], 0.65)
    palette["border"] = _mix_hex(palette["button_bg"], palette["fg_muted"], 0.18)
    palette["disabled_fg"] = _mix_hex(palette["fg_muted"], palette["window_bg"], 0.45)
    palette["positive_hover"] = _mix_hex(palette["positive"], "#ffffff", 0.12)
    palette["negative_hover"] = _mix_hex(palette["negative"], "#ffffff", 0.12)

    # Fonts from [General]
    if parser.has_option("General", "font"):
        fam, sz = _parse_kde_font(
            parser.get("General", "font"),
            BREEZE_DARK_DEFAULTS["font_family"],
            BREEZE_DARK_DEFAULTS["font_size"],
        )
        palette["font_family"] = fam
        palette["font_size"] = sz
    if parser.has_option("General", "fixed"):
        mono_fam, _ = _parse_kde_font(
            parser.get("General", "fixed"),
            BREEZE_DARK_DEFAULTS["mono_family"],
            BREEZE_DARK_DEFAULTS["font_size"],
        )
        palette["mono_family"] = mono_fam

    return palette


def _resolve_font_family(root: tk.Misc, preferred: str, fallbacks: Tuple[str, ...]) -> str:
    try:
        available = set(tkfont.families(root))
    except tk.TclError:
        return preferred
    for candidate in (preferred, *fallbacks):
        if candidate in available:
            return candidate
    return preferred


def configure_treeview_tags(tree: ttk.Treeview, palette: Optional[Dict[str, Any]] = None) -> None:
    """Apply Breeze alternating row and status tags to a ttk.Treeview."""
    p = palette or load_kde_palette()
    tree.tag_configure("odd", background=p["view_bg"], foreground=p["fg"])
    tree.tag_configure("even", background=p["view_alt"], foreground=p["fg"])
    tree.tag_configure("ok", foreground=p["positive"])
    tree.tag_configure("approved", foreground=p["positive"])
    tree.tag_configure("warn", foreground=p["warning"])
    tree.tag_configure("err", foreground=p["negative"])
    tree.tag_configure("qa_error", foreground=p["negative"])
    tree.tag_configure("muted", foreground=p["fg_muted"])


def _font_size_map(base_size: int) -> Dict[str, int]:
    return {
        "base": base_size,
        "bold": base_size,
        "small": max(10, base_size - 1),
        "small_bold": max(10, base_size - 1),
        "heading": base_size + 2,
        "title": base_size + 5,
        "mono": max(10, base_size - 1),
        "mono_bold": max(10, base_size - 1),
    }


def apply_kde_theme(
    root: tk.Tk,
    palette: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Configure ttk.Style('clam') and Tk defaults to look authentically like KDE Plasma Breeze."""
    p = dict(palette) if palette is not None else load_kde_palette()

    font_family = _resolve_font_family(
        root,
        str(p.get("font_family", "Noto Sans")),
        ("Noto Sans", "DejaVu Sans", "Liberation Sans", "Ubuntu", "Helvetica"),
    )
    mono_family = _resolve_font_family(
        root,
        str(p.get("mono_family", "DejaVu Sans Mono")),
        ("Noto Sans Mono", "DejaVu Sans Mono", "Liberation Mono", "Courier"),
    )
    font_size = max(DEFAULT_UI_FONT_SIZE, int(p.get("font_size", DEFAULT_UI_FONT_SIZE)))

    # Okunaklılık için ikincil metin ve salt-okunur kutu kontrastını güçlendir
    p["fg_muted"] = _mix_hex(p["fg_muted"], p["fg"], 0.22)
    p["fg_readable"] = _mix_hex(p["fg"], p["fg_muted"], 0.18)

    p["font_family"] = font_family
    p["mono_family"] = mono_family
    p["font_size"] = font_size

    sizes = _font_size_map(font_size)
    fonts: Dict[str, tkfont.Font] = {
        "base": tkfont.Font(root=root, family=font_family, size=sizes["base"], weight="normal"),
        "bold": tkfont.Font(root=root, family=font_family, size=sizes["bold"], weight="bold"),
        "small": tkfont.Font(root=root, family=font_family, size=sizes["small"], weight="normal"),
        "small_bold": tkfont.Font(root=root, family=font_family, size=sizes["small_bold"], weight="bold"),
        "heading": tkfont.Font(root=root, family=font_family, size=sizes["heading"], weight="bold"),
        "title": tkfont.Font(root=root, family=font_family, size=sizes["title"], weight="bold"),
        "mono": tkfont.Font(root=root, family=mono_family, size=sizes["mono"], weight="normal"),
        "mono_bold": tkfont.Font(root=root, family=mono_family, size=sizes["mono_bold"], weight="bold"),
    }
    p["fonts"] = fonts

    # Update standard Tk named fonts
    for named in (
        "TkDefaultFont",
        "TkTextFont",
        "TkMenuFont",
        "TkCaptionFont",
        "TkIconFont",
        "TkTooltipFont",
    ):
        try:
            tkfont.nametofont(named).configure(family=font_family, size=font_size)
        except tk.TclError:
            pass
    try:
        tkfont.nametofont("TkHeadingFont").configure(family=font_family, size=font_size, weight="bold")
        tkfont.nametofont("TkSmallCaptionFont").configure(family=font_family, size=sizes["small"])
        tkfont.nametofont("TkFixedFont").configure(family=mono_family, size=sizes["mono"])
    except tk.TclError:
        pass

    root.configure(bg=p["window_bg"])

    # Classic Tk widget colors (Menu, Listbox, Text, Combobox popup, Spinbox)
    root.option_add("*Font", (font_family, font_size))
    root.option_add("*Menu.background", p["button_bg"])
    root.option_add("*Menu.foreground", p["fg"])
    root.option_add("*Menu.activeBackground", p["accent"])
    root.option_add("*Menu.activeForeground", p["selection_fg"])
    root.option_add("*Menu.selectColor", p["accent"])
    root.option_add("*Menu.relief", "flat")
    root.option_add("*Menu.borderWidth", 1)

    root.option_add("*Listbox.background", p["view_bg"])
    root.option_add("*Listbox.foreground", p["fg"])
    root.option_add("*Listbox.selectBackground", p["accent"])
    root.option_add("*Listbox.selectForeground", p["selection_fg"])
    root.option_add("*Listbox.highlightThickness", 1)
    root.option_add("*Listbox.highlightBackground", p["border"])
    root.option_add("*Listbox.highlightColor", p["accent"])

    root.option_add("*TCombobox*Listbox.background", p["view_bg"])
    root.option_add("*TCombobox*Listbox.foreground", p["fg"])
    root.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", p["selection_fg"])

    root.option_add("*Text.background", p["view_bg"])
    root.option_add("*Text.foreground", p["fg"])
    root.option_add("*Text.insertBackground", p["fg"])
    root.option_add("*Text.selectBackground", p["accent"])
    root.option_add("*Text.selectForeground", p["selection_fg"])
    root.option_add("*Text.highlightThickness", 1)
    root.option_add("*Text.highlightBackground", p["border"])
    root.option_add("*Text.highlightColor", p["accent"])
    root.option_add("*Text.relief", "flat")

    style = ttk.Style(root)
    style.theme_use("clam")

    base_font = fonts["base"]
    bold_font = fonts["bold"]
    small_font = fonts["small"]
    small_bold = fonts["small_bold"]
    heading_font = fonts["heading"]
    title_font = fonts["title"]

    # Global defaults
    style.configure(
        ".",
        background=p["window_bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        darkcolor=p["border"],
        lightcolor=p["border"],
        troughcolor=p["view_bg"],
        focuscolor=p["accent"],
        selectbackground=p["accent"],
        selectforeground=p["selection_fg"],
        insertcolor=p["fg"],
        font=base_font,
    )

    # Frames
    style.configure("TFrame", background=p["window_bg"])
    style.configure("Surface.TFrame", background=p["window_bg"])
    style.configure("Header.TFrame", background=p["header_bg"])
    style.configure("Sidebar.TFrame", background=p["sidebar_bg"])
    style.configure(
        "Card.TFrame",
        background=p["card_bg"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "EngineCard.TFrame",
        background=p["button_bg"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "EngineCardActive.TFrame",
        background=p["card_bg"],
        bordercolor=p["accent"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        relief="solid",
        borderwidth=2,
    )

    # Labels
    style.configure("TLabel", background=p["window_bg"], foreground=p["fg"], font=base_font)
    style.configure("Title.TLabel", background=p["window_bg"], foreground=p["fg"], font=title_font)
    style.configure("Heading.TLabel", background=p["window_bg"], foreground=p["fg"], font=heading_font)
    style.configure("Muted.TLabel", background=p["window_bg"], foreground=p["fg_muted"], font=small_font)
    style.configure("Accent.TLabel", background=p["window_bg"], foreground=p["accent"], font=bold_font)
    style.configure("Success.TLabel", background=p["window_bg"], foreground=p["positive"], font=bold_font)
    style.configure("Warning.TLabel", background=p["window_bg"], foreground=p["warning"], font=bold_font)
    style.configure("Danger.TLabel", background=p["window_bg"], foreground=p["negative"], font=bold_font)

    # Container-matched labels (for Card / Sidebar / Header)
    style.configure("Card.TLabel", background=p["card_bg"], foreground=p["fg"], font=base_font)
    style.configure("CardHeading.TLabel", background=p["card_bg"], foreground=p["fg"], font=heading_font)
    style.configure("CardMuted.TLabel", background=p["card_bg"], foreground=p["fg_muted"], font=small_font)
    style.configure("Sidebar.TLabel", background=p["sidebar_bg"], foreground=p["fg"], font=base_font)
    style.configure("SidebarTitle.TLabel", background=p["sidebar_bg"], foreground=p["fg"], font=heading_font)
    style.configure("SidebarMuted.TLabel", background=p["sidebar_bg"], foreground=p["fg_muted"], font=small_font)
    style.configure("Header.TLabel", background=p["header_bg"], foreground=p["fg"], font=bold_font)

    # Status pill labels
    style.configure(
        "Pill.TLabel",
        background=p["button_bg"],
        foreground=p["fg"],
        font=small_bold,
        padding=(8, 3),
    )
    style.configure(
        "SuccessPill.TLabel",
        background=p["positive"],
        foreground="#ffffff",
        font=small_bold,
        padding=(8, 3),
    )
    style.configure(
        "MutedPill.TLabel",
        background=p["button_bg"],
        foreground=p["fg_muted"],
        font=small_bold,
        padding=(8, 3),
    )
    style.configure(
        "AccentPill.TLabel",
        background=p["accent_alt"],
        foreground=p["fg"],
        font=small_bold,
        padding=(8, 3),
    )
    style.configure(
        "DangerPill.TLabel",
        background=p["negative"],
        foreground="#ffffff",
        font=small_bold,
        padding=(8, 3),
    )

    # Labelframe
    style.configure(
        "TLabelframe",
        background=p["window_bg"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        relief="solid",
        borderwidth=1,
    )
    style.configure(
        "TLabelframe.Label",
        background=p["window_bg"],
        foreground=p["fg_muted"],
        font=small_bold,
    )

    # Buttons
    style.configure(
        "TButton",
        background=p["button_bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["button_bg"],
        darkcolor=p["button_bg"],
        focuscolor=p["accent"],
        relief="flat",
        borderwidth=1,
        padding=(12, 6),
        font=base_font,
    )
    style.map(
        "TButton",
        background=[
            ("disabled", p["window_bg"]),
            ("pressed", p["button_active"]),
            ("active", p["button_hover"]),
        ],
        foreground=[("disabled", p["disabled_fg"])],
        bordercolor=[
            ("disabled", p["border"]),
            ("pressed", p["accent"]),
            ("active", p["accent"]),
            ("focus", p["accent"]),
        ],
        lightcolor=[("active", p["accent"]), ("focus", p["accent"])],
        darkcolor=[("active", p["accent"]), ("focus", p["accent"])],
    )

    style.configure(
        "Accent.TButton",
        background=p["accent"],
        foreground="#ffffff",
        bordercolor=p["accent"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        focuscolor="#ffffff",
        relief="flat",
        borderwidth=1,
        padding=(14, 7),
        font=bold_font,
    )
    style.map(
        "Accent.TButton",
        background=[
            ("disabled", p["button_bg"]),
            ("pressed", p["accent_pressed"]),
            ("active", p["accent_hover"]),
        ],
        foreground=[("disabled", p["disabled_fg"]), ("active", "#ffffff")],
        bordercolor=[
            ("disabled", p["border"]),
            ("pressed", p["accent_pressed"]),
            ("active", p["accent_hover"]),
        ],
    )

    style.configure(
        "Success.TButton",
        background=p["positive"],
        foreground="#ffffff",
        bordercolor=p["positive"],
        lightcolor=p["positive"],
        darkcolor=p["positive"],
        relief="flat",
        borderwidth=1,
        padding=(12, 6),
        font=bold_font,
    )
    style.map(
        "Success.TButton",
        background=[
            ("disabled", p["button_bg"]),
            ("pressed", _mix_hex(p["positive"], "#000000", 0.15)),
            ("active", p["positive_hover"]),
        ],
        foreground=[("disabled", p["disabled_fg"]), ("active", "#ffffff")],
        bordercolor=[("disabled", p["border"]), ("active", p["positive_hover"])],
    )

    style.configure(
        "Danger.TButton",
        background=p["negative"],
        foreground="#ffffff",
        bordercolor=p["negative"],
        lightcolor=p["negative"],
        darkcolor=p["negative"],
        relief="flat",
        borderwidth=1,
        padding=(12, 6),
        font=bold_font,
    )
    style.map(
        "Danger.TButton",
        background=[
            ("disabled", p["button_bg"]),
            ("pressed", _mix_hex(p["negative"], "#000000", 0.15)),
            ("active", p["negative_hover"]),
        ],
        foreground=[("disabled", p["disabled_fg"]), ("active", "#ffffff")],
        bordercolor=[("disabled", p["border"]), ("active", p["negative_hover"])],
    )

    style.configure(
        "Sidebar.TButton",
        background=p["sidebar_bg"],
        foreground=p["fg"],
        bordercolor=p["sidebar_bg"],
        lightcolor=p["sidebar_bg"],
        darkcolor=p["sidebar_bg"],
        anchor="w",
        relief="flat",
        borderwidth=1,
        padding=(12, 8),
        font=base_font,
    )
    style.map(
        "Sidebar.TButton",
        background=[
            ("pressed", p["accent_alt"]),
            ("active", p["button_hover"]),
        ],
        bordercolor=[
            ("pressed", p["accent"]),
            ("active", p["border"]),
        ],
    )

    style.configure(
        "SidebarActive.TButton",
        background=p["accent_alt"],
        foreground=p["fg"],
        bordercolor=p["accent"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        anchor="w",
        relief="flat",
        borderwidth=1,
        padding=(12, 8),
        font=bold_font,
    )

    # Notebook
    style.configure(
        "TNotebook",
        background=p["window_bg"],
        bordercolor=p["border"],
        lightcolor=p["window_bg"],
        darkcolor=p["window_bg"],
        borderwidth=0,
        tabmargins=(0, 4, 0, 0),
    )
    style.configure(
        "TNotebook.Tab",
        background=p["window_bg"],
        foreground=p["fg_muted"],
        bordercolor=p["border"],
        lightcolor=p["window_bg"],
        darkcolor=p["window_bg"],
        padding=(18, 9),
        font=base_font,
    )
    style.map(
        "TNotebook.Tab",
        background=[
            ("selected", p["button_bg"]),
            ("active", p["button_hover"]),
        ],
        foreground=[
            ("selected", p["fg"]),
            ("active", p["fg"]),
        ],
        bordercolor=[
            ("selected", p["accent"]),
            ("active", p["border"]),
        ],
        lightcolor=[
            ("selected", p["accent"]),
            ("active", p["button_hover"]),
        ],
        expand=[("selected", [0, 2, 0, 0])],
    )

    # Treeview
    style.configure(
        "Treeview",
        background=p["view_bg"],
        fieldbackground=p["view_bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["border"],
        darkcolor=p["border"],
        rowheight=max(32, int(round(font_size * 2.85))),
        font=base_font,
    )
    style.map(
        "Treeview",
        background=[("selected", p["accent"])],
        foreground=[("selected", p["selection_fg"])],
    )
    style.configure(
        "Treeview.Heading",
        background=p["header_bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["header_bg"],
        darkcolor=p["border"],
        relief="flat",
        padding=(8, 6),
        font=small_bold,
    )
    style.map(
        "Treeview.Heading",
        background=[("pressed", p["button_active"]), ("active", p["button_hover"])],
        foreground=[("active", p["fg"])],
    )

    # Entry, Combobox, Spinbox
    style.configure(
        "TEntry",
        fieldbackground=p["view_bg"],
        foreground=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["view_bg"],
        darkcolor=p["view_bg"],
        insertcolor=p["fg"],
        padding=(8, 5),
    )
    style.map(
        "TEntry",
        bordercolor=[("focus", p["accent"]), ("active", p["accent"])],
        lightcolor=[("focus", p["accent"])],
        fieldbackground=[("disabled", p["window_bg"]), ("readonly", p["window_bg"])],
        foreground=[("disabled", p["disabled_fg"])],
    )

    style.configure(
        "TCombobox",
        fieldbackground=p["view_bg"],
        background=p["button_bg"],
        foreground=p["fg"],
        arrowcolor=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["view_bg"],
        darkcolor=p["view_bg"],
        selectbackground=p["accent"],
        selectforeground=p["selection_fg"],
        padding=(8, 5),
    )
    style.map(
        "TCombobox",
        fieldbackground=[("readonly", p["view_bg"]), ("disabled", p["window_bg"])],
        foreground=[("readonly", p["fg"]), ("disabled", p["disabled_fg"])],
        background=[("active", p["button_hover"]), ("pressed", p["button_active"])],
        bordercolor=[("focus", p["accent"]), ("active", p["accent"])],
        arrowcolor=[("active", p["accent"]), ("disabled", p["disabled_fg"])],
    )

    style.configure(
        "TSpinbox",
        fieldbackground=p["view_bg"],
        background=p["button_bg"],
        foreground=p["fg"],
        arrowcolor=p["fg"],
        bordercolor=p["border"],
        lightcolor=p["view_bg"],
        darkcolor=p["view_bg"],
        insertcolor=p["fg"],
        padding=(6, 4),
    )
    style.map(
        "TSpinbox",
        bordercolor=[("focus", p["accent"]), ("active", p["accent"])],
        arrowcolor=[("active", p["accent"]), ("disabled", p["disabled_fg"])],
    )

    # Checkbutton & Radiobutton
    for prefix, bg_key in (("", "window_bg"), ("Card.", "card_bg")):
        bg_val = p[bg_key]
        style.configure(
            f"{prefix}TCheckbutton",
            background=bg_val,
            foreground=p["fg"],
            indicatorbackground=p["view_bg"],
            indicatorforeground=p["fg"],
            indicatormargin=4,
            focuscolor=p["accent"],
            padding=(4, 4),
        )
        style.map(
            f"{prefix}TCheckbutton",
            background=[("active", bg_val)],
            foreground=[("disabled", p["disabled_fg"])],
            indicatorbackground=[
                ("selected", p["accent"]),
                ("active", p["button_hover"]),
            ],
            indicatorforeground=[("selected", "#ffffff")],
        )

        style.configure(
            f"{prefix}TRadiobutton",
            background=bg_val,
            foreground=p["fg"],
            indicatorbackground=p["view_bg"],
            indicatorforeground=p["fg"],
            indicatormargin=4,
            focuscolor=p["accent"],
            padding=(4, 4),
        )
        style.map(
            f"{prefix}TRadiobutton",
            background=[("active", bg_val)],
            foreground=[("disabled", p["disabled_fg"])],
            indicatorbackground=[
                ("selected", p["accent"]),
                ("active", p["button_hover"]),
            ],
            indicatorforeground=[("selected", "#ffffff")],
        )

    # Progressbar
    style.configure(
        "TProgressbar",
        background=p["accent"],
        troughcolor=p["view_bg"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        thickness=8,
    )
    style.configure(
        "Horizontal.TProgressbar",
        background=p["accent"],
        troughcolor=p["view_bg"],
        bordercolor=p["border"],
        lightcolor=p["accent"],
        darkcolor=p["accent"],
        thickness=8,
    )
    style.configure(
        "Success.Horizontal.TProgressbar",
        background=p["positive"],
        troughcolor=p["view_bg"],
        bordercolor=p["border"],
        lightcolor=p["positive"],
        darkcolor=p["positive"],
        thickness=8,
    )

    # Scrollbars
    for orient in ("Vertical", "Horizontal"):
        style.configure(
            f"{orient}.TScrollbar",
            background=p["button_hover"],
            troughcolor=p["view_bg"],
            bordercolor=p["view_bg"],
            lightcolor=p["button_hover"],
            darkcolor=p["button_hover"],
            arrowcolor=p["fg_muted"],
            gripcount=0,
            arrowsize=12,
        )
        style.map(
            f"{orient}.TScrollbar",
            background=[
                ("pressed", p["accent_hover"]),
                ("active", p["accent"]),
            ],
            arrowcolor=[("active", p["fg"])],
        )

    # Separator & Panedwindow
    style.configure("TSeparator", background=p["border"])
    style.configure("TPanedwindow", background=p["window_bg"])
    style.configure("Sash", background=p["border"], sashthickness=5)

    return p


class ProgressRing(tk.Canvas):
    """Circular KDE Breeze progress ring widget."""

    def __init__(
        self,
        parent: tk.Misc,
        size: int = 92,
        palette: Optional[Dict[str, Any]] = None,
        stroke_width: int = 8,
        bg: Optional[str] = None,
        **kwargs: Any,
    ) -> None:
        self._palette = palette or load_kde_palette()
        self._size = max(56, int(size))
        self._stroke = max(3, int(stroke_width))
        canvas_bg = bg or self._palette.get("card_bg", self._palette["window_bg"])

        super().__init__(
            parent,
            width=self._size,
            height=self._size,
            bg=canvas_bg,
            highlightthickness=0,
            bd=0,
            **kwargs,
        )

        pad = self._stroke + 4
        coords = (pad, pad, self._size - pad, self._size - pad)
        center = self._size / 2.0
        font_family = str(self._palette.get("font_family", "Noto Sans"))
        pct_size, sub_size = self._ring_font_sizes()

        self._track_id = self.create_oval(
            *coords,
            outline=self._palette["border"],
            width=self._stroke,
        )
        self._arc_id = self.create_arc(
            *coords,
            start=90,
            extent=0,
            style=tk.ARC,
            outline=self._palette["accent"],
            width=self._stroke,
        )
        self._full_ring_id = self.create_oval(
            *coords,
            outline="",
            width=self._stroke,
        )
        self._pct_id = self.create_text(
            center,
            center - max(5, self._size * 0.08),
            text="0%",
            fill=self._palette["fg"],
            font=(font_family, pct_size, "bold"),
        )
        self._sub_id = self.create_text(
            center,
            center + max(11, self._size * 0.14),
            text="Tamamlandı",
            fill=self._palette["fg_muted"],
            font=(font_family, sub_size),
        )

    def _ring_font_sizes(self) -> Tuple[int, int]:
        ui_sz = int(self._palette.get("font_size", DEFAULT_UI_FONT_SIZE))
        pct_size = max(12, min(20, int(round(self._size * 0.17)) + max(0, ui_sz - 11)))
        sub_size = max(9, min(12, int(round(self._size * 0.10))))
        return pct_size, sub_size

    def set_progress(self, percent: float, subtitle: str = "Tamamlandı") -> None:
        """Update ring fill percentage (0-100) and subtitle text."""
        pct = max(0.0, min(100.0, float(percent)))
        color = self._palette["positive"] if pct >= 99.95 else self._palette["accent"]

        if pct >= 99.95:
            self.itemconfigure(self._arc_id, extent=0)
            self.itemconfigure(self._full_ring_id, outline=color)
        else:
            self.itemconfigure(self._full_ring_id, outline="")
            self.itemconfigure(self._arc_id, extent=-3.6 * pct, outline=color)

        pct_text = f"{int(round(pct))}%" if pct >= 10 or pct == 0 else f"{pct:.1f}%"
        self.itemconfigure(self._pct_id, text=pct_text)
        self.itemconfigure(self._sub_id, text=subtitle)


class ToastManager:
    """Non-blocking bottom-right KDE Plasma toast notification banner."""

    def __init__(self, root: tk.Misc, palette: Optional[Dict[str, Any]] = None) -> None:
        self._root = root
        self._palette = palette or load_kde_palette()
        self._frame: Optional[tk.Frame] = None
        self._after_id: Optional[str] = None

    def clear(self) -> None:
        """Dismiss any active toast immediately."""
        if self._after_id is not None:
            try:
                self._root.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None
        if self._frame is not None:
            try:
                self._frame.destroy()
            except tk.TclError:
                pass
            self._frame = None

    def show(self, message: str, kind: str = "info", duration_ms: int = 3800) -> None:
        """Display a non-blocking bottom-right toast banner.

        kind: 'info' | 'ok' | 'err' (also accepts 'success', 'warn', 'warning', 'error').
        """
        self.clear()

        p = self._palette
        kind_norm = (kind or "info").lower()
        stripe_map = {
            "info": p["accent"],
            "ok": p["positive"],
            "success": p["positive"],
            "warn": p["warning"],
            "warning": p["warning"],
            "err": p["negative"],
            "error": p["negative"],
        }
        stripe_color = stripe_map.get(kind_norm, p["accent"])
        font_family = str(p.get("font_family", "Noto Sans"))
        font_size = int(p.get("font_size", DEFAULT_UI_FONT_SIZE))
        toast_font = (p.get("fonts") or {}).get("base") or (font_family, font_size)
        close_font = (p.get("fonts") or {}).get("small") or (font_family, max(10, font_size - 1))

        container = tk.Frame(
            self._root,
            bg=p["button_bg"],
            highlightbackground=stripe_color,
            highlightthickness=1,
            bd=0,
        )
        stripe = tk.Frame(container, bg=stripe_color, width=5)
        stripe.pack(side=tk.LEFT, fill=tk.Y)

        lbl = tk.Label(
            container,
            text=message,
            bg=p["button_bg"],
            fg=p["fg"],
            font=toast_font,
            justify=tk.LEFT,
            wraplength=440,
            padx=12,
            pady=9,
        )
        lbl.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        close_lbl = tk.Label(
            container,
            text="✕",
            bg=p["button_bg"],
            fg=p["fg_muted"],
            font=close_font,
            padx=8,
            pady=9,
            cursor="hand2",
        )
        close_lbl.pack(side=tk.RIGHT, anchor="n")

        for widget in (container, stripe, lbl, close_lbl):
            widget.bind("<Button-1>", lambda _e: self.clear())

        container.place(relx=1.0, rely=1.0, x=-18, y=-18, anchor="se")
        container.lift()

        self._frame = container
        if duration_ms > 0:
            self._after_id = self._root.after(duration_ms, self.clear)


def _normalize_initial_dir(initial_dir: str) -> str:
    if initial_dir:
        expanded = os.path.expanduser(initial_dir)
        if os.path.isdir(expanded):
            return expanded
    return os.path.expanduser("~")


def has_external_file_picker() -> bool:
    """Linux'ta kdialog/zenity varsa True döner; yoksa Tk filedialog ana thread'de çalışmalıdır."""
    return sys.platform == "linux" and bool(shutil.which("kdialog") or shutil.which("zenity"))


def pick_directory_native(
    parent: Optional[tk.Misc] = None,
    initial_dir: str = "",
    title: str = "Oyun Klasörü Seç",
) -> str:
    """Pick a directory using KDE kdialog/zenity on Linux, falling back to tkinter filedialog."""
    start_dir = _normalize_initial_dir(initial_dir)

    if sys.platform == "linux" and (kdialog := shutil.which("kdialog")):
        try:
            proc = subprocess.run(
                [kdialog, "--getexistingdirectory", start_dir, "--title", title],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    if sys.platform == "linux" and (zenity := shutil.which("zenity")):
        try:
            proc = subprocess.run(
                [
                    zenity,
                    "--file-selection",
                    "--directory",
                    f"--filename={start_dir.rstrip(os.sep)}{os.sep}",
                    f"--title={title}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    chosen = filedialog.askdirectory(parent=parent, initialdir=start_dir, title=title)
    return str(chosen or "").strip()


def pick_save_file_native(
    parent: Optional[tk.Misc] = None,
    initial_dir: str = "",
    default_name: str = "",
    filter_pattern: str = "*.zip",
    title: str = "Dosya Kaydet",
) -> str:
    """Pick a save file path using KDE kdialog, falling back to zenity, then tkinter filedialog."""
    start_dir = _normalize_initial_dir(initial_dir)
    initial_path = os.path.join(start_dir, default_name) if default_name else start_dir

    if sys.platform == "linux" and (kdialog := shutil.which("kdialog")):
        try:
            proc = subprocess.run(
                [kdialog, "--getsavefilename", initial_path, filter_pattern, "--title", title],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    if sys.platform == "linux" and (zenity := shutil.which("zenity")):
        try:
            proc = subprocess.run(
                [
                    zenity,
                    "--file-selection",
                    "--save",
                    "--confirm-overwrite",
                    f"--filename={initial_path}",
                    f"--title={title}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    ext = ""
    if filter_pattern.startswith("*."):
        ext = filter_pattern[1:]
    chosen = filedialog.asksaveasfilename(
        parent=parent,
        initialdir=start_dir,
        initialfile=default_name,
        defaultextension=ext,
        title=title,
    )
    return str(chosen or "").strip()


def pick_open_file_native(
    parent: Optional[tk.Misc] = None,
    initial_dir: str = "",
    filter_pattern: str = "*.ttf *.otf *.ttc",
    title: str = "Font Dosyası Seç",
) -> str:
    """Pick an existing file using KDE kdialog, falling back to zenity, then tkinter filedialog."""
    start_dir = _normalize_initial_dir(initial_dir)

    if sys.platform == "linux" and (kdialog := shutil.which("kdialog")):
        try:
            proc = subprocess.run(
                [kdialog, "--getopenfilename", start_dir, filter_pattern, "--title", title],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    if sys.platform == "linux" and (zenity := shutil.which("zenity")):
        try:
            proc = subprocess.run(
                [
                    zenity,
                    "--file-selection",
                    f"--filename={start_dir.rstrip(os.sep)}{os.sep}",
                    f"--file-filter=Fontlar | {filter_pattern}",
                    f"--title={title}",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode == 0:
                return proc.stdout.strip()
            if proc.returncode == 1:
                return ""
        except OSError:
            pass

    chosen = filedialog.askopenfilename(
        parent=parent,
        initialdir=start_dir,
        filetypes=[("Font Dosyaları", filter_pattern), ("Tüm Dosyalar", "*.*")],
        title=title,
    )
    return str(chosen or "").strip()
