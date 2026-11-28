"""
Plantillas Plotly del sistema de diseño Lumen Digital.

``LUMEN_LIGHT`` corresponde a la superficie "Papel" (dashboard, admin,
feedback) y ``LUMEN_DARK`` a la superficie "Sala" (por si un gráfico se
muestra dentro del visor). Incluye además las paletas semánticas
verificadas en la Fase D: clases, densidad ACR (categórica, no ordinal)
y categorías BI-RADS.
"""

from __future__ import annotations

import plotly.graph_objects as go

FONT_UI = "Public Sans, 'Segoe UI', sans-serif"
FONT_DISPLAY = "Fraunces, Georgia, serif"

# Acento teal de cada superficie (texto seguro sobre el fondo)
ACCENT_LIGHT = "#0B6B73"
ACCENT_DARK = "#4DD3C7"

# Clases: rellenos verificados (3:1 como elemento gráfico)
CLASS_COLORS = {
    "Normal": "#5F7A61",
    "Benigno": "#B7791F",
    "Maligno": "#B3372E",
}
CLASS_COLORS_SALA = {
    "Normal": "#7FB387",
    "Benigno": "#F2A33C",
    "Maligno": "#E5534B",
}

# Densidad ACR: paleta categórica (las categorías no son ordinales)
ACR_COLORS = {
    "ACR-a": "#0B6B73",
    "ACR-b": "#B7791F",
    "ACR-c": "#5E4B8B",
    "ACR-d": "#2A9D8F",
}
ACR_COLORS_SALA = {
    "ACR-a": "#4DD3C7",
    "ACR-b": "#F2A33C",
    "ACR-c": "#B39DDB",
    "ACR-d": "#66BB6A",
}

# BI-RADS 0-6
BIRADS_COLORS = {
    "BI-RADS 0": "#6B7686",
    "BI-RADS 1": "#54705A",
    "BI-RADS 2": "#2A9D8F",
    "BI-RADS 3": "#B7791F",
    "BI-RADS 4": "#9E2C26",
    "BI-RADS 5": "#8C2020",
    "BI-RADS 6": "#5E4B8B",
}

# Niveles de riesgo
RISK_COLORS = {
    "bajo": "#54705A",
    "moderado": "#8C5B14",
    "alto": "#B3372E",
    "muy alto": "#8C2020",
}


def _build_template(
    paper: str,
    plot: str,
    grid: str,
    ink: str,
    ink_2: str,
    colorway: list[str],
) -> go.layout.Template:
    template = go.layout.Template()
    template.layout = go.Layout(
        paper_bgcolor=paper,
        plot_bgcolor=plot,
        font=dict(family=FONT_UI, size=13, color=ink),
        title_font=dict(family=FONT_DISPLAY, size=16, color=ink),
        colorway=colorway,
        margin=dict(l=48, r=24, t=48, b=40),
        hoverlabel=dict(font=dict(family=FONT_UI, size=13)),
        legend=dict(font=dict(color=ink_2)),
        xaxis=dict(
            gridcolor=grid,
            zerolinecolor=grid,
            tickfont=dict(color=ink_2),
            title_font=dict(color=ink_2),
        ),
        yaxis=dict(
            gridcolor=grid,
            zerolinecolor=grid,
            tickfont=dict(color=ink_2),
            title_font=dict(color=ink_2),
        ),
    )
    return template


LUMEN_LIGHT = _build_template(
    paper="#FFFFFF",
    plot="#FFFFFF",
    grid="#E3DCCB",
    ink="#1C2430",
    ink_2="#4A5568",
    colorway=[
        "#5F7A61",  # Normal
        "#B7791F",  # Benigno
        "#B3372E",  # Maligno
        "#0B6B73",  # Acento teal
        "#5E4B8B",  # Violeta (ACR-c)
        "#2A9D8F",  # Verde (ACR-d)
    ],
)

LUMEN_DARK = _build_template(
    paper="#161C22",
    plot="#0A0D10",
    grid="#262E36",
    ink="#E8EDF2",
    ink_2="#93A3B3",
    colorway=[
        "#7FB387",  # Normal
        "#F2A33C",  # Benigno
        "#E5534B",  # Maligno
        "#4DD3C7",  # Acento teal
        "#B39DDB",  # Violeta (ACR-c)
        "#66BB6A",  # Verde (ACR-d)
    ],
)
