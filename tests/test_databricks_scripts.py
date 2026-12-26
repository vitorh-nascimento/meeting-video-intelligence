"""Os scripts do Databricks leem a saída da CLI em UTF-8, inclusive no Windows."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TEXTO = "Migração concluída — João"


def carregar(caminho: str):
    spec = importlib.util.spec_from_file_location(Path(caminho).stem, ROOT / caminho)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


@pytest.fixture
def cli_falsa(monkeypatch):
    """Troca a CLI por um processo que escreve bytes UTF-8, e simula um Windows em cp1252."""
    run_real = subprocess.run
    saida = json.dumps([{"titulo": TEXTO}], ensure_ascii=False)
    codigo = f"import sys; sys.stdout.buffer.write({saida!r}.encode('utf-8'))"

    def run(_cmd, **kwargs):
        if "encoding" not in kwargs:
            kwargs["encoding"] = "cp1252"
        return run_real([sys.executable, "-c", codigo], **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


def test_avaliacao_preserva_acentos(cli_falsa):
    modulo = carregar("databricks/eval/evaluate_poc.py")
    assert modulo.run_sql("perfil", "warehouse", "SELECT 1") == [{"titulo": TEXTO}]


def test_genie_preserva_acentos(cli_falsa):
    modulo = carregar("databricks/genie/create_genie_space.py")
    assert json.loads(modulo.run_cli(["qualquer"])) == [{"titulo": TEXTO}]
