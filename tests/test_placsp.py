import io
import zipfile
from datetime import timedelta

import httpx
import pytest

from radar import placsp
from radar.util import hoy

CABECERA = '<feed xmlns="{a}" xmlns:cbc="{cbc}" xmlns:cac="{cac}" xmlns:ext="{ext}" xmlns:cbcext="{cbcext}">'.format(**placsp.NS)


def dia(n):
    return (hoy() + timedelta(days=n)).isoformat()


def entrada(id_, estado, fin, actualizado):
    return f"""<entry><id>{id_}</id><link href="https://l/{id_}"/><title>Título {id_}</title><updated>{actualizado}</updated>
    <ext:ContractFolderStatus><cbcext:ContractFolderStatusCode>{estado}</cbcext:ContractFolderStatusCode>
    <cac:TenderingProcess><cac:TenderSubmissionDeadlinePeriod><cbc:EndDate>{fin}</cbc:EndDate>
    </cac:TenderSubmissionDeadlinePeriod></cac:TenderingProcess></ext:ContractFolderStatus></entry>"""


def pagina(entradas, siguiente=None):
    enlace = f'<link href="{siguiente}" rel="next"/>' if siguiente else ""
    return f"{CABECERA}{enlace}<updated>{dia(0)}T20:00</updated>{''.join(entradas)}</feed>"


def escribir_zip(destino, *paginas):
    with zipfile.ZipFile(destino, "w") as z:
        for i, entradas in enumerate(paginas):
            z.writestr(f"p{i}.atom", pagina(entradas))


@pytest.fixture
def indice():
    return placsp._Indice()


def test_carga_dos_meses_y_se_queda_con_la_ultima_version(indice, monkeypatch, tmp_path):
    pedidos = []

    def descargar(mes, destino):
        pedidos.append(mes)
        if mes != hoy().replace(day=1):
            escribir_zip(destino, [entrada("A", "PUB", dia(9), dia(-40)), entrada("B", "PUB", dia(9), dia(-40))])
        else:   # dentro del mes, el orden de las páginas no está garantizado
            escribir_zip(destino, [entrada("B", "ANUL", dia(9), dia(-1)), entrada("C", "PUB", dia(5), dia(-2))],
                         [entrada("B", "PUB", dia(9), dia(-3)), entrada("D", "PUB", dia(-1), dia(-5))])
        return True
    monkeypatch.setattr(placsp, "descargar_mes", descargar)
    indice.cargar_meses()
    assert sorted(indice.datos) == ["A", "C"]          # B se anuló y D ya cerró
    assert (indice.desde, indice.hasta) == (dia(-40), dia(-1))
    assert max(pedidos) == hoy().replace(day=1) and min(pedidos).day == 1 and len(set(pedidos)) == 2

    indice.exportar(tmp_path / "i.json.gz")
    copia = placsp._Indice()
    copia.importar(tmp_path / "i.json.gz")
    assert copia.datos["A"]["publicado"] == copia.publicado == dia(0) + "T20:00"
    assert copia.datos == indice.datos and copia.hasta == indice.hasta


def test_descarga_reintenta_y_rechaza_ficheros_cortados(monkeypatch, tmp_path):
    escribir_zip(tmp_path / "bueno.zip", [entrada("A", "PUB", dia(9), dia(-1))])
    bueno = (tmp_path / "bueno.zip").read_bytes()
    respuestas = iter([(503, b""), (200, b"<html>mantenimiento</html>"), (200, bueno)])

    def responder(peticion):
        estado, cuerpo = next(respuestas)
        return httpx.Response(estado, content=cuerpo)
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(transport=httpx.MockTransport(responder)))
    monkeypatch.setattr(placsp.time, "sleep", lambda s: None)
    assert placsp.descargar_mes(hoy(), tmp_path / "z.zip")
    ids = []
    assert placsp.leer_mes(tmp_path / "z.zip", lambda d: ids.append(d["id"])) == (True, dia(-1), None)
    assert ids == ["A"]


def test_mes_anterior_cortado_se_completa_por_paginas(indice, monkeypatch):
    base = placsp.FEED.removesuffix(".atom")

    def zip_de(ficheros):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
            for nombre, texto in ficheros:
                z.writestr(nombre, texto)
        return b.getvalue()
    n = "feed_{}.atom".format
    actual = zip_de([("feed.atom", pagina([entrada("X", "PUB", dia(9), dia(-1))], base + "_20260110_200000.atom")),
                     (base.rsplit("/")[-1] + "_20260110_200000.atom",
                      pagina([entrada("Y", "PUB", dia(9), dia(-20))], base.rsplit("/")[-1] + "_20251230_200000.atom"))])
    previo = zip_de([("feed.atom", pagina([entrada("P", "PUB", dia(9), dia(-22))])),
                     (n("20251201_200000"), pagina([entrada("V", "PUB", dia(9), dia(-40))])),
                     (n("20251230_200000"), pagina([entrada("Q", "PUB", dia(9), dia(-23))])),
                     (n("20251230_200000_1"), pagina([entrada("R", "PUB", dia(9), dia(-24))] * 50))])
    previo = previo[:previo.rindex(b"PK\1\2", 0, previo.index(b"PK\1\2") + 4) - 20]   # corta el último fichero
    monkeypatch.setattr(placsp, "descargar_mes", lambda mes, destino: destino.write_bytes(
        actual if mes == hoy().replace(day=1) else previo))
    paginas = {base + "_20251230_200000.atom": ([entrada("Q", "PUB", dia(9), dia(-23))], base + "_20251230_200000_1.atom"),
               base + "_20251230_200000_1.atom": ([entrada("R", "PUB", dia(9), dia(-24)), entrada("V", "RES", dia(9), dia(-41))], None)}
    pedidas = []

    def responder(peticion):
        url = str(peticion.url)
        if url not in paginas:   # páginas pedidas por adelantado que no existen
            return httpx.Response(200, text="<html><title>Redireccionando...</title></html>")
        pedidas.append(url)
        return httpx.Response(200, text=pagina(*paginas[url]))
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(transport=httpx.MockTransport(responder)))
    indice.cargar_meses()
    assert sorted(indice.datos) == ["P", "Q", "R", "V", "X", "Y"]
    assert sorted(pedidas) == sorted(paginas) and indice._sin_huecos == dia(-1)


def test_mes_sin_publicar(monkeypatch, tmp_path):
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda p: respuesta)))
    monkeypatch.setattr(placsp.time, "sleep", lambda s: None)
    for respuesta in (httpx.Response(404), httpx.Response(200, text="<html>Redireccionando...</html>")):
        assert placsp.descargar_mes(hoy(), tmp_path / "z.zip") is False


def test_completar_llega_hasta_lo_ya_leido_y_prueba_el_otro_servidor(indice, monkeypatch):
    paginas = {placsp.FEED: pagina([entrada("N", "PUB", dia(9), dia(0))], placsp.SERVIDORES[0] + "/2"),
               placsp.SERVIDORES[0] + "/2": pagina([entrada("A", "ANUL", dia(9), dia(-1))], placsp.SERVIDORES[0] + "/3"),
               placsp.SERVIDORES[0] + "/3": pagina([entrada("V", "PUB", dia(9), dia(-6))], placsp.SERVIDORES[0] + "/4")}
    pedidas = []

    def responder(peticion):
        url = str(peticion.url)
        pedidas.append(url)
        if url == placsp.SERVIDORES[0] + "/2":
            raise httpx.ConnectTimeout("caído")
        return httpx.Response(200, text=paginas[url.replace(placsp.SERVIDORES[1], placsp.SERVIDORES[0])])
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(transport=httpx.MockTransport(responder)))
    monkeypatch.setattr(placsp.time, "sleep", lambda s: None)
    indice._sin_huecos = dia(-5)
    indice.completar()
    assert sorted(indice.datos) == ["A", "N", "V"] and indice._sin_huecos == dia(0)
    assert placsp.SERVIDORES[1] + "/2" in pedidas and not any(u.endswith("/4") for u in pedidas)


def test_una_pagina_html_no_pasa_por_final_del_feed(indice, monkeypatch):
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(
        transport=httpx.MockTransport(lambda p: httpx.Response(200, text="<html><title>Redireccionando...</title></html>"))))
    monkeypatch.setattr(placsp.time, "sleep", lambda s: None)
    with pytest.raises(OSError):
        indice.cargar(5)


def test_la_web_usa_el_indice_publicado_y_solo_si_es_mas_nuevo(indice, monkeypatch, tmp_path):
    def publicar(comprobado, *ids):
        i = placsp._Indice()
        i._guardar([{"id": x, "actualizado": dia(-1), "publicado": dia(0), "fin_presentacion": dia(5), "_estado": "PUB"} for x in ids])
        i.comprobado, i._sin_huecos = comprobado, i.hasta
        i.exportar(tmp_path / "i.gz")
    monkeypatch.setattr(placsp, "http", lambda: httpx.Client(transport=httpx.MockTransport(
        lambda p: httpx.Response(200, content=(tmp_path / "i.gz").read_bytes()))))
    publicar(dia(0), "A", "B")
    indice.importar_publicado()
    assert sorted(indice.datos) == ["A", "B"] and indice.al_dia()
    publicar(dia(-5), "A")
    indice.importar_publicado()
    assert sorted(indice.datos) == ["A", "B"]


def test_actualizar_solo_lee_lo_nuevo_si_ya_hay_indice(indice, monkeypatch):
    indice._sin_huecos = dia(-1)
    monkeypatch.setattr(indice, "cargar_meses", lambda: pytest.fail("no debe cargar los meses"))
    monkeypatch.setattr(indice, "_paginas", lambda url: iter([([
        {"id": "N", "actualizado": dia(0), "publicado": dia(0), "fin_presentacion": dia(5), "_estado": "PUB"},
        {"id": "V", "actualizado": dia(-2), "publicado": dia(-9), "fin_presentacion": None, "_estado": "RES"}], "x")]))
    indice.actualizar()
    assert list(indice.datos) == ["N"] and indice.comprobado == dia(0)
