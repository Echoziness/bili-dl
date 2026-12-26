"""Four calibrated TUI themes: Dark, Gray, Light, and Transparent (true terminal default bg)."""

from __future__ import annotations

from textual.theme import Theme


def _theme_variables(
    *,
    primary: str,
    border_blurred: str,
    button_fg: str,
    background: str,
    footer_desc_fg: str,
    cursor_fg: str,
    selection_bg: str,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Build consistent Textual theme variables (including native scrollbar tokens)."""
    variables = {
        "border": primary,
        "border-blurred": border_blurred,
        "button-color-foreground": button_fg,
        "footer-background": background,
        "footer-key-foreground": primary,
        "footer-description-foreground": footer_desc_fg,
        "input-cursor-background": primary,
        "input-cursor-foreground": cursor_fg,
        "input-selection-background": selection_bg,
        "scrollbar": border_blurred,
        "scrollbar-hover": primary,
        "scrollbar-active": primary,
        "scrollbar-background": background,
        "scrollbar-background-hover": background,
        "scrollbar-background-active": background,
        "scrollbar-corner-color": background,
    }
    if extra:
        variables.update(extra)
    return variables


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
    variables=_theme_variables(
        primary="#56B6E8",
        border_blurred="#2C313E",
        button_fg="#0E1116",
        background="#111215",
        footer_desc_fg="#7F8696",
        cursor_fg="#111215",
        selection_bg="#56B6E8 28%",
    ),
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
    variables=_theme_variables(
        primary="#68BCEB",
        border_blurred="#454C5C",
        button_fg="#151820",
        background="#23262E",
        footer_desc_fg="#98A0B2",
        cursor_fg="#23262E",
        selection_bg="#68BCEB 28%",
    ),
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
    variables=_theme_variables(
        primary="#0E7AA8",
        border_blurred="#D5D9D2",
        button_fg="#FFFFFF",
        background="#F4F4F2",
        footer_desc_fg="#636B7A",
        cursor_fg="#FFFFFF",
        selection_bg="#0E7AA8 22%",
    ),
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
    variables=_theme_variables(
        primary="#56B6E8",
        border_blurred="ansi_bright_black",
        button_fg="#0E1116",
        background="ansi_default",
        footer_desc_fg="ansi_default",
        cursor_fg="#0E1116",
        selection_bg="#56B6E8 30%",
        extra={"ansi-background": "ansi_black", "ansi-foreground": "ansi_white"},
    ),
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
