import httpx
import pytest

from radar import bdns


def conv(*codigos):
    return {"sectores": [{"codigo": c} for c in codigos]}


@pytest.mark.parametrize("cnae,codigos,esperado", [
    ("56", ["I"], True), ("5610", ["I"], True), ("56", ["56.1"], True), ("56", ["55"], False),
    ("56", ["C", "G"], False), ("81", ["O"], True), ("01", ["A"], True), ("56", [], True), ("", ["C"], True),
])
def test_encaja_sector_por_division_o_seccion(cnae, codigos, esperado):
    assert bdns._encaja_sector(conv(*codigos), cnae) is esperado


def test_reintenta_si_hay_demasiadas_peticiones(monkeypatch):
    estados = iter([429, 429, 200])

    class Cliente:
        def get(self, url, params):
            return httpx.Response(next(estados), json={"ok": 1}, request=httpx.Request("GET", url))
    monkeypatch.setattr(bdns, "http", Cliente)
    monkeypatch.setattr(bdns.time, "sleep", lambda s: None)
    assert bdns._get("prueba-429") == {"ok": 1}
