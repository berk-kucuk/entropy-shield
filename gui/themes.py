from __future__ import annotations

import os

# ─────────────────────────────────────────────────────────────────────────────
#  Monochrome glass themes.
#
#  Black, white and grey — with exactly two exceptions: each privacy layer's
#  icon carries its own colour, and the status title turns green when
#  protected / red when not.  Every theme is a frosted
#  glass UI over an animated backdrop; each glass panel shows a truly blurred
#  copy of what lies behind it (see _GlowFrame / GlassPanel).  The blur is
#  rendered inside the window, so it looks the same on every desktop and
#  compositor.
#
#  There is one theme, OLED: pure black with plain frosted glass.  States are
#  told apart by tone, icon and wording rather than colour: protected = full
#  white, connecting = mid grey, off = dim grey, error = white with an alert
#  icon.
# ─────────────────────────────────────────────────────────────────────────────


def _hex(rgb) -> str:
    return "#%02x%02x%02x" % tuple(rgb)


_DARK = dict(
    dark=True,
    bg_rgb=(6, 6, 6), bg2_rgb=(0, 0, 0),
    aurora=[((255, 255, 255), 10), ((160, 160, 160), 9), ((255, 255, 255), 5)],
    accent=(245, 245, 245), off_rgb=(115, 115, 115),
    amber_rgb=(170, 170, 170), red_rgb=(255, 255, 255),
    text="#f5f5f5", text_muted="#a3a3a3", text_dim="#5e5e5e",
    glass=(255, 255, 255, 9), glass_strong=(17, 17, 17, 236),
    glass_border=(255, 255, 255, 22), glass_hi=6, frost=150,
    log_fg="#a8a8a8", input_bg="rgba(255,255,255,0.05)",
    input_border="rgba(255,255,255,0.13)", scrollbar="rgba(255,255,255,0.15)",
    on_accent="#000000",
    status_ok=(34, 197, 94), status_bad=(239, 68, 68),
    layers={
        "tor":          (178, 128, 230),   # Tor purple
        "dnscrypt":     (56, 189, 248),    # sky blue
        "i2p":          (251, 191, 36),    # amber
        "onion_server": (251, 113, 133),   # rose
    },
    font="'Inter','SF Pro Display','Segoe UI Variable','Segoe UI','Noto Sans',sans-serif",
    font_px=13, radius=18, bw=1,
)


def _theme(**kw) -> dict:
    """Fill in the derived/compatibility keys every theme shares."""
    t = dict(kw)
    t["accent2"] = t["accent"]
    t["glow"] = {"off": t["off_rgb"], "connecting": t["amber_rgb"],
                 "on": t["accent"], "error": t["red_rgb"]}
    # Keys older code paths still read.
    t["green"]  = _hex(t["accent"])
    t["blue"]   = _hex(t["amber_rgb"])
    t["yellow"] = _hex(t["amber_rgb"])
    t["red"]    = _hex(t["red_rgb"])
    t["bg"]     = _hex(t["bg_rgb"])
    return t


# OLED — pure black, plain frosted glass
OLED = _theme(**{**_DARK, "name": "oled"})

THEMES = {"oled": OLED}

# ── state ─────────────────────────────────────────────────────────────────────

_current: dict = OLED


def current() -> dict:
    return _current


def set_theme(name: str) -> None:
    """OLED is the only theme; older configs may still name a removed one."""
    global _current
    _current = OLED


def rgba(rgb, a) -> str:
    """CSS rgba() from an (r, g, b) tuple and an alpha in 0..255."""
    r, g, b = rgb[:3]
    return f"rgba({r},{g},{b},{a / 255:.3f})"


def px(c: dict, n: float) -> str:
    """Scale a font size designed for 13 px body text to this theme's typeface."""
    return f"{max(6, round(n * c['font_px'] / 13))}px"


# ── QSS builder ───────────────────────────────────────────────────────────────

# Stylesheets cannot tint an icon, so this one is stored in its colour.
_ARROW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icons", "combo-arrow.svg")


def build_qss(c: dict) -> str:
    dark   = c["dark"]
    r      = c["radius"]
    bw     = c["bw"]
    acc    = c["accent"]
    red    = c["red_rgb"]
    border = rgba(c["glass_border"], c["glass_border"][3])
    hover  = "rgba(255,255,255,0.07)" if dark else "rgba(0,0,0,0.05)"
    press  = "rgba(255,255,255,0.11)" if dark else "rgba(0,0,0,0.08)"
    ghost  = "rgba(255,255,255,0.05)" if dark else "rgba(255,255,255,0.55)"
    on_acc = c["on_accent"]
    rs     = max(2, r - 6)          # small radius (buttons, inputs)
    rp     = min(8, max(2, r // 2))  # chips: must stay below half their height or Qt drops it

    return f"""
* {{
    font-family: {c['font']};
    font-size: {px(c, 13)};
    outline: none;
}}
QMainWindow, QWidget#outerBg, QWidget#glowFrame {{ background: transparent; }}
QWidget {{ color: {c['text']}; background: transparent; }}
QToolTip {{
    background: {rgba(c['glass_strong'], 245)};
    color: {c['text']};
    border: 1px solid {border};
    border-radius: {rs}px;
    padding: 6px 8px;
}}

/* ── title bar ── */
QLabel#appTitle {{
    font-size: {px(c, 15)}; font-weight: 700;
    letter-spacing: 0.4px; color: {c['text']};
}}
QLabel#mazeLinuxTag {{
    font-size: {px(c, 10)}; font-weight: 600; color: {c['text_muted']};
    background: {ghost}; border: 1px solid {border};
    border-radius: {rp}px; padding: 2px 8px;
}}
QPushButton#iconBtn, QPushButton#settingsBtn {{
    background: {ghost};
    border: {bw}px solid {border};
    border-radius: {min(15, r)}px;
    min-width: 30px; max-width: 30px; min-height: 30px; max-height: 30px;
    font-size: {px(c, 14)}; color: {c['text_muted']}; padding: 0 0 1px 0;
}}
QPushButton#iconBtn:hover, QPushButton#settingsBtn:hover {{
    background: {hover}; color: {c['text']};
}}
QPushButton#iconBtn[role="close"]:hover {{
    background: {rgba(red, 50)}; border-color: {rgba(red, 160)}; color: {_hex(red)};
}}
QPushButton#panicBtn {{
    background: transparent;
    border: {bw}px solid {rgba(red, 90)};
    border-radius: {min(15, r)}px;
    min-height: 30px; max-height: 30px; padding: 0 12px;
    font-size: {px(c, 11)}; font-weight: 700; letter-spacing: 0.6px;
    color: {_hex(red)};
}}
QPushButton#panicBtn:hover {{ background: {rgba(red, 30)}; border-color: {_hex(red)}; }}

/* ── hero / status ── */
QLabel#statusTitle {{
    font-size: {px(c, 26)}; font-weight: 700; letter-spacing: -0.2px;
    color: {c['text']};
}}
QLabel#statusTitle[state="on"]         {{ color: {_hex(c['status_ok'])}; }}
QLabel#statusTitle[state="off"]        {{ color: {c['text']}; }}
QLabel#statusTitle[state="error"]      {{ color: {_hex(c['status_bad'])}; }}
QLabel#statusTitle[state="connecting"] {{ color: {c['text_muted']}; }}
QLabel#statusSub {{ font-size: {px(c, 13)}; color: {c['text_muted']}; }}
QPushButton#statusIp {{
    background: transparent; border: none; padding: 0; min-height: 0;
    font-family: monospace; font-size: {px(c, 12)}; color: {c['text_muted']};
}}
QPushButton#statusIp:hover {{ color: {c['text']}; }}
QLabel#statusFacts {{ font-size: {px(c, 11)}; color: {c['text_dim']}; }}
QLabel#statusUptime {{ font-size: {px(c, 13)}; font-weight: 700; color: {c['text']}; }}
QLabel#statusSpeed {{ font-size: {px(c, 12)}; color: {c['text_muted']}; }}

QLabel#leakName {{ font-size: {px(c, 13)}; font-weight: 700; color: {c['text']}; }}
QLabel#leakMsg {{ font-size: {px(c, 12)}; color: {c['text_muted']}; }}
QLabel#leakDetail {{ font-size: {px(c, 11)}; color: {c['text_dim']}; }}

QLabel#emptyTitle {{ font-size: {px(c, 15)}; font-weight: 700; color: {c['text']}; }}
QLabel#emptyText {{ font-size: {px(c, 12)}; color: {c['text_muted']}; }}

/* ── section headers inside panels ── */
QLabel#sectionTitle {{
    font-size: {px(c, 11)}; font-weight: 700; letter-spacing: 1.4px;
    color: {c['text_muted']};
}}
QLabel#sectionHint {{ font-size: {px(c, 11)}; color: {c['text_dim']}; }}

/* ── layer rows ── */
QFrame#layerRow {{ background: transparent; border-radius: {rs}px; }}
QFrame#layerRow:hover {{ background: {hover}; }}
QFrame#layerDivider {{ background: {rgba(c['glass_border'], c['glass_border'][3] // 2 + 6)}; }}
QLabel#layerName {{ font-size: {px(c, 13.5)}; font-weight: 600; color: {c['text']}; }}
QLabel#layerDesc {{ font-size: {px(c, 11)}; color: {c['text_muted']}; }}
QLabel#statePill {{
    font-size: {px(c, 10)}; font-weight: 700; letter-spacing: 0.8px;
    color: {c['text_dim']}; background: transparent;
    border: 1px solid {border}; border-radius: {rp}px; padding: 2px 8px;
}}
QLabel#statePill[state="active"] {{
    color: {_hex(acc)}; background: transparent; border-color: {rgba(acc, 60)};
}}
QLabel#statePill[state="connecting"] {{
    color: {_hex(c['amber_rgb'])}; background: transparent;
    border-color: {rgba(c['amber_rgb'], 80)};
}}
QLabel#statePill[state="error"] {{
    color: {_hex(red)}; background: transparent; border-color: {rgba(red, 70)};
}}
QPushButton#gearBtn {{
    background: transparent; border: 1px solid transparent;
    border-radius: {min(13, r)}px; color: {c['text_dim']};
    font-size: {px(c, 14)}; padding: 0 0 1px 0;
    min-width: 26px; max-width: 26px; min-height: 26px; max-height: 26px;
}}
QPushButton#gearBtn:hover {{ background: {hover}; border-color: {border}; color: {c['text']}; }}

/* ── connect button ── */
QPushButton#connectBtn {{
    background: {_hex(acc)};
    border: none; border-radius: {r - 2 if r > 6 else r}px;
    color: {on_acc}; font-size: {px(c, 15)}; font-weight: 700;
    letter-spacing: 0.3px; min-height: 46px;
}}
QPushButton#connectBtn:hover {{ background: {rgba(acc, 225)}; }}
QPushButton#connectBtn:pressed {{ background: {rgba(acc, 195)}; }}
QPushButton#connectBtn:checked {{
    background: {ghost}; border: {bw}px solid {border}; color: {c['text']};
}}
QPushButton#connectBtn:checked:hover {{
    background: {rgba(red, 22)}; border-color: {rgba(red, 140)}; color: {_hex(red)};
}}
QPushButton#connectBtn:disabled {{
    background: {ghost}; border: {bw}px solid {border}; color: {c['text_muted']};
}}

QPushButton#reconnectBtn {{
    background: {ghost}; border: {bw}px solid {border};
    border-radius: {r - 2 if r > 6 else r}px; color: {c['text']};
    font-size: {px(c, 13)}; font-weight: 600; min-height: 46px; padding: 0 18px;
}}
QPushButton#reconnectBtn:hover {{ background: {hover}; }}
QPushButton#reconnectBtn:disabled {{ color: {c['text_dim']}; }}

/* ── tool buttons ── */
QPushButton#toolBtn {{
    background: {ghost};
    border: {bw}px solid {border};
    border-radius: {rs}px;
    color: {c['text']}; font-size: {px(c, 12)}; font-weight: 600;
    min-height: 38px; padding: 0 10px; text-align: center;
}}
QPushButton#toolBtn:hover {{ background: {hover}; }}
QPushButton#toolBtn:pressed {{ background: {press}; }}
QPushButton#toolBtn:disabled {{ color: {c['text_dim']}; background: transparent; }}
QPushButton#chipBtn {{
    background: transparent; border: {bw}px solid {border};
    border-radius: {rs}px; color: {c['text_muted']};
    font-size: {px(c, 11.5)}; font-weight: 600; min-height: 30px; padding: 0 10px;
}}
QPushButton#chipBtn:hover {{ background: {hover}; color: {c['text']}; }}
QPushButton#chipBtn:pressed {{ background: {press}; }}
QPushButton#chipBtn:disabled {{ color: {c['text_dim']}; border-color: transparent; }}
/* ── mode selector (Entropy layers | Mullvad VPN) ── */
QPushButton#modeBtn {{
    background: transparent; border: {bw}px solid transparent;
    border-radius: {rs}px; color: {c['text_muted']};
    font-size: {px(c, 12)}; font-weight: 600; min-height: 30px; padding: 0 12px;
}}
QPushButton#modeBtn:hover {{ color: {c['text']}; }}
QPushButton#modeBtn:checked {{
    background: {_hex(acc)}; border-color: {_hex(acc)}; color: {on_acc}; font-weight: 700;
}}
QPushButton#modeBtn:disabled, QPushButton#modeBtn[locked="true"] {{ color: {c['text_dim']}; }}
QPushButton#smallPrimaryBtn {{
    background: {rgba(acc, 245)}; color: {c['on_accent']};
    border: none; border-radius: 10px; padding: 0 16px;
    font-size: {px(c, 13)}; font-weight: 600;
}}
QPushButton#smallPrimaryBtn:hover {{ background: {rgba(acc, 225)}; }}
QPushButton#smallPrimaryBtn:pressed {{ background: {rgba(acc, 195)}; }}
QPushButton#ghostBtn {{
    background: transparent; border: 1px solid transparent;
    border-radius: {rs}px; color: {c['text_muted']};
    font-size: {px(c, 11)}; font-weight: 600; padding: 4px 9px;
}}
QPushButton#ghostBtn:hover {{ background: {hover}; border-color: {border}; color: {c['text']}; }}
QLabel#countBadge {{
    font-size: {px(c, 10)}; font-weight: 700; color: {c['text_muted']};
    background: {ghost}; border: 1px solid {border};
    border-radius: {rp}px; padding: 1px 7px;
}}
QLabel#logPreview {{ font-size: {px(c, 11)}; color: {c['text_dim']}; }}
QLabel#logDot {{ border-radius: 4px; background: {c['text_dim']}; }}
QLabel#logDot[level="ok"]   {{ background: {_hex(c['status_ok'])}; }}
QLabel#logDot[level="warn"] {{ background: #eab308; }}
QLabel#logDot[level="err"]  {{ background: {_hex(c['status_bad'])}; }}

/* ── log ── */
QTextEdit#log {{
    background: transparent; border: none;
    color: {c['log_fg']};
    font-family: 'JetBrains Mono','Fira Code','Cascadia Code','DejaVu Sans Mono',monospace;
    font-size: {px(c, 11)};
    padding: 0 2px;
    selection-background-color: {rgba(acc, 90)};
}}

/* ── settings ── */
QFrame#settingsCard {{
    background: {rgba(c['glass_strong'], c['glass_strong'][3])};
    border: {bw}px solid {border};
    border-radius: {r + 2}px;
}}
QLabel#panelTitle {{ font-size: {px(c, 18)}; font-weight: 700; color: {c['text']}; }}
QLabel#settingSection {{
    font-size: {px(c, 11)}; font-weight: 700; letter-spacing: 1.2px;
    color: {c['text_muted']}; padding-top: 8px;
}}
QLabel#settingLabel {{ font-size: {px(c, 12)}; color: {c['text_muted']}; }}
QLabel#settingValue {{ font-size: {px(c, 12)}; color: {c['text']}; font-weight: 600; }}
QLabel#settingHint {{ font-size: {px(c, 11)}; color: {c['text_dim'] if dark else c['text_muted']}; }}
QLabel#settingName {{ font-size: {px(c, 13)}; color: {c['text']}; }}
QFrame#settingGroup {{
    background: {ghost}; border: {bw}px solid {border}; border-radius: {rs}px;
}}
QFrame#settingLine {{ background: {border}; border: none; }}
QPushButton#menuRow {{ background: transparent; border: none; border-radius: {max(2, rs - 2)}px; }}
QPushButton#menuRow:hover, QPushButton#menuRow:focus {{ background: {hover}; }}
QPushButton#menuRow:pressed {{ background: {press}; }}
QPushButton#segmentBtn {{
    background: {ghost}; border: {bw}px solid {border}; border-radius: {rs}px;
    color: {c['text_muted']}; font-size: {px(c, 12)}; font-weight: 600; min-height: 32px;
}}
QPushButton#segmentBtn:hover {{ background: {hover}; color: {c['text']}; }}
QPushButton#segmentBtn:checked {{
    background: {_hex(acc)}; border-color: {_hex(acc)}; color: {on_acc};
}}
QFrame#settingNotice {{ background: {press}; border: none; border-top: 1px solid {border};
    border-bottom-left-radius: {r + 2}px; border-bottom-right-radius: {r + 2}px; }}
QLabel#ruleName {{ font-size: {px(c, 13)}; color: {c['text']}; font-weight: 600; }}
QLabel#formError {{ font-size: {px(c, 11)}; color: {c['text']}; font-weight: 700; }}
QFrame#formCard, QFrame#ruleRow {{
    background: {c['input_bg']};
    border: {bw}px solid {c['input_border']};
    border-radius: {rs}px;
}}
QPushButton#saveBtn {{
    background: {_hex(acc)};
    border: none; border-radius: {rs}px; color: {on_acc};
    font-size: {px(c, 13)}; font-weight: 700; min-height: 40px; padding: 0 22px;
}}
QPushButton#saveBtn:hover {{ background: {rgba(acc, 225)}; }}
QPushButton#closeBtn {{
    background: {ghost}; border: {bw}px solid {border};
    border-radius: {rs}px; color: {c['text']};
    font-size: {px(c, 12)}; min-height: 40px; padding: 0 16px;
}}
QPushButton#closeBtn:hover {{ background: {hover}; }}

/* ── inputs ── */
QSpinBox, QLineEdit, QPlainTextEdit, QTextEdit#bridgeLines, QTableWidget {{
    background: {c['input_bg']};
    border: {bw}px solid {c['input_border']};
    border-radius: {rs}px;
    color: {c['text']}; padding: 5px 10px; min-height: 22px;
    selection-background-color: {rgba(acc, 110)};
}}
QSpinBox:focus, QLineEdit:focus, QPlainTextEdit:focus, QTextEdit#bridgeLines:focus {{ border-color: {rgba(acc, 200)}; }}
QSpinBox::up-button, QSpinBox::down-button {{ background: transparent; border: none; width: 16px; }}
QHeaderView::section {{
    background: transparent; color: {c['text_muted']}; border: none;
    border-bottom: 1px solid {c['input_border']}; padding: 4px 6px;
    font-size: {px(c, 11)}; font-weight: 600;
}}
QTableWidget {{ gridline-color: {c['input_border']}; padding: 2px; }}

/* ── run an app through Tor ── */
QDialog#torifyDialog {{ background: {c['bg']}; }}
QListWidget#appList {{
    background: {c['input_bg']}; border: {bw}px solid {c['input_border']};
    border-radius: {rs}px; color: {c['text']}; padding: 4px; outline: none;
}}
QListWidget#appList::item {{ padding: 6px 8px; border-radius: {rs}px; }}
QListWidget#appList::item:hover {{ background: {hover}; }}
QListWidget#appList::item:selected {{ background: {rgba(acc, 55)}; color: {c['text']}; }}
QTreeWidget#locationTree {{ background: transparent; border: none; outline: none; }}
QTreeWidget#locationTree::item, QTreeWidget#locationTree::branch {{ background: transparent; }}
QListWidget#appList::indicator {{
    width: 14px; height: 14px; border-radius: 3px;
    border: 1px solid {c['text_muted']}; background: transparent;
}}
QListWidget#appList::indicator:checked {{ background: {_hex(acc)}; border-color: {_hex(acc)}; }}
QComboBox {{
    background: {c['input_bg']};
    border: {bw}px solid {c['input_border']};
    border-radius: {rs}px;
    color: {c['text']}; padding: 5px 10px; min-height: 22px; min-width: 110px;
}}
QComboBox:focus {{ border-color: {rgba(acc, 200)}; }}
QComboBox::drop-down {{ border: none; width: 28px; }}
QComboBox::down-arrow {{ image: url("{_ARROW}"); width: 14px; height: 14px; }}
QComboBox QAbstractItemView {{
    background: {rgba(c['glass_strong'], 250)};
    border: 1px solid {border}; border-radius: {rs}px;
    color: {c['text']}; padding: 4px;
    selection-background-color: {rgba(acc, 70)};
}}
QCheckBox {{ color: {c['text_muted']}; spacing: 8px; }}

/* ── scroll areas ── */
QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ── keyboard focus: drawn by us, in the control's own shape ── */
QPushButton:focus, QComboBox:focus, QLineEdit:focus, QSpinBox:focus {{
    border-color: {c['text_muted']};
}}

/* ── scrollbars ── */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px 1px; }}
QScrollBar::handle:vertical {{ background: {c['scrollbar']}; border-radius: 4px; min-height: 36px; }}
QScrollBar::handle:vertical:hover, QScrollBar::handle:vertical:pressed {{ background: rgba(255,255,255,0.32); }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ height: 0; background: none; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 1px 2px; }}
QScrollBar::handle:horizontal {{ background: {c['scrollbar']}; border-radius: 4px; min-width: 36px; }}
QScrollBar::handle:horizontal:hover, QScrollBar::handle:horizontal:pressed {{ background: rgba(255,255,255,0.32); }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ width: 0; background: none; }}

/* ── 4.7: profiles, guide, problems, search, history ── */
QPushButton#modeIconBtn {{
    background: transparent; border: {bw}px solid transparent;
    border-radius: {rs}px; min-height: 30px; padding: 0;
}}
QPushButton#modeIconBtn:hover {{ background: {hover}; border-color: {border}; }}
QMenu#profileMenu {{
    background: {rgba(c['glass_strong'], 250)};
    border: 1px solid {border}; border-radius: {rs + 2}px; padding: 6px;
}}
QPushButton#profileItem {{
    background: transparent; border: 1px solid transparent;
    border-radius: {rs}px; text-align: left;
}}
QPushButton#profileItem:hover {{ background: {hover}; border-color: {border}; }}
QPushButton#profileItem:checked {{ background: {rgba(acc, 26)}; border-color: {rgba(acc, 70)}; }}
QLabel#profileTitle {{ font-size: {px(c, 13)}; font-weight: 700; color: {c['text']}; }}
QLabel#profileText {{ font-size: {px(c, 11)}; color: {c['text_muted']}; }}
QPushButton#fixBtn {{
    background: {ghost}; border: 1px solid {border}; border-radius: {rs}px;
    color: {c['text']}; font-size: {px(c, 11)}; font-weight: 600;
    padding: 5px 12px; min-height: 18px;
}}
QPushButton#fixBtn:hover {{ background: {press}; border-color: {rgba(acc, 120)}; }}
QPushButton#fixBtn:disabled {{ color: {c['text_dim']}; }}
QLabel#onbTitle {{ font-size: {px(c, 20)}; font-weight: 700; color: {c['text']}; }}
QLabel#onbText {{ font-size: {px(c, 12)}; color: {c['text_muted']}; }}
QLabel#onbState {{ font-size: {px(c, 12)}; color: {c['text']}; }}
QPushButton#choiceCard {{
    background: {ghost}; border: 1px solid {border}; border-radius: {r}px;
    text-align: left; padding: 0;
}}
QPushButton#choiceCard:hover {{ background: {hover}; border-color: rgba(255,255,255,0.22); }}
QPushButton#choiceCard:checked {{ background: {rgba(acc, 22)}; border: 1px solid {rgba(acc, 170)}; }}
QLabel#choiceIcon {{ background: rgba(255,255,255,0.06); border-radius: 18px; }}
QLabel#choiceTitle {{ font-size: {px(c, 14)}; font-weight: 700; color: {c['text']}; }}
QLabel#choiceText {{ font-size: {px(c, 11)}; color: {c['text_muted']}; }}
QLabel#tipIcon {{
    background: rgba(255,255,255,0.06); border: 1px solid {border}; border-radius: 15px;
}}
QFrame#problemBanner {{
    background: rgba(18,10,10,0.97);
    border: 1px solid {rgba(red, 110)}; border-radius: {r}px;
}}
QLabel#problemTitle {{ font-size: {px(c, 13)}; font-weight: 700; color: {c['text']}; }}
QLabel#problemText {{ font-size: {px(c, 11)}; color: {c['text_muted']}; }}
QLineEdit#searchField {{
    border-radius: 16px; padding: 4px 10px; font-size: {px(c, 12)};
}}
QLabel[match="true"] {{ color: {c['text']}; font-weight: 700; text-decoration: underline; }}
QFrame#historyRow {{ background: {ghost}; border-radius: {rs}px; }}
QLabel#historyWhen {{ font-size: {px(c, 11)}; color: {c['text_dim']}; font-family: monospace; }}
QLabel#historyWhere {{ font-size: {px(c, 12)}; color: {c['text']}; }}
QLabel#historyDur {{ font-size: {px(c, 11)}; color: {c['text_muted']}; font-weight: 600; }}
"""
