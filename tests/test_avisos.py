import json
from datetime import timedelta

import pytest

from radar import avisos, bdns, placsp
from radar.util import hoy


def dia(n):
    return (hoy() + timedelta(days=n)).isoformat()


CLIENTE = {"nombre": "Bar <Pepe>", "tipo": "autonomo", "comunidad": "madrid", "cpv": "55"}


def ayuda(codigo, estado, fin):
    return {"codigo_bdns": codigo, "titulo": f"Ayuda {codigo}", "organo": "Org", "enlace": "https://x/" + codigo,
            "plazo": {"estado": estado, "inicio": None, "fin": fin, "fin_estimado": False, "texto_plazo": "Un mes"}}


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    monkeypatch.setattr(avisos.time, "sleep", lambda s: None)


@pytest.fixture
def fuentes(monkeypatch):
    def buscar(dias_atras, **k):
        nuevas = [ayuda("N1", "abierta", dia(30)), ayuda("N2", "sin_fecha", None), ayuda("N3", "cerrada", dia(-1))]
        viejas = [ayuda("V1", "abierta", dia(5)), ayuda("V2", "abierta", dia(40))]
        r = nuevas if dias_atras == 7 else nuevas + viejas
        return {"revisadas": len(r), "fichas_no_leidas": 0, "resultados": r}

    def lic(**k):
        base = {"organo": "Ayto", "importe_sin_iva_eur": 12500.0, "enlace": "https://l"}
        return {"resultados": [
            {**base, "titulo": "L nueva", "fin_presentacion": dia(20), "actualizado": dia(-20), "publicado": dia(-1) + "T10:00"},
            {**base, "titulo": "L vence", "fin_presentacion": dia(3), "actualizado": dia(-20), "publicado": dia(-20) + "T10:00"},
            {**base, "titulo": "L lejana", "fin_presentacion": dia(30), "actualizado": dia(-20), "publicado": dia(-20) + "T10:00"}]}
    monkeypatch.setattr(bdns, "buscar_ayudas", buscar)
    monkeypatch.setattr(placsp, "buscar_licitaciones", lic)
    monkeypatch.setattr(avisos, "cargar_licitaciones", lambda f=None: None)


def test_clasifica_nuevas_y_que_vencen(fuentes):
    d = avisos.preparar({"clientes": [CLIENTE]})
    titulos = [[x["titulo"] for x in b] for _, b in d["clientes"][0]["bloques"]]
    assert titulos == [["Ayuda N1", "Ayuda N2"], ["Ayuda V1"], ["L nueva"], ["L vence"], ["Ayuda V2"], []]
    assert d["total"] == 5   # las que siguen abiertas no son novedad


def test_sin_cpv_no_busca_licitaciones(fuentes):
    d = avisos.preparar({"clientes": [{k: v for k, v in CLIENTE.items() if k != "cpv"}]})
    assert d["total"] == 3


def test_email_escapa_html_y_avisa_si_faltan_licitaciones(fuentes):
    d = avisos.preparar({"clientes": [CLIENTE]}, placsp_ok=False)
    h = avisos.a_html(d, "yo@example.com")
    assert "Bar &lt;Pepe&gt;" in h and avisos.SIN_LIC in h


def test_bajas_y_pruebas_terminadas_no_reciben():
    s = [{"email": "a@b.es", "clientes": [CLIENTE]},
         {"email": "c@b.es", "clientes": [CLIENTE], "activo": False},
         {"email": "d@b.es", "clientes": [CLIENTE], "hasta": dia(-1)},
         {"email": "e@b.es", "clientes": [CLIENTE], "hasta": dia(0)}]
    assert [x["email"] for x in avisos.leer_suscriptores(json.dumps(s))] == ["a@b.es", "e@b.es"]


def test_errores_no_muestran_el_contenido():
    with pytest.raises(ValueError) as e:
        avisos.leer_suscriptores('[{"email": "secreto@b.es",,}]')
    assert "secreto" not in str(e.value) and e.value.__cause__ is None


def test_respeta_limite_del_plan():
    with pytest.raises(ValueError):
        avisos.leer_suscriptores(json.dumps([{"email": "a@b.es", "clientes": [CLIENTE] * 6}]))


def _entorno(monkeypatch):
    s = [{"email": "uno@b.es", "clientes": [CLIENTE]}, {"email": "dos@b.es", "clientes": [CLIENTE]}]
    monkeypatch.setenv("RADAR_SUSCRIPTORES", json.dumps(s))
    monkeypatch.setenv("SMTP_USUARIO", "yo@b.es")
    monkeypatch.setenv("SMTP_CLAVE", "x")


def test_sin_enviar_no_envia_y_no_imprime_emails(fuentes, monkeypatch, capsys):
    _entorno(monkeypatch)
    monkeypatch.setattr(avisos, "enviar", lambda *a: pytest.fail("no debe enviar"))
    assert avisos.main([]) == 0
    assert "@b.es" not in capsys.readouterr().out


def test_un_fallo_no_detiene_a_los_demas(fuentes, monkeypatch, capsys):
    _entorno(monkeypatch)
    enviados = []

    def enviar(m, u, c):
        if m["To"] == "uno@b.es":
            raise OSError("uno@b.es rechazado")
        enviados.append(m["To"])
    monkeypatch.setattr(avisos, "enviar", enviar)
    assert avisos.main(["--enviar"]) == 1
    assert enviados == ["dos@b.es"]
    assert "@b.es" not in capsys.readouterr().out


def test_no_envia_si_la_bdns_falla(fuentes, monkeypatch):
    _entorno(monkeypatch)
    monkeypatch.setattr(bdns, "buscar_ayudas",
                        lambda **k: {"revisadas": 50, "fichas_no_leidas": 40, "resultados": []})
    monkeypatch.setattr(avisos, "enviar", lambda *a: pytest.fail("no debe enviar"))
    assert avisos.main(["--enviar"]) == 1


def test_licitaciones_atrasadas_cuentan_como_no_disponibles(tmp_path, monkeypatch):
    for dias, vale in ((1, True), (10, False)):
        indice = placsp._Indice()
        indice.desde = indice.hasta = indice.publicado = dia(-dias) + "T10:00"
        indice.exportar(tmp_path / "i.gz")
        monkeypatch.setattr(placsp, "INDICE", placsp._Indice())
        if vale:
            avisos.cargar_licitaciones(tmp_path / "i.gz")
        else:
            with pytest.raises(avisos.FuenteNoDisponible):
                avisos.cargar_licitaciones(tmp_path / "i.gz")


def test_prueba_de_correo_solo_va_a_la_cuenta_propia(fuentes, monkeypatch, capsys):
    _entorno(monkeypatch)
    enviados = []
    monkeypatch.setattr(avisos, "enviar", lambda m, u, c: enviados.append(m["To"]))
    assert avisos.main(["--a-mi"]) == 0
    assert enviados == ["yo@b.es"]
    assert "@b.es" not in capsys.readouterr().out


def test_clave_de_gmail_con_espacios_y_conexion_verificada(monkeypatch):
    visto = {}

    class Smtp:
        def __init__(self, servidor, puerto, timeout, context):
            visto["verifica"] = context.check_hostname

        def __enter__(self): return self
        def __exit__(self, *a): pass
        def login(self, u, c): visto["clave"] = c
        def send_message(self, m): visto["para"] = m["To"]
    monkeypatch.delenv("SMTP_SERVIDOR", raising=False)
    monkeypatch.setattr(avisos.smtplib, "SMTP_SSL", Smtp)
    m = avisos.crear_email("a@b.es", {"clientes": [], "total": 0}, "yo@b.es")
    avisos.enviar(m, "yo@b.es", "abcd efgh\u00a0ijkl mnop")
    assert visto == {"verifica": True, "clave": "abcdefghijklmnop", "para": "a@b.es"}


def test_reintenta_fichas_de_ayudas(monkeypatch):
    faltan = iter([12, 3, 0])
    monkeypatch.setattr(bdns, "buscar_ayudas",
                        lambda **k: {"revisadas": 50, "fichas_no_leidas": next(faltan), "resultados": []})
    assert avisos._buscar_ayudas()["fichas_no_leidas"] == 0


def test_ayudas_de_otro_sector_van_aparte_y_no_cuentan(monkeypatch):
    a = {**ayuda("X", "abierta", dia(30)), "sectores": ["Q EDUCACIÓN"]}
    monkeypatch.setattr(bdns, "buscar_ayudas", lambda **k: {"revisadas": 1, "fichas_no_leidas": 0, "resultados": [a]})
    d = avisos.preparar({"clientes": [{"tipo": "autonomo", "comunidad": "madrid", "cnae": "56"}]})
    bloques = dict(d["clientes"][0]["bloques"])
    assert [x["titulo"] for x in bloques[avisos.OTRAS]] == ["Ayuda X"] and d["total"] == 0
