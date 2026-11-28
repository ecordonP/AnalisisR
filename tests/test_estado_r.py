"""Los objetos de un bloque R correcto llegan al siguiente; los de uno fallido, no."""
import json

import pytest

import AnalisisR as app
import analisisr_core as engine

rs = engine.find_rscript()
pytestmark = pytest.mark.skipif(not rs, reason="sin Rscript")


def perfil(tmp_path):
    datos = tmp_path / "datos.csv"
    datos.write_text("x,y\n1,2\n2,4\n3,7\n", encoding="utf-8")
    return {"data_for_r": str(datos)}


def test_un_bloque_correcto_deja_sus_objetos_y_paquetes_al_siguiente(tmp_path):
    prof, estado = perfil(tmp_path), tmp_path / "estado_r.RData"
    ok, out = engine.chat_run_r("modelo <- lm(y ~ x, dat)\nlibrary(tools)\ncat('uno')", prof, rs,
                                temp_dir=tmp_path, state=estado)
    assert ok, out
    ok, out = engine.chat_run_r("cat(round(coef(modelo)[2], 2), exists('file_ext'))", prof, rs,
                                temp_dir=tmp_path, state=estado)
    assert ok and "2.5 TRUE" in out, out


def test_un_bloque_que_falla_no_deja_objetos(tmp_path):
    prof, estado = perfil(tmp_path), tmp_path / "estado_r.RData"
    ok, _ = engine.chat_run_r("a <- 1\nstop('fallo')", prof, rs, temp_dir=tmp_path, state=estado)
    assert not ok and not estado.exists()
    ok, out = engine.chat_run_r("cat(exists('a'))", prof, rs, temp_dir=tmp_path, state=estado)
    assert ok and "FALSE" in out, out


class Falso:
    """Endpoint simulado: devuelve las respuestas en orden."""

    def __init__(self, respuestas):
        self.respuestas, self.last_truncated = list(respuestas), False

    def chat(self, system, user):
        return self.respuestas.pop(0)


def test_el_script_conservado_acumula_los_bloques_correctos(tmp_path):
    fuente = tmp_path / "origen.csv"
    fuente.write_text("x,y\n1,2\n2,4\n3,7\n", encoding="utf-8")
    folder = tmp_path / "operacion"
    folder.mkdir()
    profile = app.prepare_data({"data": str(fuente)}, folder)
    request = {"ask": "pendiente", "profile": profile, "run_r": True, "share_output": True,
               "packages": [{"package": "stats", "installed": True}]}
    backend = Falso(["```r\nm <- lm(y ~ x, dat)\ncat('ajustado')\n```",
                     "```r\ncat(round(coef(m)[2], 2))\n```", "La pendiente es 2,5."])
    result = app.converse(request, folder, backend)
    assert result["answer"].startswith("La pendiente es 2,5."), result["answer"]
    final = (folder / "analisis_2.R").read_text(encoding="utf-8")
    assert "m <- lm(y ~ x, dat)" in final and "coef(m)" in final and "estado_r" not in final
    assert json.loads((folder / "salida_2.txt").read_text(encoding="utf-8").strip()) == 2.5
