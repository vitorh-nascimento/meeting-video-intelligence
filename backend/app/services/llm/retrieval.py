"""
Seleção de contexto para o Chat Q&A em transcrições longas.

Quando a transcrição inteira cabe no orçamento de caracteres, ela é enviada completa.
Caso contrário, a transcrição é dividida em janelas sobrepostas de segmentos, pontuadas por
BM25 (tokens normalizados sem acento) contra a pergunta, com reforço para referências temporais
("no final", "no início", "01:35:00", "minuto 95"). As janelas mais relevantes preenchem o
orçamento e o restante é completado com janelas espaçadas uniformemente, garantindo cobertura
da reunião inteira (e não só do começo). O resultado volta em ordem cronológica com marcadores
"[...]" nos trechos omitidos.

100% determinístico e offline — sem embeddings nem dependências extras.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

DEFAULT_MAX_CONTEXT_CHARS = 120_000
WINDOW_SIZE = 8
WINDOW_STRIDE = 4
GAP_MARKER = "[...]"

STOP_WORDS = {
    # pt
    "a", "o", "as", "os", "um", "uma", "uns", "umas", "de", "da", "do", "das", "dos", "em", "no", "na",
    "nos", "nas", "por", "para", "pra", "com", "sem", "que", "qual", "quais", "quem", "onde", "quando",
    "como", "porque", "por", "se", "e", "ou", "mas", "foi", "foram", "ser", "sao", "era", "ter", "tem",
    "isso", "isto", "essa", "esse", "esta", "este", "aquilo", "ao", "aos", "sobre", "entre", "ja",
    "mais", "muito", "ele", "ela", "eles", "elas", "eu", "voce", "voces", "nos", "me", "lhe", "seu", "sua",
    "falou", "disse", "dito", "dita", "comentou", "mencionou", "mencionado", "reuniao", "video",
    # en
    "the", "and", "or", "of", "to", "in", "on", "for", "is", "was", "what", "who", "when", "where",
    "how", "why", "did", "does", "about", "said",
}

END_HINTS = {"final", "fim", "encerramento", "terminou", "termino", "conclusao", "ultimo", "ultima", "ultimos", "end"}
START_HINTS = {"inicio", "comeco", "abertura", "comecou", "primeiro", "primeira", "start", "beginning"}

_TS_RE = re.compile(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b")
_MINUTE_RE = re.compile(r"\bminutos?\s+(\d{1,3})\b")
_HOUR_RE = re.compile(r"\b(\d{1,2})\s*h\s*(\d{1,2})?\b")


def _fold(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def tokenize(text: str) -> List[str]:
    return [t for t in re.findall(r"[a-z0-9]+", _fold(text)) if len(t) >= 2 and t not in STOP_WORDS]


def _segment_start_seconds(seg: Dict[str, Any]) -> float:
    value = seg.get("start_seconds")
    if value is not None:
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    ts = str(seg.get("inicio", "")).replace(",", ".")
    parts = ts.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return 0.0
    total = 0.0
    for n in nums:
        total = total * 60 + n
    return total


def format_segment_line(seg: Dict[str, Any]) -> str:
    ts = str(seg.get("inicio", "00:00:00,000")).split(",")[0].split(".")[0]
    speaker = seg.get("speaker")
    txt = str(seg.get("texto", "")).strip()
    return f"[{ts}] {speaker}: {txt}" if speaker else f"[{ts}] {txt}"


def _question_time_targets(question: str) -> List[float]:
    """Extrai instantes (em segundos) citados explicitamente na pergunta."""
    folded = _fold(question)
    targets: List[float] = []
    for h_or_m, m_or_s, s in _TS_RE.findall(folded):
        if s:
            targets.append(int(h_or_m) * 3600 + int(m_or_s) * 60 + int(s))
        else:
            # "01:30" é ambíguo; em reuniões, HH:MM é a leitura mais comum para valores > 59 min
            targets.append(int(h_or_m) * 3600 + int(m_or_s) * 60)
            targets.append(int(h_or_m) * 60 + int(m_or_s))
    for minutes in _MINUTE_RE.findall(folded):
        targets.append(int(minutes) * 60)
    for hours, minutes in _HOUR_RE.findall(folded):
        targets.append(int(hours) * 3600 + int(minutes or 0) * 60)
    return targets


@dataclass
class _Window:
    start: int  # índice do primeiro segmento (inclusivo)
    end: int  # índice final (exclusivo)
    score: float = 0.0


@dataclass
class ContextSelection:
    text: str
    is_partial: bool
    total_segments: int
    selected_segments: int


def select_qa_context(
    question: str,
    segments: Sequence[Dict[str, Any]],
    *,
    max_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
) -> ContextSelection:
    usable = [s for s in segments if str(s.get("texto", "")).strip()]
    lines = [format_segment_line(s) for s in usable]
    full_len = sum(len(line) + 1 for line in lines)

    if full_len <= max_chars:
        return ContextSelection("\n".join(lines), False, len(usable), len(usable))

    windows = [
        _Window(i, min(i + WINDOW_SIZE, len(usable)))
        for i in range(0, max(len(usable) - WINDOW_SIZE, 0) + 1, WINDOW_STRIDE)
    ]
    if windows and windows[-1].end < len(usable):
        windows.append(_Window(max(len(usable) - WINDOW_SIZE, 0), len(usable)))

    _score_windows(question, usable, windows)

    ranked = sorted(
        (w for w in windows if w.score > 0), key=lambda w: (-w.score, w.start)
    )
    chosen: set[int] = set()
    used_chars = 0

    def try_add(window: _Window) -> bool:
        nonlocal used_chars
        new_idx = [i for i in range(window.start, window.end) if i not in chosen]
        cost = sum(len(lines[i]) + 1 for i in new_idx) + len(GAP_MARKER) + 1
        if used_chars + cost > max_chars:
            return False
        chosen.update(new_idx)
        used_chars += cost
        return True

    # Reserva ~25% do orçamento para cobertura uniforme quando há hits relevantes
    relevance_budget = int(max_chars * 0.75) if ranked else 0
    for window in ranked:
        if used_chars >= relevance_budget:
            break
        try_add(window)

    # Cobertura: janelas espaçadas uniformemente ao longo de toda a transcrição
    if windows:
        remaining = [w for w in windows if not all(i in chosen for i in range(w.start, w.end))]
        for window in _spread(remaining):
            if not try_add(window) and used_chars >= max_chars - 200:
                break

    ordered = sorted(chosen)
    out: List[str] = []
    prev: Optional[int] = None
    if ordered and ordered[0] > 0:
        out.append(GAP_MARKER)
    for idx in ordered:
        if prev is not None and idx != prev + 1:
            out.append(GAP_MARKER)
        out.append(lines[idx])
        prev = idx
    if ordered and ordered[-1] < len(lines) - 1:
        out.append(GAP_MARKER)

    return ContextSelection("\n".join(out), True, len(usable), len(ordered))


def _spread(windows: List[_Window]) -> List[_Window]:
    """Ordena janelas por bissecção (meio, quartis, oitavos...) para cobrir o todo cedo."""
    if not windows:
        return []
    order: List[int] = []
    seen: set[int] = set()
    n = len(windows)
    step = n
    while step >= 1:
        for k in range(0, n, step):
            idx = min(k + step // 2, n - 1)
            if idx not in seen:
                seen.add(idx)
                order.append(idx)
        if step == 1:
            break
        step //= 2
    for idx in range(n):
        if idx not in seen:
            order.append(idx)
    return [windows[i] for i in order]


def _score_windows(question: str, segments: Sequence[Dict[str, Any]], windows: List[_Window]) -> None:
    if not windows:
        return
    q_tokens = tokenize(question)
    q_terms = set(q_tokens)

    # BM25 sobre as janelas
    if q_terms:
        docs = [
            Counter(
                tok
                for i in range(w.start, w.end)
                for tok in tokenize(str(segments[i].get("texto", "")) + " " + str(segments[i].get("speaker") or ""))
            )
            for w in windows
        ]
        n_docs = len(docs)
        avg_len = sum(sum(d.values()) for d in docs) / n_docs or 1.0
        df = {t: sum(1 for d in docs if t in d) for t in q_terms}
        k1, b = 1.5, 0.75
        for w, d in zip(windows, docs):
            dl = sum(d.values()) or 1
            score = 0.0
            for t in q_terms:
                tf = d.get(t, 0)
                if not tf:
                    continue
                idf = math.log(1 + (n_docs - df[t] + 0.5) / (df[t] + 0.5))
                score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * dl / avg_len))
            w.score = score

    max_score = max((w.score for w in windows), default=0.0) or 1.0

    # Referências temporais explícitas ("01:35:00", "minuto 95") e relativas ("no final")
    targets = _question_time_targets(question)
    if targets:
        for w in windows:
            w_start = _segment_start_seconds(segments[w.start])
            w_end = _segment_start_seconds(segments[w.end - 1])
            for t in targets:
                if w_start - 90 <= t <= w_end + 90:
                    w.score += max_score * 2

    folded_terms = set(re.findall(r"[a-z]+", _fold(question)))
    n = len(windows)
    edge = max(1, n // 10)
    if folded_terms & END_HINTS:
        for w in windows[-edge:]:
            w.score += max_score * 1.5
    if folded_terms & START_HINTS:
        for w in windows[:edge]:
            w.score += max_score * 1.5
