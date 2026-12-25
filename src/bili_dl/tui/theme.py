"""Four calibrated TUI themes: Dark, Gray, Light, and Transparent (true terminal default bg)."""

from __future__ import annotations

from textual.theme import Theme

BILI_DARK_THEME = Theme(
    name="bili-dark",
    primary="#56B6E8",
    secondary="#88B4E7",
    accent="#E87EA1",
    foreground="#ECEFF4",
    background="#111215",
    surface="#17191E",
    panel="#1F222A",
    boost="#292D38",
    success="#5CC983",
    warning="#E5B567",
    error="#E06C75",
    dark=True,
    variables={
        "border": "#56B6E8",
        "border-blurred": "#2C313E",
        "button-color-foreground": "#0E1116",
        "footer-background": "#111215",
        "footer-key-foreground": "#56B6E8",
        "footer-description-foreground": "#7F8696",
        "input-cursor-background": "#56B6E8",
        "input-cursor-foreground": "#111215",
        "input-selection-background": "#56B6E8 28%",
    },
)

BILI_GRAY_THEME = Theme(
    name="bili-gray",
    primary="#68BCEB",
    secondary="#90B9E8",
    accent="#E889A8",
    foreground="#EFF2F7",
    background="#23262E",
    surface="#2B2F39",
    panel="#343946",
    boost="#3F4554",
    success="#67D18C",
    warning="#E8BD70",
    error="#E57880",
    dark=True,
    variables={
        "border": "#68BCEB",
        "border-blurred": "#454C5C",
        "button-color-foreground": "#151820",
        "footer-background": "#23262E",
        "footer-key-foreground": "#68BCEB",
        "footer-description-foreground": "#98A0B2",
        "input-cursor-background": "#68BCEB",
        "input-cursor-foreground": "#23262E",
        "input-selection-background": "#68BCEB 28%",
    },
)

BILI_LIGHT_THEME = Theme(
    name="bili-light",
    primary="#0E7AA8",
    secondary="#2563EB",
    accent="#D0507B",
    foreground="#1C1F26",
    background="#F4F4F2",
    surface="#FFFFFF",
    panel="#EAECE8",
    boost="#DCE0DA",
    success="#1F8A4C",
    warning="#A86B00",
    error="#C83E4D",
    dark=False,
    variables={
        "border": "#0E7AA8",
        "border-blurred": "#D5D9D2",
        "button-color-foreground": "#FFFFFF",
        "footer-background": "#F4F4F2",
        "footer-key-foreground": "#0E7AA8",
        "footer-description-foreground": "#636B7A",
        "input-cursor-background": "#0E7AA8",
        "input-cursor-foreground": "#FFFFFF",
        "input-selection-background": "#0E7AA8 22%",
    },
)

BILI_TRANSPARENT_THEME = Theme(
    name="bili-transparent",
    primary="#56B6E8",
    secondary="#88B4E7",
    accent="#E87EA1",
    foreground="ansi_default",
    background="ansi_default",
    surface="ansi_default",
    panel="ansi_default",
    boost="ansi_default",
    success="#5CC983",
    warning="#E5B567",
    error="#E06C75",
    dark=True,
    ansi=True,
    variables={
        "ansi-background": "ansi_black",
        "ansi-foreground": "ansi_white",
        "border": "#56B6E8",
        "border-blurred": "ansi_bright_black",
        "button-color-foreground": "#0E1116",
        "footer-background": "ansi_default",
        "footer-key-foreground": "#56B6E8",
        "footer-description-foreground": "ansi_default",
        "input-cursor-background": "#56B6E8",
        "input-cursor-foreground": "#0E1116",
        "input-selection-background": "#56B6E8 30%",
    },
)

CUSTOM_THEMES: tuple[Theme, ...] = (
    BILI_DARK_THEME,
    BILI_GRAY_THEME,
    BILI_LIGHT_THEME,
    BILI_TRANSPARENT_THEME,
)

THEME_CYCLE: tuple[str, ...] = (
    "bili-dark",
    "bili-gray",
    "bili-light",
    "bili-transparent",
)

THEME_LABELS: dict[str, str] = {
    "bili-dark": "暗色",
    "bili-gray": "灰调",
    "bili-light": "亮色",
    "bili-transparent": "透明",
}
