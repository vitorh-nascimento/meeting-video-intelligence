"""Testes da seleção de contexto do Chat Q&A em transcrições longas (> 1h / > 2h)."""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.llm.base import build_qa_prompt
from app.services.llm.retrieval import GAP_MARKER, select_qa_context
from app.services.parser import format_timestamp_srt

FILLER = (
    "Seguimos revisando o andamento geral do projeto e os indicadores operacionais da semana, "
    "sem nenhuma novidade relevante para registrar neste ponto da conversa."
)


def _long_meeting(n_segments: int = 1500, special: dict[int, str] | None = None) -> list[dict]:
    """Gera uma reunião de ~2h30 (6s por segmento) com falas específicas em índices escolhidos."""
    special = special or {}
    segs = []
    for i in range(n_segments):
        start = i * 6.0
        segs.append(
            {
                "inicio": format_timestamp_srt(start),
                "fim": format_timestamp_srt(start + 6.0),
                "start_seconds": start,
                "speaker": "Ana" if i % 2 else "Carlos",
                "texto": special.get(i, f"{FILLER} (bloco {i})"),
            }
        )
    return segs


def test_short_transcript_is_sent_in_full():
    segs = _long_meeting(50)
    ctx = select_qa_context("qualquer coisa", segs, max_chars=120_000)
    assert not ctx.is_partial
    assert ctx.selected_segments == 50
    assert GAP_MARKER not in ctx.text
    assert "(bloco 49)" in ctx.text


def test_relevant_segment_near_the_end_is_included():
    """Regressão: antes, só os 450 primeiros segmentos eram enviados ao LLM."""
    needle = "Decidimos migrar o cluster Kafka para o Confluent Cloud até março, responsável Juliana."
    segs = _long_meeting(1500, {1420: needle})
    ctx = select_qa_context("O que foi decidido sobre o Kafka e o Confluent?", segs, max_chars=40_000)

    assert ctx.is_partial
    assert needle in ctx.text
    assert len(ctx.text) <= 40_000
    # Contexto vizinho também vem junto para o LLM entender a fala
    assert "(bloco 1419)" in ctx.text and "(bloco 1421)" in ctx.text


def test_accent_insensitive_matching():
    needle = "A migração do ERP SAP para o Lakehouse começa na próxima sprint."
    segs = _long_meeting(1500, {1300: needle})
    ctx = select_qa_context("quando comeca a migracao do sap?", segs, max_chars=30_000)
    assert needle in ctx.text


def test_end_of_meeting_question_includes_last_segments():
    segs = _long_meeting(1500)
    ctx = select_qa_context("O que foi combinado no final da reunião?", segs, max_chars=30_000)
    assert "(bloco 1499)" in ctx.text


def test_explicit_timestamp_question_includes_that_moment():
    segs = _long_meeting(1500)  # segmento 1000 começa em 6000s = 01:40:00
    ctx = select_qa_context("O que a Ana disse em 01:40:00?", segs, max_chars=30_000)
    assert "[01:40:00]" in ctx.text


def test_without_matches_context_still_covers_whole_meeting():
    segs = _long_meeting(1500)
    ctx = select_qa_context("xyzzy inexistente", segs, max_chars=30_000)
    selected = [int(line.split("(bloco ")[1].rstrip(")")) for line in ctx.text.splitlines() if "(bloco " in line]
    assert min(selected) < 150
    assert max(selected) > 1350
    # Ordem cronológica preservada
    assert selected == sorted(selected)


def test_build_qa_prompt_flags_partial_context():
    segs = _long_meeting(1500)
    prompt = build_qa_prompt(question="riscos?", segments=segs, summary_short="Resumo", max_context_chars=20_000)
    assert "trechos omitidos" in prompt
    short_prompt = build_qa_prompt(question="riscos?", segments=segs[:20], summary_short="Resumo")
    assert "trechos omitidos" not in short_prompt
