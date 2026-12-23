"""Descriptivos en R sin IA: tablas al estilo SPSS según el nivel de medida."""
import pytest

import AnalisisR as app
import analisisr_core as engine

pytestmark = pytest.mark.skipif(not engine.find_rscript(), reason="sin Rscript")


def test_cada_nivel_de_medida_tiene_sus_estadisticos_y_las_categoricas_sus_frecuencias(tmp_path):
    source = tmp_path / "original.csv"
    source.write_text("peso,categoría,nivel,grupo\n10,01,1,A\n14,01,2,A\n18,1,3,B\n,1,2,\n",
                      encoding="utf-8")
    profile = app.prepare_data({"data": str(source), "classes": {
        "peso": "continuous", "categoría": "nominal", "nivel": "ordinal"}}, tmp_path)
    answer = app.local_descriptives({"profile": profile, "variables": ["peso", "categoría", "nivel"],
                                     "group": "grupo"}, tmp_path)["answer"]
    assert "**Estadísticos descriptivos · variables de escala · Total**" in answer
    assert "| Media | 14,00 |" in answer and "| MAD normalizada (×1,4826) | 5,93 |" in answer
    # Los códigos de una nominal no se promedian; 01 y 1 siguen siendo categorías distintas.
    assert "**Estadísticos · variables nominales · Total**" in answer and "| 01 | 2 | 50,0 | 50,0 |" in answer
    assert "| Mediana | 2 |" in answer and "Porcentaje acumulado" in answer
    assert "**Frecuencias de nivel · Total**" in answer and "| Total | 4 | 100,0 |" in answer
    assert "variables de escala · grupo = A**" in answer and "variables de escala · grupo ausente**" in answer


def test_las_etiquetas_de_valores_se_guardan_se_recuperan_se_borran_y_salen_en_frecuencias(tmp_path):
    source = tmp_path / "escala.csv"
    source.write_text("acuerdo\n1\n2\n2\n4\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    etiquetas = {"acuerdo": {"1": "Nada", "2": "Poco", "3": "Bastante", "4": "Mucho"}}
    profile = app.prepare_data({"data": str(source), "classes": {"acuerdo": "ordinal"},
                                "value_labels": etiquetas}, folder)
    assert profile["value_labels"] == etiquetas
    meta = engine.load_metadata(source)
    assert meta["value_labels"] == etiquetas and meta["classes"] == {"acuerdo": "ordinal"}
    # Al reimportar sin tocar nada, las etiquetas vuelven solas desde los metadatos.
    assert app.prepare_data({"data": str(source)}, folder)["value_labels"] == etiquetas
    answer = app.local_descriptives({"profile": profile, "variables": ["acuerdo"]}, folder)["answer"]
    assert "| 2 · Poco | 2 | 50,0 | 50,0 | 75,0 |" in answer
    # La categoría 3 está etiquetada aunque nadie la eligió: aparece con frecuencia cero.
    assert "| 3 · Bastante | 0 | 0,0 | 0,0 | 75,0 |" in answer
    vacio = app.prepare_data({"data": str(source), "value_labels": {"acuerdo": {}}}, folder)
    assert vacio["value_labels"] == {} and engine.load_metadata(source)["value_labels"] == {}


def test_las_etiquetas_de_un_archivo_spss_se_respetan(tmp_path):
    """Valores {código: etiqueta} y etiqueta de la variable, también tras pasar la binaria a 0/1."""
    import json

    sav = tmp_path / "encuesta.sav"
    crear = tmp_path / "crear.R"
    crear.write_text(
        'if (!requireNamespace("haven", quietly = TRUE)) quit(status = 3)\n'
        'd <- data.frame(sexo = haven::labelled(c(1, 2, 2, 1), c(Hombre = 1, Mujer = 2), label = "Sexo"),\n'
        '  nivel = haven::labelled(c(1, 3, 2, 3), c(Bajo = 1, Medio = 2, Alto = 3), label = "Nivel educativo"))\n'
        f"haven::write_sav(d, {json.dumps(str(sav))})\n", encoding="utf-8")
    _, err, code = engine.run_process([engine.find_rscript(), str(crear)], timeout=120)
    if code == 3:
        pytest.skip("sin el paquete haven")
    assert code == 0, err
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(sav)}, folder)
    assert profile["value_labels"]["nivel"] == {"1": "Bajo", "2": "Medio", "3": "Alto"}
    assert profile["value_labels"]["sexo"] == {"0": "Hombre", "1": "Mujer"}
    assert profile["codebook"]["variable_labels"]["nivel"] == "Nivel educativo"
    # Las guardadas por el usuario mandan sobre las del archivo.
    propio = app.prepare_data({"data": str(sav), "value_labels": {"nivel": {"1": "Primaria"}}}, folder)
    assert propio["value_labels"]["nivel"] == {"1": "Primaria"}
    answer = app.local_descriptives({"profile": profile, "variables": ["nivel"]}, folder)["answer"]
    assert "**Frecuencias de nivel · Nivel educativo · Total**" in answer and "| 2 · Medio | 1 |" in answer


def test_los_valores_perdidos_por_variable_y_globales_cuentan_como_ausentes_en_todo(tmp_path):
    source = tmp_path / "encuesta.csv"
    source.write_text("edad,acuerdo\n30,1\n99,2\n45,9\n-9,3\n50.0,2\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"edad": "continuous", "acuerdo": "ordinal"},
                                "missing_values": {"edad": ["99"], "acuerdo": ["9.0"]},
                                "global_missing": ["-9"]}, folder)
    assert profile["missing_applied"] == {"edad": 2, "acuerdo": 1}
    assert (folder / "datos.csv").read_text(encoding="utf-8").splitlines()[1:4] == ["30,1", ",2", "45,"]
    meta = engine.load_metadata(source)
    assert meta["missing_values"] == {"edad": ["99"], "acuerdo": ["9.0"]} and meta["global_missing"] == ["-9"]
    # Al reimportar, los perdidos de los metadatos se aplican solos en todos los análisis.
    otra = app.prepare_data({"data": str(source)}, folder)
    assert otra["missing_applied"] == {"edad": 2, "acuerdo": 1}
    answer = app.local_descriptives({"profile": otra, "variables": ["edad", "acuerdo"]}, folder)["answer"]
    assert "| N válido | 3 |" in answer and "| Perdidos | 2 |" in answer and "| Media | 41,67 |" in answer
    # Una lista vacía los borra también de los metadatos.
    limpio = app.prepare_data({"data": str(source), "missing_values": {"edad": []}, "global_missing": []}, folder)
    assert limpio["missing_applied"] == {"acuerdo": 1} and engine.load_metadata(source)["global_missing"] == []
    with pytest.raises(ValueError, match="como máximo 5"):
        app.prepare_data({"data": str(source), "global_missing": ["1", "2", "3", "4", "5", "6"]}, folder)


def test_los_ausentes_que_reconoce_el_perfil_llegan_a_r_como_na(tmp_path):
    source = tmp_path / "guiones.csv"
    source.write_text("peso,grupo\n10.5,A\n-,B\nN/A,A\n12.5,null\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source)}, folder)
    assert (folder / "datos.csv").read_text(encoding="utf-8").splitlines()[1:] == ["10.5,A", ",B", ",A", "12.5,"]
    answer = app.local_descriptives({"profile": profile, "variables": ["peso"]}, folder)["answer"]
    # Con el guion, R leía la columna como texto y no había media.
    assert "| Media | 11,50 |" in answer and "| Perdidos | 2 |" in answer


def test_guardar_como_copia_los_cambios_en_csv_y_spss_sin_tocar_el_origen(tmp_path):
    source = tmp_path / "encuesta.csv"
    original = "nivel,peso,codigo\n1,10.5,01\n3,99,02\n2,12,01\n"
    source.write_text(original, encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"nivel": "ordinal"},
                                "value_labels": {"nivel": {"1": "Bajo", "2": "Medio", "3": "Alto"}},
                                "missing_values": {"peso": ["99"]}}, folder)
    csv_out = tmp_path / "salida" / "tratado.csv"
    r = app.export_data({"profile": profile, "destination": str(csv_out)}, folder)
    assert r["format"] == "CSV" and csv_out.read_bytes().startswith(b"\xef\xbb\xbf")
    assert csv_out.read_text(encoding="utf-8-sig").splitlines()[2] == "3,,02"
    with pytest.raises(ValueError, match="origen"):
        app.export_data({"profile": profile, "destination": str(source)}, folder)
    with pytest.raises(ValueError, match="temporal"):
        app.export_data({"profile": profile, "destination": str(app.temporary_root() / "x.csv")}, folder)
    sav = tmp_path / "tratado.sav"
    try:
        app.export_data({"profile": profile, "destination": str(sav)}, folder)
    except RuntimeError as exc:
        if "haven" in str(exc):
            pytest.skip("sin el paquete haven")
        raise
    otra = tmp_path / "op2"
    otra.mkdir()
    reabierto = app.prepare_data({"data": str(sav)}, otra)
    assert reabierto["value_labels"]["nivel"] == {"1": "Bajo", "2": "Medio", "3": "Alto"}
    assert reabierto["n_rows"] == 3 and next(c for c in reabierto["columns"] if c["column"] == "peso")["n_missing"] == 1
    assert source.read_text(encoding="utf-8") == original


class FalsoEndpoint:
    """Devuelve las respuestas en orden, como haría el modelo."""

    def __init__(self, *respuestas):
        self.respuestas, self.last_truncated = list(respuestas), False

    def chat(self, system, user):
        return self.respuestas.pop(0)


def test_la_ia_obtiene_todas_las_tablas_spss_en_un_solo_bloque(tmp_path):
    """Antes el modelo reescribía el cálculo, agotaba sus seis ejecuciones y dejaba sin tablas
    las ordinales y nominales."""
    source = tmp_path / "encuesta.csv"
    source.write_text("edad,salud,sexo,pais\n30.5,1,H,ES\n41.2,3,M,PT\n25.1,2,M,ES\n52.3,3,H,PT\n",
                      encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"salud": "ordinal", "sexo": "nominal"},
                                "value_labels": {"salud": {"1": "Mala", "2": "Regular", "3": "Buena"}}}, folder)
    plantilla = dict(app.TEMPLATES)["Descriptivos"]
    assert "descriptivos_spss()" in plantilla and "descriptivos_spss" in app.SYSTEM
    backend = FalsoEndpoint("```r\ndescriptivos_spss(c('edad', 'salud', 'sexo'), grupo = 'pais')\n```",
                            "Las tablas muestran una edad media de 37 años.")
    request = {"ask": plantilla, "plantilla": "Descriptivos", "profile": profile, "run_r": True,
               "share_output": True, "packages": [{"package": "stats", "installed": True}]}
    result = app.converse(request, folder, backend)
    salida = (folder / "salida_1.txt").read_text(encoding="utf-8")
    for titulo in ("Estadísticos descriptivos · variables de escala · Total",
                   "Estadísticos · variables ordinales · pais = ES",
                   "Estadísticos · variables nominales · pais = PT", "Frecuencias de salud · Total"):
        assert f"**{titulo}**" in salida, titulo
    assert "| 3 · Buena | 2 |" in salida
    assert len(result["scripts"]) == 1 and "### Resultados calculados" in result["answer"]


def test_la_ia_obtiene_las_correlaciones_por_pares_en_un_solo_bloque(tmp_path):
    """Antes el modelo juntaba a mano resultados de cor.test de distinta forma y agotaba sus ejecuciones."""
    import random

    random.seed(3)
    filas = ["x,y,nivel,sexo,pais"]
    for _ in range(60):
        x = random.gauss(0, 1)
        filas.append(f"{x:.3f},{0.6 * x + random.gauss(0, 1):.3f},{random.randint(1, 4)},{random.randint(0, 1)},"
                     f"{random.choice(['ES', 'PT', 'FR'])}")
    source = tmp_path / "corr.csv"
    source.write_text("\n".join(filas) + "\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"nivel": "ordinal", "pais": "nominal"}}, folder)
    assert "correlaciones_pares()" in dict(app.TEMPLATES)["Correlación"]
    backend = FalsoEndpoint("```r\ncorrelaciones_pares(c('x', 'y', 'nivel', 'sexo', 'pais'))\n```",
                            "La asociación entre x e y es moderada.")
    request = {"ask": dict(app.TEMPLATES)["Correlación"], "plantilla": "Correlación", "profile": profile,
               "run_r": True, "share_output": True, "packages": [{"package": "stats", "installed": True}]}
    result = app.converse(request, folder, backend)
    salida = (folder / "salida_1.txt").read_text(encoding="utf-8")
    assert "**Correlaciones por pares (casos completos de cada par)**" in salida and "**Matriz de correlaciones**" in salida
    assert "| x | sexo | Pearson (punto-biserial) |" in salida
    assert "| nivel | sexo | Kendall (tau-b) |" in salida
    assert "| x | pais | no calculada |" in salida and "| sexo | pais | V de Cramér |" in salida
    assert "10 pares posibles" in salida and len(result["scripts"]) == 1


@pytest.mark.parametrize("plantilla,llamada,titulos", [
    ("Regresión multinomial", "regresion_multinomial('y', c('x', 'g'), 'P')",
     ["**Coeficientes frente a la categoría de referencia (Wald, IC de exp(B) por Wald)**",
      "**Razón de verosimilitudes (modelos anidados con los mismos casos)**", "| Q frente a P | x |",
      "**Matriz de confusión (validación cruzada)**"]),
    ("Regresión ordinal", "regresion_ordinal('y', c('x', 'g'), c('P', 'Q', 'R'))",
     ["**Umbrales (no son efectos de predictores)**", "| P\|Q |",
      "**Odds proporcionales: efecto nominal por predictor (razón de verosimilitudes, como nominal_test)**",
      "Ranked probability score"]),
])
def test_las_regresiones_categoricas_se_calculan_en_un_solo_bloque(tmp_path, plantilla, llamada, titulos):
    """Antes el modelo leía mal los objetos de nnet y ordinal y agotaba sus ejecuciones."""
    import random

    paquete = "nnet" if "multinomial" in plantilla else "ordinal"
    if engine.run_process([engine.find_rscript(), "-e", f"quit(status = !requireNamespace('{paquete}'))"], 60)[2]:
        pytest.skip(f"sin el paquete {paquete}")
    random.seed(5)
    filas = ["y,x,g"]
    for _ in range(150):
        x = random.gauss(0, 1)
        filas.append(f"{'PQR'[min(2, max(0, int(x + random.gauss(1, 1))))]},{x:.3f},{random.choice('AB')}")
    source = tmp_path / "reg.csv"
    source.write_text("\n".join(filas) + "\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source)}, folder)
    assert dict(app.TEMPLATES)[plantilla].count("()") >= 1
    backend = FalsoEndpoint(f"```r\n{llamada}\n```", "Interpretación.")
    app.converse({"ask": "x", "plantilla": plantilla, "profile": profile, "run_r": True, "share_output": True,
                  "packages": [{"package": "stats", "installed": True}]}, folder, backend)
    salida = (folder / "salida_1.txt").read_text(encoding="utf-8")
    for titulo in titulos:
        assert titulo in salida, (titulo, salida[:3000])


def test_la_plantilla_con_funcion_se_calcula_en_r_antes_de_consultar_al_modelo(tmp_path):
    """Una consulta menos: el modelo recibe ya las tablas y solo las interpreta."""
    source = tmp_path / "datos.csv"
    source.write_text("edad,salud\n30.5,1\n41.2,3\n25.1,2\n52.3,3\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"salud": "ordinal"}}, folder)
    llamada = app.llamada_inicial("Descriptivos", {"variables": ["edad", "salud"], "grupo": []})
    assert llamada == 'descriptivos_spss(c("edad", "salud"), grupo = NULL)'

    class Uno(FalsoEndpoint):
        def __init__(self):
            super().__init__("La edad media es 37 años.")
            self.contextos = []

        def chat(self, system, user):
            self.contextos.append(user)
            return super().chat(system, user)

    backend = Uno()
    result = app.converse({"ask": "Descriptivos", "plantilla": "Descriptivos", "r_inicial": llamada, "profile": profile,
                           "run_r": True, "share_output": True, "packages": [{"package": "stats", "installed": True}]},
                          folder, backend)
    assert len(backend.contextos) == 1, "una sola consulta, ya con las tablas"
    assert "Estadísticos descriptivos · variables de escala · Total" in backend.contextos[0]
    assert result["answer"].startswith("La edad media es 37 años.")


def test_normalidad_se_calcula_entera_en_r_antes_del_modelo(tmp_path):
    """La plantilla repartía el análisis en cuatro consultas al modelo; ahora R primero y una consulta."""
    if engine.run_process([engine.find_rscript(), "-e", "quit(status = !requireNamespace('MVN'))"], 60)[2]:
        pytest.skip("sin el paquete MVN")
    import random

    random.seed(2)
    source = tmp_path / "n.csv"
    source.write_text("a,b\n" + "\n".join(f"{random.gauss(0, 1):.3f},{random.expovariate(1):.3f}" for _ in range(120)) + "\n",
                      encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source)}, folder)
    llamada = app.llamada_inicial("Normalidad", {"variables": ["a", "b"], "pruebas_multivariantes": ["Mardia (mardia)"],
                                                 "pruebas_univariantes": ["Shapiro-Wilk (SW)"]})
    backend = FalsoEndpoint("Interpretación.")
    app.converse({"ask": "x", "plantilla": "Normalidad", "r_inicial": llamada, "profile": profile, "run_r": True,
                  "share_output": True, "packages": [{"package": "stats", "installed": True}]}, folder, backend)
    salida = (folder / "salida_1.txt").read_text(encoding="utf-8")
    assert "| Mardia Skewness |" in salida and "| Mardia Kurtosis |" in salida
    assert "| Shapiro-Wilk | b |" in salida and "se rechaza la normalidad" in salida
    assert "Curtosis bruta (3 en la normal)" in salida and not backend.respuestas
    assert "Versión de R: R version 4." in salida, "la referencia a R necesita la versión real"


def test_un_sav_con_juego_de_caracteres_no_admitido_se_lee_forzandolo(tmp_path):
    """haven fallaba con «File has an unsupported character set» en archivos de SPSS antiguos."""
    import json
    import struct

    sav = tmp_path / "antiguo.sav"
    crear = tmp_path / "crear.R"
    crear.write_text("if (!requireNamespace('haven', quietly = TRUE)) quit(status = 3)\n"
                     "d <- data.frame(sexo = haven::labelled(c(1, 2, 1), c(Hombre = 1, Mujer = 2)), peso = c(10.5, 11, 12))\n"
                     f"haven::write_sav(d, {json.dumps(str(sav))})\n", encoding="utf-8")
    _, err, code = engine.run_process([engine.find_rscript(), str(crear)], timeout=120)
    if code == 3:
        pytest.skip("sin el paquete haven")
    assert code == 0, err
    # Página de códigos desconocida en el registro de información (tipo 7, subtipo 3).
    b = bytearray(sav.read_bytes())
    i = bytes(b).find(struct.pack("<iiii", 7, 3, 4, 8))
    assert i > 0
    struct.pack_into("<i", b, i + 16 + 7 * 4, 31337)
    sav.write_bytes(bytes(b))
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(sav)}, folder)
    # haven 2.6.1 ya lee esa página de códigos sin error; las versiones anteriores necesitan forzarla.
    assert profile["n_rows"] == 3 and profile.get("encoding_forced") in (None, "CP1252")
    assert profile["value_labels"]["sexo"] == {"0": "Hombre", "1": "Mujer"}


def test_el_diccionario_avisa_de_las_etiquetas_editadas_sin_exponerlas_en_esquema():
    """Las etiquetas puestas en la aplicación llegan al modelo; en esquema solo se dice que existen."""
    prof = {"n_rows": 4, "n_cols": 1, "id_columns": [], "value_labels": {"sexo": {"0": "Hombre", "1": "Mujer"}},
            "columns": [{"column": "sexo", "class": "binary", "n_distinct": 2, "pct_missing": 0.0}]}
    assert "vals={0=Hombre, 1=Mujer}" in engine.dictionary_text(prof, "stats")
    esquema = engine.dictionary_text(prof, "schema")
    assert "con etiquetas de valor" in esquema and "Hombre" not in esquema
    assert ".factor_rotulado" in app.SYSTEM


def test_la_diferencia_de_medias_muestra_los_grupos_con_sus_etiquetas(tmp_path):
    """sexo 0/1 con etiquetas Hombre/Mujer: las tablas nombran los grupos por la etiqueta, no por el código."""
    import random

    random.seed(4)
    source = tmp_path / "d.csv"
    source.write_text("sexo,salario\n" + "\n".join(f"{s},{random.gauss(1800 + 150 * s, 300):.0f}"
                                                  for s in [0, 1] * 30) + "\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"sexo": "binary"},
                                "value_labels": {"sexo": {"0": "Hombre", "1": "Mujer"}}}, folder)
    llamada = app.llamada_inicial("Diferencia entre medias", {"puntuación": ["salario"], "grupo": ["sexo"]})
    assert llamada == 'diferencia_medias("salario", "sexo")'
    ok, salida = engine.chat_run_r(llamada, profile, engine.find_rscript(), timeout=120)
    if not engine.find_rscript():
        pytest.skip("sin Rscript")
    assert ok, salida
    assert "| Hombre | 30 |" in salida and "| Mujer | 30 |" in salida
    assert "Grupo 1 = Hombre y grupo 2 = Mujer" in salida and "t de Welch" in salida


def test_las_etiquetas_de_variable_se_editan_se_guardan_y_se_borran(tmp_path):
    """La etiqueta escrita en Datos llega al perfil y al diccionario, se conserva al reabrir y "" la quita."""
    source = tmp_path / "d.csv"
    source.write_text("peso,edad\n70,30\n80,41\n", encoding="utf-8")
    original = source.read_bytes()

    def preparar(**extra):
        folder = tmp_path / f"op{len(list(tmp_path.glob('op*')))}"
        folder.mkdir()
        return app.prepare_data({"data": str(source), **extra}, folder)

    p = preparar(variable_labels={"peso": "Peso en kg", "edad": ""})
    assert p["codebook"]["variable_labels"] == {"peso": "Peso en kg"}
    assert "«Peso en kg»" in engine.dictionary_text(p)
    assert preparar()["codebook"]["variable_labels"] == {"peso": "Peso en kg"}, "se recupera de los metadatos"
    assert preparar(variable_labels={"peso": ""})["codebook"]["variable_labels"] == {}
    assert preparar()["codebook"]["variable_labels"] == {}, "el borrado también se guarda"
    assert source.read_bytes() == original


@pytest.mark.parametrize("plantilla, campos, esperado", [
    ("ANOVA", {"puntuación": ["y"], "grupo": ["g"]}, ["| Terapia larga − Control |", "ANOVA de Welch", "ω² (modelo clásico)"]),
    ("Antes y después", {"antes": ["pre"], "después": ["post"]}, ["Cambio (post − pre)", "Hodges–Lehmann", "Contraste de signos"]),
    ("Mediación", {"predictor": ["x"], "mediador": ["m"], "respuesta": ["r"]}, ["| indirecto ab |", "Modelo saturado (0 gl)"]),
    ("Moderación", {"predictor": ["x"], "moderador": ["g"], "respuesta": ["y"]}, ["Pendiente de x en cada nivel de g", "| Terapia breve |"]),
])
def test_anova_antes_despues_mediacion_y_moderacion_se_calculan_en_r(tmp_path, plantilla, campos, esperado):
    """Las cuatro plantillas que dependían del modelo para calcular ahora corren su función local primero."""
    if engine.run_process([engine.find_rscript(), "-e", "quit(status = !all(sapply(c('car', 'rstatix', 'emmeans', "
                           "'lavaan', 'lmtest', 'sandwich', 'effectsize'), requireNamespace, quietly = TRUE)))"], 60)[2]:
        pytest.skip("faltan paquetes de R")
    import random

    random.seed(3)
    filas = []
    for i in range(90):
        g = i % 3 + 1
        x = random.gauss(50, 10)
        m = 0.5 * x + random.gauss(0, 5)
        pre = random.gauss(20, 5)
        filas.append(f"{g},{x:.3f},{m:.3f},{0.3 * m + 0.1 * x + random.gauss(0, 5):.3f},"
                     f"{10 + 3 * g + random.gauss(0, 2 * g):.3f},{pre:.3f},{pre + random.gauss(2, 3):.3f}")
    source = tmp_path / "d.csv"
    source.write_text("g,x,m,r,y,pre,post\n" + "\n".join(filas) + "\n", encoding="utf-8")
    folder = tmp_path / "op"
    folder.mkdir()
    profile = app.prepare_data({"data": str(source), "classes": {"g": "nominal"},
                                "value_labels": {"g": {"1": "Control", "2": "Terapia breve", "3": "Terapia larga"}}}, folder)
    llamada = app.llamada_inicial(plantilla, campos)
    backend = FalsoEndpoint("Interpretación.")
    app.converse({"ask": "x", "plantilla": plantilla, "r_inicial": llamada, "profile": profile, "run_r": True,
                  "share_output": True, "packages": [{"package": "stats", "installed": True}]}, folder, backend)
    salida = (folder / "salida_1.txt").read_text(encoding="utf-8")
    assert "Error en " not in salida and not backend.respuestas, salida[-1500:]
    for texto in esperado:
        assert texto in salida, texto
    assert "| Variable | Variable |" not in salida and "| Variable | Elemento |" not in salida, "columna de nombres de fila sobrante"
