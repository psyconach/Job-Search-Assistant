"""Streamlit page of the panel; start it with ``python -m jobsearch.panel``."""

from __future__ import annotations

import streamlit as st

from jobsearch.config import get_settings
from jobsearch.core.models import PostingStatus
from jobsearch.panel.data import (
    FLAG_LABELS,
    MODALITY_LABELS,
    REASON_LABELS,
    PanelError,
    PanelRow,
    load_panel,
    record_decision,
    salary_text,
)

st.set_page_config(page_title="Ofertas por match", layout="wide")
settings = get_settings()


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f}%"


def _filters_text(row: PanelRow) -> str:
    if row.screening.keep:
        return "pasa"
    return ", ".join(REASON_LABELS.get(r, str(r)) for r in row.screening.reasons)


def _table(rows: list[PanelRow]) -> list[dict[str, object]]:
    return [
        {
            "Match": row.score,
            "Cargo": row.posting.title,
            "Empresa": row.posting.company,
            "Fuente": row.posting.source,
            "Modalidad": MODALITY_LABELS.get(row.posting.modality, ""),  # type: ignore[arg-type]
            "Ubicación": row.posting.location or "",
            "Sueldo": salary_text(row.posting),
            "Publicada": row.posting.published_at.date() if row.posting.published_at else None,
            "Filtros": _filters_text(row),
            "Marcas": ", ".join(FLAG_LABELS.get(f, str(f)) for f in row.screening.flags),
            "Enlace": str(row.posting.url),
        }
        for row in rows
    ]


def _decide(posting_id: int, status: PostingStatus, title: str) -> None:
    record_decision(settings.db_path, posting_id, status)
    label = "descartada" if status is PostingStatus.DISCARDED else "marcada como postulada"
    st.session_state["notice"] = f"«{title}» {label}."
    st.session_state["round"] = st.session_state.get("round", 0) + 1  # clears the selection
    st.rerun()


def _details(row: PanelRow) -> None:
    posting, details, screening = row.posting, row.details, row.screening
    st.subheader(f"{posting.title} · {posting.company}")
    st.link_button(f"Abrir la oferta en {posting.source}", str(posting.url))
    if row.score is None:
        st.info("Sin puntaje: el match no encontró nada que comparar con tu CV maestro.")
    else:
        match, skills, role = st.columns(3)
        match.metric("Match", _pct(row.score))
        skills.metric("Skills", _pct(details.get("skills_pct")))
        role.metric("Rol", _pct(details.get("role_pct")))
        variant = details.get("variant") or "—"
        st.markdown(f"**Variante de CV:** {variant}. {details.get('variant_reason') or ''}")
    stack = screening.stack_match
    st.markdown(
        "**Stack:** "
        + (f"{stack:.0f}% de las skills de la oferta están en tu CV" if stack is not None else "—")
    )
    matched = details.get("matched") or list(screening.matched_skills)
    missing = details.get("missing") or list(screening.missing_skills)
    st.markdown(f"**Calzan:** {', '.join(matched) or '—'}")
    st.markdown(f"**Faltan:** {', '.join(missing) or '—'}")
    st.markdown(f"**Filtros:** {_filters_text(row)}")
    if screening.flags:
        st.markdown("**Marcas:** " + ", ".join(FLAG_LABELS.get(f, str(f)) for f in screening.flags))
    discard, applied = st.columns(2)
    if discard.button("Descartar", key=f"discard-{posting.id}", width="stretch"):
        _decide(posting.id, PostingStatus.DISCARDED, posting.title)
    if applied.button("Postulé", key=f"applied-{posting.id}", type="primary", width="stretch"):
        _decide(posting.id, PostingStatus.APPLIED, posting.title)


st.title("Ofertas por match")
try:
    data = load_panel(settings.db_path, settings.config_path, settings.cv_master_path)
except PanelError as error:
    st.error(str(error))
    st.stop()

if notice := st.session_state.pop("notice", None):
    st.success(notice)

with st.sidebar:
    st.header("Vista")
    show_filtered = st.toggle("Incluir las que no pasan los filtros")
    show_unscored = st.toggle("Incluir las sin puntaje")
    st.caption(
        f"Abiertas: {len(data.rows)} · no pasan los filtros: {data.filtered_out} · "
        f"sin puntaje: {data.unscored} · ocultas (postuladas, descartadas, republicadas "
        f"o vencidas): {data.hidden}"
    )
    st.caption(
        "El % de match es el de la última corrida de `python -m jobsearch.core.matcher`; "
        "los filtros usan tu config.yaml actual."
    )

if not data.rows and not data.hidden:
    st.info("La base no tiene ofertas todavía. Tráelas con `python -m jobsearch.sources <fuente>`.")
    st.stop()
rows = data.visible(show_filtered=show_filtered, show_unscored=show_unscored)
if not rows:
    st.info(
        "No hay ofertas con esta vista: prueba incluir las que no pasan los filtros "
        "o las sin puntaje."
    )
    st.stop()

st.markdown(f"Mostrando **{len(rows)}** de {len(data.rows)} ofertas abiertas.")
event = st.dataframe(
    _table(rows),
    height=38 + 35 * min(len(rows), 25),  # up to 25 rows before scrolling
    column_config={
        "Match": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%.0f%%"),
        "Enlace": st.column_config.LinkColumn(display_text="Abrir"),
    },
    hide_index=True,
    on_select="rerun",
    selection_mode="single-row",
    width="stretch",
    key=f"postings-{st.session_state.get('round', 0)}",
)
selected = event.selection.rows
if selected:
    _details(rows[selected[0]])
else:
    st.caption("Selecciona una fila para ver el desglose y marcarla como descartada o postulada.")
