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
