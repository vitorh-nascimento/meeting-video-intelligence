"""
Base e utilitários compartilhados para provedores de LLM plugáveis:
- Prompts estruturados por template (Reunião Corporativa, Aula/Vídeo Técnico, Discovery/Cliente)
- Validação estrita com Pydantic v2 (StructuredAnalysis)
- Gerador determinístico de Ata / Relatório em Markdown pronto para Teams/Slack/Confluence/Jira
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from app.schemas import (
    ChatAnswerResponse,
    ChatCitation,
    DocumentMetadata,
    ExecutiveSummary,
    KeyKnowledge,
    StructuredAnalysis,
)
from app.services.llm.retrieval import DEFAULT_MAX_CONTEXT_CHARS, select_qa_context


TEMPLATE_GUIDANCE: Dict[str, str] = {
    "Reunião Corporativa": (
        "Foque fortemente em decisões aprovadas, pendências/bloqueios em aberto, donos (responsáveis), "
        "prazos explícitos ou implícitos, prioridades, riscos de negócio e alinhamentos entre áreas."
    ),
    "Aula/Vídeo Técnico": (
        "Foque fortemente em aprendizados técnicos, conceitos arquiteturais, boas práticas, "
        "ferramentas/tecnologias citadas, métricas/benchmarks e próximos passos práticos de estudo/implementação."
    ),
    "Discovery/Cliente": (
        "Foque fortemente em dores do cliente, requisitos funcionais e não-funcionais, restrições, "
        "dúvidas em aberto (pendências), compromissos assumidos, riscos de escopo e plano de ação de proposta/POC."
    ),
    "Sessão Legislativa / Política": (
        "Adote rigorosamente postura jornalística neutra, factual e apartidária (sem juízo de valor). "
        "Separe cada proposição votada (PL, PEC, MP, Requerimento, Moção) como um item em `decisoes` informando "
        "número do projeto, resultado oficial (Aprovado/Rejeitado/Adiado), placar ou unanimidade quando citados, "
        "e impacto prático para a população. "
        "Registre em `pendencias` as indicações de bairros, cobranças ao Executivo, pedidos de vista, projetos adiados "
        "e demandas em aberto indicando a secretaria/órgão responsável em `responsavel_ou_area`. "
        "Registre em `action_items` os encaminhamentos regimentais (envio à Prefeitura, comissões, prazos legais). "
        "Em `informacoes_chave.insights`, destaque os principais temas debatidos e argumentos favoráveis/contrários "
        "SEMPRE atribuídos explicitamente ao parlamentar ou autor que falou. "
        "Em `ata_markdown`, redija um Boletim Legislativo em formato de nota jornalística clara com: "
        "Manchete factual, Resumo da Sessão, O que foi votado (projetos e requerimentos), Principais demandas e indicações, "
        "e Encaminhamentos regimentais."
    ),
}


def build_analysis_prompt(
    *,
    transcript_text: str,
    title: str,
    template: str,
    categories: List[str],
    glossary: List[str],
    language: str,
    duration_seconds: int,
    duration_formatted: str,
    word_count: int,
    from_partials: bool = False,
) -> str:
    """
    Prompt de análise completa. O texto NÃO é truncado aqui: cabe ao provedor garantir que ele
    caiba na janela de contexto (via Map-Reduce em `BaseLLMProvider.analyze_transcript`).
    Com `from_partials=True`, a fonte são extrações parciais (JSON) de blocos consecutivos.
    """
    guidance = TEMPLATE_GUIDANCE.get(template, TEMPLATE_GUIDANCE["Reunião Corporativa"])
    cats_str = ", ".join(categories)
    glossary_str = ", ".join(glossary[:80]) if glossary else "N/A"

    if from_partials:
        source_intro = (
            "A gravação é longa e foi processada em blocos consecutivos. Abaixo estão as EXTRAÇÕES PARCIAIS "
            "de cada bloco, em ordem cronológica. Consolide-as em uma única análise da gravação INTEIRA:\n"
            "- Blocos vizinhos se sobrepõem levemente: remova duplicatas e unifique itens equivalentes.\n"
            "- Preserve TODAS as decisões, pendências e action items distintos de todos os blocos (do início ao fim).\n"
            "- Se um bloco posterior resolve ou altera algo de um bloco anterior, prevaleça a versão mais recente.\n"
            "- O resumo executivo e a ata devem cobrir a gravação completa, não apenas o primeiro bloco."
        )
        source_label = "EXTRAÇÕES PARCIAIS POR BLOCO (JSON)"
    else:
        source_intro = "Analise a transcrição abaixo."
        source_label = "TRANSCRIÇÃO"

    return f"""Você é um especialista sênior em Engenharia de Dados, Gestão de Projetos e Síntese Executiva.
{source_intro}
Perfil/template: "{template}".
Diretriz do perfil: {guidance}

Contexto conhecido:
- Título sugerido: {title}
- Idioma: {language}
- Duração estimada: {duration_formatted} ({duration_seconds}s)
- Contagem aproximada de palavras: {word_count}
- Categorias temáticas permitidas (escolha a mais aderente): [{cats_str}]
- Glossário técnico de referência: [{glossary_str}]

Retorne EXCLUSIVAMENTE um objeto JSON válido seguindo exatamente esta estrutura:
{{
  "metadados": {{
    "titulo": "Título claro e descritivo",
    "tipo_midia": "Reunião | Vídeo Técnico/Aula | Áudio/Podcast | Entrevista | Outro",
    "idioma": "{language}",
    "duracao_estimada_segundos": {duration_seconds},
    "duracao_formatada": "{duration_formatted}",
    "contagem_palavras": {word_count},
    "categoria_tematica": "Uma das categorias permitidas"
  }},
  "resumo_executivo": {{
    "resumo_curto": "Parágrafo executivo objetivo (3 a 5 frases) sintetizando o propósito e resultado principal.",
    "topicos_principais": ["Tópico 1", "Tópico 2", "Tópico 3"]
  }},
  "decisoes": [
    {{
      "decisao": "Descrição clara da decisão tomada",
      "contexto": "Por que essa decisão foi tomada",
      "impacto": "Impacto esperado em custo, prazo, arquitetura ou negócio",
      "participantes_envolvidos": ["Nome ou Área"]
    }}
  ],
  "pendencias": [
    {{
      "descricao": "Bloqueio, dúvida em aberto ou dependência pendente",
      "responsavel_ou_area": "Responsável ou área (ou 'A definir')",
      "impacto": "Alto | Médio | Baixo",
      "status": "Pendente"
    }}
  ],
  "action_items": [
    {{
      "tarefa": "Ação concreta a ser executada",
      "responsavel": "Pessoa ou equipe (ou 'A definir')",
      "prazo": "Data ou marco citado (ou 'A definir')",
      "prioridade": "Alta | Média | Baixa",
      "status": "Pendente"
    }}
  ],
  "informacoes_chave": {{
    "insights": ["Principais insights e conclusões"],
    "aprendizados_tecnicos": ["Conceitos, arquiteturas e boas práticas explicadas"],
    "metricas_citadas": ["Números, percentuais, valores, SLAs ou metas mencionados"],
    "riscos": ["Riscos levantados durante a conversa"],
    "ferramentas_tecnologias": ["Tecnologias, plataformas e ferramentas citadas"]
  }},
  "ata_markdown": "Versão completa da Ata/Relatório em Markdown bem formatado pronto para copiar e colar em e-mail, Teams, Slack, Jira ou Confluence."
}}

Regras:
- Responda em Português do Brasil (a menos que a transcrição seja integralmente em outro idioma e faça sentido manter termos técnicos).
- Nunca invente informações ausentes da transcrição; se uma lista não tiver ocorrências reais, retorne [].
- Retorne SOMENTE o JSON válido, sem texto fora do JSON.

{source_label}:
{transcript_text}
"""


PARTIAL_SCHEMA_HINT = """{
  "resumo_bloco": "Resumo objetivo deste trecho (2 a 4 frases)",
  "topicos": ["Tópico"],
  "decisoes": [{"decisao": "...", "contexto": "...", "impacto": "...", "participantes_envolvidos": []}],
  "pendencias": [{"descricao": "...", "responsavel_ou_area": "A definir", "impacto": "Médio", "status": "Pendente"}],
  "action_items": [{"tarefa": "...", "responsavel": "A definir", "prazo": "A definir", "prioridade": "Média", "status": "Pendente"}],
  "insights": [],
  "aprendizados_tecnicos": [],
  "metricas_citadas": [],
  "riscos": [],
  "ferramentas_tecnologias": []
}"""


def split_text_chunks(text: str, max_chars: int = 16_000, overlap: int = 600) -> List[str]:
    """Divide transcrições longas (>1h/2h) em blocos alinhados por quebra de linha/frase."""
    clean = (text or "").strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []

    chunks: List[str] = []
    start = 0
    n = len(clean)
    while start < n:
        end = min(n, start + max_chars)
        if end < n:
            split_pos = clean.rfind("\n", start + max_chars // 2, end)
            if split_pos == -1:
                split_pos = clean.rfind(". ", start + max_chars // 2, end)
            if split_pos != -1 and split_pos > start:
                end = split_pos + 1
        part = clean[start:end].strip()
        if part:
            chunks.append(part)
        if end >= n:
            break
        start = max(end - overlap, start + 1)
    return chunks


def build_chunk_prompt(
    *,
    chunk: str,
    index: int,
    total: int,
    title: str,
    template: str,
    glossary: List[str],
) -> str:
    guidance = TEMPLATE_GUIDANCE.get(template, TEMPLATE_GUIDANCE["Reunião Corporativa"])
    glossary_str = ", ".join(glossary[:80]) if glossary else "N/A"
    return f"""Analise o BLOCO {index} de {total} da transcrição "{title}" (template: {template}).
Diretriz do perfil: {guidance}
Glossário técnico de referência: [{glossary_str}]

Extraia APENAS o que aparece neste bloco. Nunca invente; listas sem ocorrências reais devem ser [].
Responda em Português do Brasil e retorne SOMENTE um JSON válido no formato:
{PARTIAL_SCHEMA_HINT}

BLOCO {index}/{total}:
{chunk}
"""


def build_merge_partials_prompt(*, partials: List[Dict[str, Any]], title: str) -> str:
    return f"""Abaixo estão extrações parciais (JSON) de blocos CONSECUTIVOS da gravação "{title}", em ordem cronológica.
Funda-as em UMA única extração no mesmo formato, cobrindo todos os blocos:
- Remova duplicatas (blocos vizinhos se sobrepõem levemente) e unifique itens equivalentes.
- Preserve todas as decisões, pendências, action items, métricas e riscos distintos.
- "resumo_bloco" deve resumir o conjunto inteiro (3 a 6 frases).
Retorne SOMENTE um JSON válido no formato:
{PARTIAL_SCHEMA_HINT}

EXTRAÇÕES PARCIAIS:
{json.dumps(partials, ensure_ascii=False)}
"""


def build_qa_prompt(
    *,
    question: str,
    segments: List[Dict[str, Any]],
    summary_short: str,
    max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
) -> str:
    context = select_qa_context(question, segments, max_chars=max_context_chars)
    transcript_with_ts = context.text

    partial_note = ""
    if context.is_partial:
        partial_note = (
            f"\nATENÇÃO: a transcrição é longa ({context.total_segments} segmentos). Abaixo estão "
            f"{context.selected_segments} segmentos selecionados por relevância para a pergunta e por cobertura "
            "de toda a duração, em ordem cronológica; '[...]' indica trechos omitidos. Se a resposta não estiver "
            "nos trechos fornecidos, diga que não a encontrou nos trechos analisados (em vez de afirmar que não foi mencionada).\n"
        )

    return f"""Você é um assistente de Q&A especializado em analisar transcrições de reuniões e vídeos técnicos.
Responda à pergunta do usuário baseando-se EXCLUSIVAMENTE na transcrição com timestamps fornecida.
Sempre cite os trechos e timestamps [HH:MM:SS] que fundamentam sua resposta. Se a informação não estiver na transcrição, diga claramente que não foi mencionada.
{partial_note}
Resumo do conteúdo: {summary_short}

Retorne EXCLUSIVAMENTE um JSON válido no formato:
{{
  "answer": "Resposta clara, direta e bem estruturada em português.",
  "citations": [
    {{"timestamp": "HH:MM:SS", "trecho": "Trecho relevante da transcrição"}}
  ]
}}

PERGUNTA DO USUÁRIO:
{question}

TRANSCRIÇÃO COM TIMESTAMPS:
{transcript_with_ts}
"""


def extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Extrai objeto JSON mesmo se envolto em cercas ```json ... ``` ou texto auxiliar."""
    cleaned = raw_text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start : end + 1]
        obj = json.loads(candidate)
        if isinstance(obj, dict):
            return obj
    raise ValueError("Não foi possível extrair um JSON válido da resposta da LLM.")


def render_ata_markdown(analysis: StructuredAnalysis) -> str:
    """Gera Ata / Relatório executivo em Markdown pronto para compartilhar."""
    m = analysis.metadados
    r = analysis.resumo_executivo
    k = analysis.informacoes_chave

    parts: List[str] = [
        f"# {m.titulo}",
        "",
        f"**Tipo:** {m.tipo_midia} | **Categoria:** {m.categoria_tematica} | **Duração:** {m.duracao_formatada} | **Palavras:** {m.contagem_palavras}",
        "",
        "## Resumo Executivo",
        r.resumo_curto or "_Sem resumo disponível._",
        "",
    ]

    if r.topicos_principais:
        parts.append("### Principais Tópicos Discutidos")
        for topic in r.topicos_principais:
            parts.append(f"- {topic}")
        parts.append("")

    if analysis.decisoes:
        parts.append("## Decisões Tomadas")
        for idx, d in enumerate(analysis.decisoes, start=1):
            who = f" _({', '.join(d.participantes_envolvidos)})_" if d.participantes_envolvidos else ""
            parts.append(f"{idx}. **{d.decisao}**{who}")
            if d.contexto:
                parts.append(f"   - Contexto: {d.contexto}")
            if d.impacto:
                parts.append(f"   - Impacto: {d.impacto}")
        parts.append("")

    if analysis.action_items:
        parts.append("## Action Items (Plano de Ação)")
        parts.append("| Tarefa | Responsável | Prazo | Prioridade | Status |")
        parts.append("|---|---|---|---|---|")
        for a in analysis.action_items:
            parts.append(f"| {a.tarefa} | {a.responsavel} | {a.prazo} | {a.prioridade} | {a.status} |")
        parts.append("")

    if analysis.pendencias:
        parts.append("## Pendências & Bloqueios em Aberto")
        for p in analysis.pendencias:
            parts.append(f"- **[{p.status}]** {p.descricao} — *Responsável/Área:* {p.responsavel_ou_area} (*Impacto:* {p.impacto})")
        parts.append("")

    has_knowledge = any(
        [k.insights, k.aprendizados_tecnicos, k.metricas_citadas, k.riscos, k.ferramentas_tecnologias]
    )
    if has_knowledge:
        parts.append("## Informações-Chave & Conhecimento")
        if k.insights:
            parts.append("### Insights")
            parts.extend([f"- {x}" for x in k.insights])
        if k.aprendizados_tecnicos:
            parts.append("### Aprendizados Técnicos")
            parts.extend([f"- {x}" for x in k.aprendizados_tecnicos])
        if k.metricas_citadas:
            parts.append("### Métricas & Números Citados")
            parts.extend([f"- {x}" for x in k.metricas_citadas])
        if k.riscos:
            parts.append("### Riscos Levantados")
            parts.extend([f"- {x}" for x in k.riscos])
        if k.ferramentas_tecnologias:
            parts.append("### Ferramentas & Tecnologias")
            parts.append(", ".join(f"`{t}`" for t in k.ferramentas_tecnologias))
        parts.append("")

    return "\n".join(parts).strip()


def validate_and_normalize_analysis(
    raw_obj: Dict[str, Any],
    *,
    title: str,
    language: str,
    duration_seconds: int,
    duration_formatted: str,
    word_count: int,
    default_media_type: str,
) -> StructuredAnalysis:
    """Valida o JSON retornado pela LLM contra Pydantic v2 e completa campos obrigatórios."""
    meta = dict(raw_obj.get("metadados") or {})
    meta.setdefault("titulo", title)
    meta.setdefault("tipo_midia", default_media_type)
    meta["idioma"] = meta.get("idioma") or language
    meta["duracao_estimada_segundos"] = int(meta.get("duracao_estimada_segundos") or duration_seconds)
    meta["duracao_formatada"] = meta.get("duracao_formatada") or duration_formatted
    meta["contagem_palavras"] = int(meta.get("contagem_palavras") or word_count)
    meta["categoria_tematica"] = meta.get("categoria_tematica") or "Geral / Outros"

    resumo = dict(raw_obj.get("resumo_executivo") or {})
    resumo.setdefault("resumo_curto", "")
    resumo.setdefault("topicos_principais", [])

    knowledge = dict(raw_obj.get("informacoes_chave") or {})

    normalized_payload = {
        "metadados": DocumentMetadata.model_validate(meta).model_dump(),
        "resumo_executivo": ExecutiveSummary.model_validate(resumo).model_dump(),
        "decisoes": raw_obj.get("decisoes") or [],
        "pendencias": raw_obj.get("pendencias") or [],
        "action_items": raw_obj.get("action_items") or [],
        "informacoes_chave": KeyKnowledge.model_validate(knowledge).model_dump(),
        "ata_markdown": str(raw_obj.get("ata_markdown") or "").strip(),
    }

    analysis = StructuredAnalysis.model_validate(normalized_payload)
    if len(analysis.ata_markdown) < 40:
        analysis.ata_markdown = render_ata_markdown(analysis)
    return analysis


class BaseLLMProvider(ABC):
    provider_name: str = "base"

    # Orçamentos de caracteres por provedor (sobrescritos nas subclasses conforme a janela de contexto).
    # Transcrições até `single_pass_max_chars` vão inteiras em uma chamada; acima disso, Map-Reduce.
    single_pass_max_chars: int = 180_000
    map_chunk_chars: int = 90_000
    map_chunk_overlap: int = 1_500
    # Limite máximo de rodadas de fusão intermediária (proteção contra loops)
    max_merge_rounds: int = 4

    def _complete_json(self, prompt: str) -> str:
        """Executa o prompt no modelo e retorna o texto bruto (esperado JSON)."""
        raise NotImplementedError

    def analyze_transcript(
        self,
        *,
        transcript_text: str,
        title: str,
        template: str,
        categories: List[str],
        glossary: List[str],
        language: str,
        duration_seconds: int,
        duration_formatted: str,
        word_count: int,
        default_media_type: str,
    ) -> StructuredAnalysis:
        common = dict(
            title=title,
            template=template,
            categories=categories,
            glossary=glossary,
            language=language,
            duration_seconds=duration_seconds,
            duration_formatted=duration_formatted,
            word_count=word_count,
        )

        if len(transcript_text) <= self.single_pass_max_chars:
            prompt = build_analysis_prompt(transcript_text=transcript_text, **common)
        else:
            partials = self._map_chunks(transcript_text, title=title, template=template, glossary=glossary)
            partials = self._reduce_partials(partials, title=title)
            consolidated = (
                f"CONSOLIDAÇÃO DE {len(partials)} EXTRAÇÃO(ÕES) DE UMA GRAVAÇÃO LONGA ({duration_formatted}):\n"
                + json.dumps(partials, ensure_ascii=False, indent=1)
            )
            prompt = build_analysis_prompt(transcript_text=consolidated, from_partials=True, **common)

        raw_text = self._complete_json(prompt)
        parsed = extract_json_object(raw_text)
        return validate_and_normalize_analysis(
            parsed,
            title=title,
            language=language,
            duration_seconds=duration_seconds,
            duration_formatted=duration_formatted,
            word_count=word_count,
            default_media_type=default_media_type,
        )

    def _map_chunks(
        self, transcript_text: str, *, title: str, template: str, glossary: List[str]
    ) -> List[Dict[str, Any]]:
        """Map: extração estruturada de cada bloco da transcrição (do início ao fim)."""
        chunks = split_text_chunks(
            transcript_text, max_chars=self.map_chunk_chars, overlap=self.map_chunk_overlap
        )
        partials: List[Dict[str, Any]] = []
        for idx, chunk in enumerate(chunks, start=1):
            prompt = build_chunk_prompt(
                chunk=chunk, index=idx, total=len(chunks), title=title, template=template, glossary=glossary
            )
            raw_part = self._complete_json(prompt)
            try:
                part = extract_json_object(raw_part)
            except Exception:
                part = {"resumo_bloco": raw_part[:1500]}
            part["bloco"] = f"{idx}/{len(chunks)}"
            partials.append(part)
        return partials

    def _reduce_partials(self, partials: List[Dict[str, Any]], *, title: str) -> List[Dict[str, Any]]:
        """
        Fusão hierárquica: se o JSON das extrações parciais não couber em uma chamada,
        funde grupos consecutivos até caber (necessário em gravações muito longas / janelas pequenas).
        """
        budget = int(self.single_pass_max_chars * 0.8)
        rounds = 0
        while len(partials) > 1 and len(json.dumps(partials, ensure_ascii=False)) > budget:
            if rounds >= self.max_merge_rounds:
                break
            rounds += 1
            groups: List[List[Dict[str, Any]]] = []
            current: List[Dict[str, Any]] = []
            current_len = 0
            for part in partials:
                size = len(json.dumps(part, ensure_ascii=False))
                if current and (current_len + size > budget or len(current) >= 8):
                    groups.append(current)
                    current, current_len = [], 0
                current.append(part)
                current_len += size
            if current:
                groups.append(current)
            if len(groups) == len(partials):
                # Cada extração sozinha já ocupa o orçamento: agrupa em pares para garantir progresso
                groups = [partials[i : i + 2] for i in range(0, len(partials), 2)]

            merged: List[Dict[str, Any]] = []
            for group in groups:
                if len(group) == 1:
                    merged.append(group[0])
                    continue
                raw = self._complete_json(build_merge_partials_prompt(partials=group, title=title))
                try:
                    obj = extract_json_object(raw)
                except Exception:
                    obj = {"resumo_bloco": " ".join(str(g.get("resumo_bloco", "")) for g in group)[:3000]}
                obj["bloco"] = f"{group[0].get('bloco', '?')} a {group[-1].get('bloco', '?')}"
                merged.append(obj)
            partials = merged
        return partials

    @abstractmethod
    def answer_question(
        self,
        *,
        question: str,
        segments: List[Dict[str, Any]],
        summary_short: str,
    ) -> ChatAnswerResponse:
        raise NotImplementedError

    def _parse_qa_json(self, raw_text: str) -> ChatAnswerResponse:
        try:
            obj = extract_json_object(raw_text)
            cits = [
                ChatCitation(
                    timestamp=str(c.get("timestamp", "00:00:00")),
                    trecho=str(c.get("trecho", "")),
                )
                for c in (obj.get("citations") or [])
                if isinstance(c, dict) and c.get("trecho")
            ]
            return ChatAnswerResponse(
                answer=str(obj.get("answer") or raw_text).strip(),
                citations=cits,
                provider=self.provider_name,
            )
        except Exception:
            return ChatAnswerResponse(
                answer=raw_text.strip(),
                citations=[],
                provider=self.provider_name,
            )
