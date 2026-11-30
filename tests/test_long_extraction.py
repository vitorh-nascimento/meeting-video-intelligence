"""Testes do Map-Reduce de extração para transcrições longas (> 180k chars / > 2h) em qualquer provedor."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.llm.base import BaseLLMProvider, build_analysis_prompt
from app.services.llm.openai_compat import OpenAICompatLLMProvider

FILLER = "Seguimos revisando indicadores operacionais da semana sem novidades relevantes para registrar.\n"

COMMON = dict(
    title="Comitê longo",
    template="Reunião Corporativa",
    categories=["Geral / Outros"],
    glossary=[],
    language="pt-BR",
    duration_seconds=4 * 3600,
    duration_formatted="04:00:00",
    word_count=60_000,
    default_media_type="Reunião",
)


class FakeProvider(BaseLLMProvider):
    """Simula um LLM: cada bloco devolve como decisão qualquer linha que comece com 'DECISAO:'."""

    provider_name = "fake"
    single_pass_max_chars = 50_000
    map_chunk_chars = 20_000
    map_chunk_overlap = 300

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def answer_question(self, **kwargs):  # não usado nestes testes
        raise NotImplementedError

    def _complete_json(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if prompt.startswith("Analise o BLOCO"):
            decisions = re.findall(r"^DECISAO: (.+)$", prompt, flags=re.M)
            return json.dumps({"resumo_bloco": "bloco", "decisoes": [{"decisao": d} for d in decisions]})
        if "EXTRAÇÕES PARCIAIS:" in prompt and "Funda-as" in prompt:
            source = prompt.split("EXTRAÇÕES PARCIAIS:\n", 1)[1]
            decisions = re.findall(r'"decisao": "([^"]+)"', source)
            return json.dumps({"resumo_bloco": "fusão", "decisoes": [{"decisao": d} for d in dict.fromkeys(decisions)]})
        # Prompt final de análise: devolve todas as decisões vistas na fonte
        source = prompt.rsplit(":\n", 1)[1]
        decisions = list(dict.fromkeys(re.findall(r'"decisao": "([^"]+)"', source) + re.findall(r"^DECISAO: (.+)$", source, flags=re.M)))
        return json.dumps(
            {
                "metadados": {"titulo": "Comitê longo"},
                "resumo_executivo": {"resumo_curto": "ok", "topicos_principais": []},
                "decisoes": [{"decisao": d} for d in decisions],
            }
        )


def _transcript(total_chars: int, decisions_at: dict[float, str]) -> str:
    lines: list[str] = []
    size = 0
    placed: set[float] = set()
    while size < total_chars:
        for frac, text in decisions_at.items():
            if frac not in placed and size >= frac * total_chars:
                lines.append(f"DECISAO: {text}\n")
                placed.add(frac)
        lines.append(FILLER)
        size += len(FILLER)
    return "".join(lines)


def test_short_transcript_uses_single_call():
    llm = FakeProvider()
    text = _transcript(10_000, {0.5: "Adotar Unity Catalog"})
    analysis = llm.analyze_transcript(transcript_text=text, **COMMON)
    assert len(llm.prompts) == 1
    assert [d.decisao for d in analysis.decisoes] == ["Adotar Unity Catalog"]


def test_decision_at_the_end_of_long_transcript_is_not_lost():
    """Regressão: antes, tudo após 180k chars era descartado nos provedores em nuvem."""
    llm = FakeProvider()
    text = _transcript(
        200_000,
        {0.05: "Migrar para Lakehouse", 0.5: "Contratar dois engenheiros", 0.97: "Aprovar orçamento 2027"},
    )
    analysis = llm.analyze_transcript(transcript_text=text, **COMMON)
    found = {d.decisao for d in analysis.decisoes}
    assert found == {"Migrar para Lakehouse", "Contratar dois engenheiros", "Aprovar orçamento 2027"}
    # Nenhum prompt passou do orçamento do provedor (com folga para o texto do próprio prompt)
    assert all(len(p) <= llm.single_pass_max_chars + 8_000 for p in llm.prompts)
    assert "EXTRAÇÕES PARCIAIS POR BLOCO" in llm.prompts[-1]


def test_many_partials_are_merged_hierarchically():
    llm = FakeProvider()
    llm.single_pass_max_chars = 800  # JSON das ~17 extrações parciais não cabe: força fusões intermediárias
    llm.map_chunk_chars = 2_500
    text = _transcript(40_000, {0.02: "Primeira decisão", 0.99: "Última decisão"})
    analysis = llm.analyze_transcript(transcript_text=text, **COMMON)
    assert any("Funda-as" in p for p in llm.prompts)
    found = {d.decisao for d in analysis.decisoes}
    assert {"Primeira decisão", "Última decisão"} <= found


def test_analysis_prompt_no_longer_truncates():
    big = "x" * 250_000 + "FIM_DA_TRANSCRICAO"
    prompt = build_analysis_prompt(transcript_text=big, **{k: v for k, v in COMMON.items() if k != "default_media_type"})
    assert "FIM_DA_TRANSCRICAO" in prompt


def test_provider_budgets():
    ollama = OpenAICompatLLMProvider.for_ollama()
    openai = OpenAICompatLLMProvider.for_openai(api_key="test-key")
    assert ollama.single_pass_max_chars == 20_000 and ollama.map_chunk_chars == 16_000
    assert openai.single_pass_max_chars > 180_000
