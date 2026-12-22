"""QSS stylesheets matching Sift's warm-neutral light and slate-teal dark palettes."""

from __future__ import annotations

LIGHT_PALETTE = {
    "bg": "#f6f5f1",
    "surface": "#ffffff",
    "subtle": "#eeece6",
    "border": "#dfdcd4",
    "border_strong": "#cbc6bb",
    "ink": "#1a1917",
    "ink_secondary": "#5e5b54",
    "ink_muted": "#848078",
    "accent": "#1d5b5e",
    "accent_hover": "#16484b",
    "accent_soft": "#e6f0f0",
    "accent_ink": "#ffffff",
    "danger": "#b42318",
    "danger_soft": "#feeceb",
}

DARK_PALETTE = {
    "bg": "#141517",
    "surface": "#1c1e22",
    "subtle": "#24272c",
    "border": "#2e3239",
    "border_strong": "#40454f",
    "ink": "#ecebe6",
    "ink_secondary": "#a8a69e",
    "ink_muted": "#787670",
    "accent": "#52a9ad",
    "accent_hover": "#67bcc0",
    "accent_soft": "#1a2d2f",
    "accent_ink": "#0f1617",
    "danger": "#f06a5e",
    "danger_soft": "#351c1a",
}


def build_stylesheet(theme: str = "light") -> str:
    p = DARK_PALETTE if theme == "dark" else LIGHT_PALETTE
    return f"""
    QMainWindow, QDialog, QWidget#root {{
        background-color: {p['bg']};
        color: {p['ink']};
        font-family: "Segoe UI", "Inter", system-ui, sans-serif;
        font-size: 13px;
    }}
    QLabel {{
        color: {p['ink']};
        background: transparent;
    }}
    QLabel#muted {{
        color: {p['ink_muted']};
        font-size: 12px;
    }}
    QLabel#secondary {{
        color: {p['ink_secondary']};
    }}
    QLabel#brandTitle {{
        font-size: 17px;
        font-weight: 700;
        color: {p['ink']};
    }}
    QLabel#brandMark {{
        background-color: {p['accent']};
        color: {p['accent_ink']};
        border-radius: 8px;
        font-weight: 700;
        font-size: 14px;
    }}
    QLabel#engineBadge {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 14px;
        padding: 4px 12px;
        color: {p['ink_secondary']};
        font-size: 12px;
        font-weight: 500;
    }}
    QLabel#sectionHeading {{
        font-size: 11px;
        font-weight: 700;
        color: {p['ink_secondary']};
        letter-spacing: 0.5px;
    }}
    QLabel#previewTitle {{
        font-size: 16px;
        font-weight: 700;
        color: {p['ink']};
    }}
    QLabel#catBadge {{
        background-color: {p['accent_soft']};
        color: {p['accent']};
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 10px;
        font-weight: 700;
    }}
    QLabel#pathLabel {{
        color: {p['ink_muted']};
        font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
        font-size: 11px;
    }}
    QFrame#card, QFrame#previewPane {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}
    QFrame#resultCard {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}
    QFrame#searchBar {{
        background-color: {p['surface']};
        border: 1px solid {p['border_strong']};
        border-radius: 12px;
    }}
    QFrame#descBox {{
        background-color: {p['subtle']};
        border-radius: 8px;
    }}
    QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox {{
        background-color: {p['surface']};
        border: 1px solid {p['border_strong']};
        border-radius: 8px;
        padding: 6px 10px;
        color: {p['ink']};
        selection-background-color: {p['accent_soft']};
    }}
    QLineEdit#searchInput {{
        border: none;
        background: transparent;
        font-size: 14px;
        padding: 8px 6px;
    }}
    QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {{
        border-color: {p['accent']};
    }}
    QPlainTextEdit#codePreview {{
        background-color: {p['bg']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        font-family: "JetBrains Mono", "Cascadia Mono", Consolas, monospace;
        font-size: 12px;
        padding: 8px;
    }}
    QComboBox {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 7px;
        padding: 5px 10px;
        color: {p['ink_secondary']};
        min-height: 20px;
    }}
    QComboBox::drop-down {{
        border: none;
        width: 20px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {p['surface']};
        border: 1px solid {p['border_strong']};
        color: {p['ink']};
        selection-background-color: {p['accent_soft']};
        selection-color: {p['ink']};
    }}
    QPushButton {{
        background-color: {p['surface']};
        border: 1px solid {p['border_strong']};
        border-radius: 8px;
        padding: 6px 13px;
        color: {p['ink']};
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p['subtle']};
    }}
    QPushButton:disabled {{
        color: {p['ink_muted']};
        border-color: {p['border']};
    }}
    QPushButton#primaryBtn {{
        background-color: {p['accent']};
        border: 1px solid {p['accent']};
        color: {p['accent_ink']};
        font-weight: 600;
    }}
    QPushButton#primaryBtn:hover {{
        background-color: {p['accent_hover']};
    }}
    QPushButton#dangerBtn {{
        color: {p['danger']};
        border-color: {p['border']};
        background-color: transparent;
    }}
    QPushButton#dangerBtn:hover {{
        background-color: {p['danger_soft']};
    }}
    QPushButton#chipBtn {{
        border-radius: 14px;
        padding: 4px 11px;
        font-size: 12px;
        color: {p['ink_secondary']};
        border: 1px solid {p['border']};
        background-color: {p['surface']};
    }}
    QPushButton#chipBtn:hover {{
        border-color: {p['accent']};
        color: {p['accent']};
        background-color: {p['accent_soft']};
    }}
    QPushButton#bucketBtn {{
        border: none;
        background-color: transparent;
        color: {p['ink_secondary']};
        border-radius: 7px;
        padding: 5px 11px;
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton#bucketBtn:checked {{
        background-color: {p['surface']};
        color: {p['ink']};
        border: 1px solid {p['border']};
    }}
    QFrame#bucketBar {{
        background-color: {p['subtle']};
        border-radius: 9px;
    }}
    QListWidget {{
        background-color: transparent;
        border: none;
        outline: none;
    }}
    QListWidget::item {{
        background-color: {p['surface']};
        border: 1px solid {p['border']};
        border-radius: 10px;
        margin-bottom: 6px;
        padding: 4px;
    }}
    QListWidget::item:selected {{
        border: 1.5px solid {p['accent']};
        background-color: {p['accent_soft']};
    }}
    QListWidget::item:hover {{
        border-color: {p['border_strong']};
    }}
    QProgressBar {{
        border: 1px solid {p['border']};
        border-radius: 5px;
        background-color: {p['subtle']};
        height: 8px;
        text-align: center;
        font-size: 10px;
        color: {p['ink_secondary']};
    }}
    QProgressBar::chunk {{
        background-color: {p['accent']};
        border-radius: 4px;
    }}
    QScrollArea, QScrollArea > QWidget > QWidget {{
        border: none;
        background: transparent;
    }}
    QScrollBar:vertical {{
        border: none;
        background: transparent;
        width: 8px;
        margin: 2px 0;
    }}
    QScrollBar::handle:vertical {{
        background: {p['border_strong']};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: transparent;
    }}
    QSplitter::handle {{
        background-color: transparent;
        width: 8px;
    }}
    QCheckBox, QRadioButton {{
        color: {p['ink']};
        spacing: 7px;
    }}
    QGroupBox {{
        border: 1px solid {p['border']};
        border-radius: 10px;
        margin-top: 12px;
        padding: 12px 12px 10px 12px;
        font-weight: 600;
        color: {p['ink']};
        background-color: {p['surface']};
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 12px;
        padding: 0 4px;
    }}
    """
