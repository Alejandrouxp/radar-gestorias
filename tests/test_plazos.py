from radar.plazos import calcular_vencimiento, contar_dias_habiles
from radar.bdns import _fecha_en_texto, _plazo_relativo
from datetime import date


def test_dias_habiles_salta_festivos_madrid():
    r = calcular_vencimiento("2026-12-01", 15, "dias_habiles", ["madrid"])
    assert r["fecha_fin"] == "2026-12-24"
    assert {s["fecha"] for s in r["festivos_saltados"]} == {"2026-12-07", "2026-12-08"}


def test_dias_habiles_sin_comunidad_no_salta_7_diciembre():
    r = calcular_vencimiento("2026-12-01", 15, "dias_habiles")
    assert r["fecha_fin"] == "2026-12-23"


def test_mes_fecha_a_fecha_y_fin_de_mes():
    # 31 de enero + 1 mes -> 28 feb (sábado) -> lunes 2 de marzo
    assert calcular_vencimiento("2026-01-31", 1, "meses")["fecha_fin"] == "2026-03-02"
    assert calcular_vencimiento("2026-12-01", 2, "meses", ["madrid"])["fecha_fin"] == "2027-02-01"


def test_naturales_ultimo_dia_inhabil():
    # 2026-12-15 + 10 naturales = 25 dic (festivo) -> 26 sáb -> 27 dom -> 28 lunes
    assert calcular_vencimiento("2026-12-15", 10, "dias_naturales")["fecha_fin"] == "2026-12-28"


def test_formato_fecha_espanol():
    assert calcular_vencimiento("01/12/2026", 15, "dias_habiles", ["madrid"])["fecha_fin"] == "2026-12-24"


def test_contar_dias_habiles_cataluna():
    assert contar_dias_habiles("2026-12-17", "2027-01-08", ["cataluna"])["dias_habiles"] == 13


def test_aviso_si_no_hay_calendario():
    r = calcular_vencimiento("2030-01-01", 5)
    assert r["avisos"]


def test_lectura_de_plazos_en_texto():
    assert _plazo_relativo("Quince días hábiles contados a partir del día siguiente") == (15, "dias_habiles")
    assert _plazo_relativo("Diez días (10) hábiles desde el día siguiente") == (10, "dias_habiles")
    assert _plazo_relativo("UN MES DESDE INICIO PLAZO") == (1, "meses")
    assert _plazo_relativo("20 días naturales") == (20, "dias_naturales")
    assert _fecha_en_texto("hasta el día 21 de diciembre de 2026") == date(2026, 12, 21)
    assert _fecha_en_texto("Finalizará el 23/12/2026") == date(2026, 12, 23)
