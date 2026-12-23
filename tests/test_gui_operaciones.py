"""Navegación estable y resultados de conexión en la pestaña de endpoints."""
import json
import os
from pathlib import Path

import pytest

import AnalisisR as app

# Ruta real de Rscript antes de cualquier parche: la ventana se prueba con y sin R.
RSCRIPT = app.engine.find_rscript()

def enviado(window):
    """Consulta que ha recibido el endpoint en la última operación."""
    carpeta = window.folder / f"operacion_{window.job:03d}"
    return json.loads((carpeta / "request.json").read_text(encoding="utf-8"))["ask"]


def cerrar(window, answer="Resultado"):
    """Cierra la operación en curso para poder lanzar la siguiente."""
    app.write_json(window.folder / f"operacion_{window.job:03d}" / "result.json", {"answer": answer})
    window.proc.done.emit(0)



@pytest.fixture
def window(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    import analisisr_ui as ui
    import analisisr_session as sessions

    qt = ui.QApplication.instance() or ui.QApplication([])
    qt.setStyle("Fusion")
    qt.setStyleSheet(ui.QSS)
    monkeypatch.setattr(app.secrets, "load", lambda: {})
    monkeypatch.setattr(app.engine, "find_rscript", lambda: RSCRIPT or "Rscript")
    monkeypatch.setattr(app.secrets, "config_dir", lambda: tmp_path / "config")
    monkeypatch.setattr(ui.Proc, "start", lambda *args, **kwargs: None)
    mkdtemp = sessions.tempfile.mkdtemp

    def local_temp(*args, **kwargs):
        kwargs.setdefault("dir", tmp_path)
        return mkdtemp(*args, **kwargs)

    monkeypatch.setattr(sessions.tempfile, "mkdtemp", local_temp)
    monkeypatch.setattr(sessions, "temporary_root", lambda: tmp_path)
    view = app.create_window()
    view.show()
    qt.processEvents()
    yield view
    view.close()
    qt.processEvents()


def test_zoom_de_salida_conserva_el_tamano_al_redibujar(window):
    import analisisr_ui as ui

    window.tabs.setCurrentWidget(window.chat_page)
    buttons = {button.text(): button for button in window.chat_page.findChildren(ui.QPushButton)}
    document = window.chat.document()
    assert document.defaultFont().pointSizeF() == 11
    window.answered("Prueba", {"answer": "Resultado inicial"})
    result_block = document.find("Resultado inicial").block()
    initial_height = document.documentLayout().blockBoundingRect(result_block).height()
    buttons["A+"].click()
    assert document.defaultFont().pointSizeF() == 12
    assert document.documentLayout().blockBoundingRect(result_block).height() > initial_height
    window.answered("Continuación", {"answer": "Resultado nuevo"})
    assert document.defaultFont().pointSizeF() == 12
    buttons["A−"].click()
    assert document.defaultFont().pointSizeF() == 11


@pytest.mark.parametrize("tab,action", [(1, "profile"), (2, "probe"), (3, "chat")])
def test_operacion_no_cambia_pestana_y_permite_navegar(window, tab, action, monkeypatch):
    window.tabs.setCurrentIndex(tab)
    result = {"kind": "local", "host": "http://localhost:8090", "model_alias": "test-model"}
    monkeypatch.setattr(window, "data_request", lambda: {})
    request = window.endpoint()
    window.start(action, request, window.show_probe)
    assert window.proc is not None
    assert window.tabs.currentIndex() == tab
    assert all(window.tabs.isTabEnabled(index) for index in range(4))
    assert not window.tabs.widget(1).isEnabled()
    assert not window.tabs.widget(2).isEnabled()
    selected = 1 + (tab % 3)
    window.tabs.setCurrentIndex(selected)
    folder = window.folder / "operacion_001"
    app.write_json(folder / "result.json", result)
    window.proc.done.emit(0)
    assert window.tabs.currentIndex() == selected
    assert window.proc is None
    assert window.tabs.widget(1).isEnabled()
    assert window.tabs.widget(2).isEnabled()
    assert window.send.isEnabled()


@pytest.mark.parametrize("error", [None, "HTTP 401: clave rechazada"])
def test_prueba_endpoint_informa_exito_y_error_en_su_pestana(window, error):
    window.tabs.setCurrentIndex(2)
    request = dict(window.endpoint(), action="probe")
    window.start("probe", request, window.show_probe)
    assert "Comprobando" in window.probe_result.toPlainText()
    result = ({"error": error} if error else {
        "kind": "local", "host": "http://localhost:8090", "model_alias": "test-model", "n_ctx": 8192,
    })
    app.write_json(window.folder / "operacion_001" / "result.json", result)
    window.proc.done.emit(1 if error else 0)
    text = window.probe_result.toPlainText()
    assert window.tabs.currentIndex() == 2
    assert "Proveedor:" in text and "URL:" in text and "Modelo configurado:" in text
    if error:
        assert "No se pudo conectar" in text and error in text
        assert window.model.text() == request["model"]
    else:
        assert "Conexión correcta" in text and "test-model" in text and "8192" in text
        assert window.model.text() == "test-model"
        assert "Modelo configurado: test-model" in text


def test_modelo_no_listado_se_muestra_como_aviso_y_se_limpia_al_editar(window):
    window.model.setText("other")
    window.show_probe({"kind": "openai", "host": "https://example.invalid", "model": "other",
                       "available_models": ["model-a", "model-b"], "warning": "Modelo no listado"})
    text = window.probe_result.toPlainText()
    assert "model-a, model-b" in text and "Aviso: Modelo no listado" in text
    assert "Modelo informado por el servidor: No informado" in text
    assert window.model.text() == "other"
    window.model.setText("new-model")
    assert window.probe_result.toPlainText() == ""


def test_un_unico_modelo_anunciado_rellena_el_campo(window):
    window.model.setText("anterior")
    window.show_probe({"available_models": ["modelo-unico"]})
    assert window.endpoint()["model"] == "modelo-unico"
    assert "Modelo configurado: modelo-unico" in window.probe_result.toPlainText()


def test_botones_compactos(window):
    import analisisr_ui as ui

    for index in range(window.tabs.count()):
        window.tabs.setCurrentIndex(index)
        ui.QApplication.processEvents()
        for button in window.tabs.widget(index).findChildren(ui.QPushButton):
            assert button.height() <= 36
            assert button.width() < window.tabs.width() / 2


def test_salida_se_renderiza_como_tabla_con_el_estilo_de_la_aplicacion(window):
    import analisisr_ui as ui

    window.answered("Descriptivos", {
        "answer": "| Variable | Media |\n| --- | --- |\n| Edad | 42.5 |",
    })
    tables = [frame for frame in window.chat.document().rootFrame().childFrames()
              if isinstance(frame, ui.QTextTable)]
    assert len(tables) == 1
    table = tables[0]
    assert table.rows() == 2 and table.columns() == 2
    assert table.cellAt(1, 1).firstCursorPosition().block().text() == "42.5"
    style = table.format()
    assert style.border() == 1
    assert style.borderStyle() == ui.QTextFrameFormat.BorderStyle_Solid
    assert style.borderBrush().color().name() == "#94a3b8"
    assert style.borderCollapse()
    assert style.cellPadding() == 5
    assert style.cellSpacing() == 0


def test_salida_de_consola_se_convierte_en_tabla_editable_de_word(window):
    import analisisr_ui as ui
    import analisisr_docx as documents

    text = "[1] 2.5\nvar_x | valor < 3"
    answer = app.format_r_output(text, True)
    window.answered("Calcula", {"answer": answer})
    tables = [frame for frame in window.chat.document().rootFrame().childFrames() if isinstance(frame, ui.QTextTable)]
    assert len(tables) == 1
    assert tables[0].cellAt(1, 0).firstCursorPosition().block().text() == "[1] 2.5"
    output = documents.markdown_to_docx(answer, window.folder / "plain-result.docx")
    docx = pytest.importorskip("docx")
    report = docx.Document(output)
    assert report.tables[0].cell(1, 0).text == "[1] 2.5"
    assert report.tables[0].cell(2, 0).text == "var_x | valor < 3"


def test_ayuda_abre_el_html_local_y_conserva_la_pestana(window, monkeypatch):
    import analisisr_ui as ui

    opened = []
    monkeypatch.setattr(ui.QDesktopServices, "openUrl", lambda url: opened.append(url) or True)
    window.tabs.setCurrentIndex(3)
    action = window.findChild(ui.QAction, "help_guide")
    assert action.shortcut().toString() == "F1"
    action.trigger()
    assert len(opened) == 1
    assert Path(opened[0].toLocalFile()) == app.ROOT / "assets" / "guia.html"
    assert (app.ROOT / "assets" / "guia.html").is_file()
    assert window.tabs.currentIndex() == 3


def test_areas_de_consulta_y_respuesta_tienen_tintes_translucidos(window):
    import analisisr_ui as ui

    window.tabs.setCurrentIndex(3)
    ui.QApplication.processEvents()
    prompt_image = window.question.viewport().grab().toImage()
    response_image = window.chat.viewport().grab().toImage()
    prompt = prompt_image.pixelColor(prompt_image.width() - 20, prompt_image.height() - 20)
    response = response_image.pixelColor(response_image.width() - 20, response_image.height() - 20)
    assert prompt.green() > prompt.red() and prompt.green() > prompt.blue()
    assert response.blue() > response.red() and response.blue() > response.green()
    assert prompt.alpha() == 18 and response.alpha() == 18


@pytest.mark.parametrize("show_code", [False, True])
def test_pregunta_inmediata_y_codigo_al_final_sin_duplicar_historial(window, monkeypatch, show_code):
    previous = window.folder / "attempt_1.R"
    previous.write_text('print("OLD_ATTEMPT")', encoding="utf-8")
    script = window.folder / "attempt_2.R"
    script.write_text('print("FINAL_SCRIPT")', encoding="utf-8")
    window.question.setPlainText("Mi pregunta <literal>")
    window.show_code.setChecked(show_code)
    callbacks = []

    def start(action, request, callback):
        assert action == "chat"
        assert "Mi pregunta <literal>" in window.chat.toPlainText()
        assert window.history == []
        callbacks.append(callback)

    monkeypatch.setattr(window, "start", start)
    window.send_chat()
    # La preferencia se toma al enviar, aunque la casilla cambie mientras llega la respuesta.
    window.show_code.setChecked(not show_code)
    callbacks[0]({"answer": "Resultado local", "context_answer": "Salida conservada localmente",
                  "scripts": [str(previous), str(script)]})
    text = window.chat.toPlainText()
    assert text.count("Mi pregunta <literal>") == 1
    assert ("FINAL_SCRIPT" in text) == show_code
    assert "OLD_ATTEMPT" not in text
    assert window.history[-1]["context"] == "Salida conservada localmente"
    if show_code:
        assert window.history[-1]["content"].endswith('print("FINAL_SCRIPT")\n```')


def test_mostrar_codigo_no_oculta_resultado_si_falta_script(window):
    window.answered("Pregunta", {"answer": "Resultado", "scripts": [str(window.folder / "missing.R")]}, True)
    assert "Resultado" in window.chat.toPlainText()
    assert "No se pudo leer el código R" in window.log.toPlainText()


def test_error_navegador_indica_la_ruta_de_la_guia(window, monkeypatch):
    import analisisr_ui as ui

    warnings = []
    monkeypatch.setattr(ui.QDesktopServices, "openUrl", lambda url: False)
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda parent, title, text: warnings.append(text))
    window.open_help()
    assert "navegador" in warnings[0]
    assert str(app.ROOT / "assets" / "guia.html") in warnings[0]


@pytest.mark.parametrize("share", [False, True])
def test_guardar_y_abrir_sesion_conserva_pendientes_y_excluye_claves(window, monkeypatch, share):
    import zipfile
    import analisisr_ui as ui

    base = window.folder.parent
    source = base / "source.csv"
    source.write_text("x,y\n1,10\n2,20\n", encoding="utf-8")
    profile = app.prepare_data({"data": str(source)}, window.folder)
    window.loaded(profile)
    window.applied_request = window.data_request()
    window.table.item(1, 0).setCheckState(ui.Qt.Unchecked)
    window.key.setText("PRIVATE_API_KEY_TEST")
    window.show_code.setChecked(True)
    window.run_r.setChecked(True)
    window.share.setChecked(share)
    window.question.setPlainText("Borrador pendiente")
    archive = base / "saved.analizar"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a: (str(archive), ""))
    window.save_session()
    assert archive.is_file()
    with zipfile.ZipFile(archive) as z:
        assert b"PRIVATE_API_KEY_TEST" not in z.read("session.json")
    source.unlink()
    monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a: (str(archive), ""))
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *a: ui.QMessageBox.Yes)
    window.open_session()
    assert "x,y" in window.workspace.read_text(window.profile["source_file"])
    assert not window.folder.exists()
    assert window.data_request()["keep"] == ["x"]
    assert window.applied_request["keep"] == ["x", "y"]
    assert window.question.toPlainText() == "Borrador pendiente"
    assert window.show_code.isChecked()
    assert window.run_r.isChecked() and window.share.isChecked() == share
    assert window.key.text() == ""


def test_exportacion_word_incluye_codigo_aunque_no_se_mueste_en_chat(window, monkeypatch):
    import analisisr_ui as ui
    docx = pytest.importorskip("docx")

    script = window.folder / "analysis.R"
    script.write_text("tabla(dat)\n", encoding="utf-8")
    window.answered("Descriptivos", {"answer": "| Variable | Media |\n| --- | --- |\n| x | 2 |",
                                    "scripts": [str(script)]})
    path = window.folder.parent / "report.docx"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a: (str(path), ""))
    window.export_word()
    report = docx.Document(path)
    assert report.tables[0].cell(1, 1).text == "2"
    assert "tabla(dat)" in [p.text for p in report.paragraphs]


def test_plantillas_se_envian_con_nombres_reales_y_sin_mostrar_el_prompt(window, monkeypatch):
    import analisisr_ui as ui

    avisos = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: avisos.append(args[-1]))
    source = window.folder / "source.csv"
    source.write_text("edad,puntuacion,grupo\n20,10,1\n30,12,2\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()

    def choose(dialog):
        name = window.templates.currentText()
        if name == "Descriptivos":
            dialog.findChild(ui.QCheckBox).setChecked(False)
        builder = dialog.findChild(ui.FactorBuilder)
        if builder is not None:
            builder.name.setText("Factor1")
            for index in (0, 1):
                builder.items.item(index).setSelected(True)
            assert builder.add_factor()
        for widget in dialog.findChildren(ui.QListWidget):
            if builder is not None and widget in (builder.items, builder.summary):
                continue
            indices = ([1] if widget.objectName() == "covariables" else
                       [1] if widget.objectName() == "predictores" and name == "Modelo multinivel" else
                       [2] if widget.objectName() == "predictores" and name == "Análisis de supervivencia" else
                       [1, 2] if widget.objectName() == "predictores" else
                       [0, 1, 2] if name == "Análisis factorial exploratorio" else [0, 1])
            for index in indices:
                # Las listas de casillas no son seleccionables: hay que marcarlas.
                if widget.item(index).flags() & ui.Qt.ItemIsSelectable:
                    widget.item(index).setSelected(True)
                else:
                    widget.item(index).setCheckState(ui.Qt.Checked)
        for widget in dialog.findChildren(ui.QComboBox):
            widget.setCurrentIndex(0 if widget.objectName() in ("exposición", "capa") else
                                   3 if widget.objectName() in ("grupo", "mediador", "moderador",
                                                                "agrupamiento") else
                                   2 if widget.objectName() in ("después", "variable_2", "columnas",
                                                                "predictor", "evento") else 1)
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    for name in app.TEMPLATES:
        window.templates.setCurrentText(name)
        window.use_template()
        assert not avisos, (name, avisos)
        assert window.proc is not None, name
        prompt = enviado(window)
        assert prompt and "[" not in prompt and "]" not in prompt, name
        assert "edad" in prompt and '"' not in prompt
        peticion = json.loads((window.folder / f"operacion_{window.job:03d}" / "request.json").read_text(encoding="utf-8"))
        # Las plantillas con función local llevan su llamada para ejecutarla antes que el modelo.
        assert bool(peticion["r_inicial"]) == (name in app.LLAMADAS), name
        if name in ("Fiabilidad", "Consistencia interna"):
            assert "coefficientalpha::alpha" in prompt and "coefficientalpha::omega" in prompt
            assert "psych::alpha" not in prompt and "psych::omega" not in prompt
        # El prompt no pasa por el cuadro de consulta ni se muestra en el chat.
        assert window.question.toPlainText() == "", name
        assert "Realizando análisis solicitado" in window.chat.toPlainText()
        cerrar(window)
        assert window.history[-2]["content"] == "Análisis solicitado: " + name


def test_plantillas_se_muestran_en_orden_alfabetico(window):
    assert [window.templates.itemText(i) for i in range(1, window.templates.count())] == [
        "Acuerdo entre evaluaciones", "Análisis clúster", "Análisis de supervivencia",
        "Análisis discriminante", "Análisis factorial confirmatorio", "Análisis factorial exploratorio",
        "ANCOVA", "ANOVA", "ANOVA de medidas repetidas", "Antes y después",
        "Ausentes e imputación múltiple", "Consistencia interna", "Correlación",
        "Curva ROC y capacidad diagnóstica", "Descriptivos", "Diferencia entre medias", "Fiabilidad",
        "Invarianza de medida", "Mediación", "Modelo multinivel", "Moderación", "Normalidad", "Regresión",
        "Regresión logística", "Regresión multinomial", "Regresión ordinal", "Regresión para recuentos",
        "Tablas de contingencia",
    ]


@pytest.mark.parametrize("name,field,selection,message", [
    ("Análisis clúster", "variables", [0], "al menos 2"),
    ("Análisis factorial exploratorio", "variables", [0, 1], "al menos 3"),
    ("Consistencia interna", "ítems", [0], "al menos dos"),
    ("Acuerdo entre evaluaciones", "evaluaciones", [0], "al menos 2"),
    ("ANOVA de medidas repetidas", "medidas", [1], "al menos 2"),
    ("Ausentes e imputación múltiple", "variables", [0], "al menos 2"),
    ("Correlación", "variables", [0], "al menos 2"),
])
def test_nuevas_plantillas_validan_seleccion(window, monkeypatch, name, field, selection, message):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("x,y,z\n1,2,3\n2,3,4\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    warnings = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: warnings.append(args[-1]))

    def choose(dialog):
        listing = dialog.findChild(ui.QListWidget, field)
        for index in selection:
            listing.item(index).setSelected(True)
        for widget in dialog.findChildren(ui.QComboBox):
            widget.setCurrentIndex(1)
        orden = dialog.findChild(ui.QLineEdit, "orden")
        if orden is not None:
            orden.setText("1, 2")
        referencia = dialog.findChild(ui.QComboBox, "referencia")
        if referencia is not None and referencia.isEditable():
            referencia.setEditText("1")
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.templates.setCurrentText(name)
    window.use_template()
    assert message in warnings[0]
    assert not window.question.toPlainText() and window.proc is None


@pytest.mark.parametrize("name", ["Regresión", "Análisis discriminante", "Regresión logística", "Regresión ordinal",
                                  "Regresión multinomial", "Regresión para recuentos", "Modelo multinivel"])
def test_la_variable_dependiente_no_se_ofrece_como_predictora(window, monkeypatch, name):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("x,y,z\n1,2,3\n2,3,4\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    estado = []

    def choose(dialog):
        predictores = dialog.findChild(ui.QListWidget, "predictores")
        respuesta = dialog.findChild(ui.QComboBox, "respuesta")
        activa = lambda i: bool(predictores.item(i).flags() & ui.Qt.ItemIsEnabled)
        predictores.item(0).setSelected(True)
        respuesta.setCurrentIndex(1)
        estado.append((activa(0), predictores.item(0).isSelected(), activa(1)))
        respuesta.setCurrentIndex(2)
        estado.append((activa(0), activa(1)))
        return 0

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.templates.setCurrentText(name)
    window.use_template()
    assert estado == [(False, False, True), (True, False)]


@pytest.mark.parametrize("selection,message", [([], "Covariables"), ([0], "distintas"), ([1], "distintas")])
def test_ancova_exige_covariables_distintas(window, monkeypatch, selection, message):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("x,grupo,covariable\n1,0,2\n2,1,3\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    warnings = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: warnings.append(args[-1]))

    def choose(dialog):
        dialog.findChild(ui.QComboBox, "puntuación").setCurrentIndex(1)
        dialog.findChild(ui.QComboBox, "grupo").setCurrentIndex(2)
        listing = dialog.findChild(ui.QListWidget, "covariables")
        for index in selection:
            listing.item(index).setSelected(True)
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.templates.setCurrentText("ANCOVA")
    window.use_template()
    assert message in warnings[0] and not window.question.toPlainText()


@pytest.mark.parametrize("exposure", [0, 1, 2, 3])
def test_recuentos_exposicion_opcional_y_distinta(window, monkeypatch, exposure):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("eventos,edad,tiempo\n1,20,10\n2,30,20\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    warnings = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: warnings.append(args[-1]))

    def choose(dialog):
        dialog.findChild(ui.QComboBox, "respuesta").setCurrentIndex(1)
        dialog.findChild(ui.QListWidget, "predictores").item(1).setSelected(True)
        dialog.findChild(ui.QComboBox, "exposición").setCurrentIndex(exposure)
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.templates.setCurrentText("Regresión para recuentos")
    window.use_template()
    if exposure in (1, 2):
        assert window.proc is None and "exposición debe ser distinta" in warnings[0]
        return
    prompt = enviado(window)
    if True:
        assert not warnings and "[" not in prompt
        assert "Exposición seleccionada: " + ("tiempo" if exposure else "no especificada") + "." in prompt


@pytest.mark.parametrize("name", ["Diferencia entre medias", "ANOVA", "Tablas de contingencia"])
def test_plantillas_de_comparacion_exigen_variables_distintas(window, monkeypatch, name):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("puntuacion,grupo\n10,0\n20,1\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    messages = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda parent, title, text: messages.append(text))

    def choose_same(dialog):
        for widget in dialog.findChildren(ui.QComboBox):
            widget.setCurrentIndex(1)
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose_same)
    window.templates.setCurrentText(name)
    window.use_template()
    assert "distintas" in messages[0]
    assert window.question.toPlainText() == ""
    assert window.proc is None


def test_plantilla_sin_datos_no_inserta_campos_pendientes(window, monkeypatch):
    import analisisr_ui as ui

    messages = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda parent, title, text: messages.append(text))
    window.templates.setCurrentText("Descriptivos")
    window.use_template()
    assert "Importa" in messages[0]
    assert window.question.toPlainText() == ""


def test_no_se_envian_campos_sin_completar_de_plantillas_antiguas(window, monkeypatch):
    import analisisr_ui as ui

    messages, calls = [], []
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda parent, title, text: messages.append(text))
    monkeypatch.setattr(window, "start", lambda *args: calls.append(args))
    window.question.setPlainText("Compara [puntuación] por [grupo]")
    window.send_chat()
    assert calls == []
    assert "sin completar" in messages[0]


def test_indices_de_r_no_se_confunden_con_campos_de_plantilla(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "start", lambda *args: calls.append(args))
    window.question.setPlainText("Explica dat[variables]")
    window.send_chat()
    assert len(calls) == 1


def test_r_esta_activado_sin_opcion_de_revision(window):
    import analisisr_ui as ui

    assert window.run_r.isChecked()
    assert window.share.isChecked()
    assert window.provider.currentText() in window.share.text()
    assert window.tokens.value() == 64000
    assert window.timeout.value() == 300
    assert not any("Revisar R" in check.text() for check in window.findChildren(ui.QCheckBox))


def test_cambiar_destino_desactiva_el_envio_de_resultados(window):
    window.provider.setCurrentIndex(window.provider.findData("openai"))
    assert not window.share.isChecked()
    assert window.provider.currentText() in window.share.text()
    window.provider.setCurrentIndex(window.provider.findData("local"))
    assert window.share.isChecked()
    assert window.provider.currentText() in window.share.text()
    window.host.setText("http://localhost:19800")
    assert not window.share.isChecked()


@pytest.mark.parametrize("grouped", [False, True])
def test_descriptivos_locales_en_el_chat_y_word(window, monkeypatch, tmp_path, grouped):
    import analisisr_ui as ui

    if not RSCRIPT:
        pytest.skip("Requiere Rscript")
    docx = pytest.importorskip("docx")
    source = tmp_path / "source.csv"
    original = "peso,categoría,grupo\n10,01,A\n14,01,A\n18,1,B\n,1,\n"
    source.write_text(original, encoding="utf-8")
    profile = app.prepare_data({"data": str(source), "classes": {
        "peso": "continuous", "categoría": "nominal"}}, window.folder)
    window.loaded(profile)
    window.applied_request = window.data_request()
    window.templates.setCurrentText("Descriptivos")
    window.show_code.setChecked(True)
    window.share.setChecked(True)

    def choose(dialog):
        assert dialog.findChild(ui.QCheckBox).isChecked()
        variables = dialog.findChild(ui.QListWidget, "variables")
        variables.item(0).setSelected(True)
        if grouped:
            variables.item(1).setSelected(True)
            dialog.findChild(ui.QComboBox, "grupo").setCurrentIndex(3)
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.use_template()
    request_path = window.folder / f"operacion_{window.job:03d}" / "request.json"
    request = json.loads(request_path.read_text(encoding="utf-8"))
    assert request["action"] == "descriptives"
    assert "backend" not in request and "share_output" not in request
    monkeypatch.chdir(tmp_path)
    assert app.worker(request_path.relative_to(tmp_path)) == 0, request_path.with_name("result.json").read_text(
        encoding="utf-8")
    window.proc.done.emit(0)
    assert "Descriptivos en R sin IA" in window.chat.toPlainText()
    assert "variables de escala · Total**" in window.history[-1]["content"]
    assert "| Media | 14,00 |" in window.history[-1]["content"]
    if grouped:
        assert "variables de escala · grupo = A**" in window.history[-1]["content"]
        assert "variables de escala · grupo ausente**" in window.history[-1]["content"]
        assert "| 01 | 2 | 50,0 | 50,0 |" in window.history[-1]["content"]
        assert "| 1 | 2 | 50,0 | 50,0 |" in window.history[-1]["content"]
    assert "Código R" in window.history[-1]["content"]
    assert source.read_text(encoding="utf-8") == original

    report_path = tmp_path / "descriptivos.docx"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *args: (str(report_path), ""))
    window.export_word()
    assert docx.Document(report_path).tables

    window.send_chat("Explica la media")
    remote_request = json.loads((window.folder / f"operacion_{window.job:03d}" / "request.json")
                                .read_text(encoding="utf-8"))
    assert remote_request["history"] == []
    cerrar(window)


@pytest.mark.parametrize("share", [False, True])
def test_envio_al_worker_respeta_casilla_de_salida_y_limites(window, monkeypatch, share):
    calls = []
    window.share.setChecked(share)
    monkeypatch.setattr(window, "start", lambda *args: calls.append(args))
    window.question.setPlainText("Explica el contraste t")
    window.send_chat()
    assert calls[0][1]["share_output"] == share
    assert calls[0][1]["max_tokens"] == 64000
    assert calls[0][1]["timeout"] == 300


def test_arroba_inserta_varias_variables_en_la_posicion_del_cursor(window, monkeypatch):
    import analisisr_ui as ui
    from PySide6.QtTest import QTest

    source = window.folder / "source.csv"
    source.write_text("edad,puntuacion,grupo\n20,10,1\n30,12,2\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.question.setPlainText("Compara  por grupo")
    cursor = window.question.textCursor()
    cursor.setPosition(len("Compara "))
    window.question.setTextCursor(cursor)

    def choose(dialog):
        listing = dialog.findChild(ui.QListWidget)
        assert [listing.item(i).text() for i in range(listing.count())] == ["edad", "puntuacion", "grupo"]
        listing.item(0).setSelected(True)
        listing.item(1).setSelected(True)
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    QTest.keyClicks(window.question, "@")
    assert window.question.toPlainText() == "Compara edad, puntuacion por grupo"


def test_cancelar_selector_arroba_conserva_el_texto(window, monkeypatch):
    import analisisr_ui as ui

    window.profile = {"columns": [{"column": "edad"}]}
    window.question.setPlainText("Texto previo")
    monkeypatch.setattr(ui.QDialog, "exec", lambda dialog: ui.QDialog.Rejected)
    window.insert_variables()
    assert window.question.toPlainText() == "Texto previo"


def test_recientes_abren_el_archivo_y_se_actualizan_solo_al_importar(window, monkeypatch):
    source = window.folder / "source.csv"
    source.write_text("x,y\n1,10\n2,20\n", encoding="utf-8")
    calls = []
    monkeypatch.setattr(window, "start", lambda *args: calls.append(args))
    window.open_data(source)
    assert app.recent_data_files() == []
    profile = app.prepare_data({"data": str(source)}, window.folder)
    calls[0][2](profile)
    assert app.recent_data_files() == [source]
    assert window.recent.isEnabled()
    calls.clear()
    window.recent_menu.actions()[0].trigger()
    assert calls[0][0] == "profile" and Path(calls[0][1]["data"]) == source




def test_icono_de_ventana_esta_disponible(window):
    assert not window.windowIcon().isNull()


def test_importacion_analisis_sucesivos_word_y_sesion_con_temporales_limpios(window, monkeypatch):
    import analisisr_ui as ui

    if not RSCRIPT:
        pytest.skip("Requiere Rscript")
    base = window.folder.parent
    source = base / "original.csv"
    source.write_text("x\n1\n2\n3\n", encoding="utf-8")
    original = source.read_bytes()

    class Backend:
        last_truncated = False

        def __init__(self):
            self.responses = iter(["```r\ntabla(data.frame(Media=mean(dat$x)))\n```", "La media es 2."])

        def chat(self, *args):
            return next(self.responses)

    monkeypatch.setattr(app, "make_backend", lambda *args: Backend())

    def complete():
        request = window.folder / f"operacion_{window.job:03d}" / "request.json"
        assert app.worker(request) == 0
        window.proc.done.emit(0)
        assert not window.folder.exists()

    window.open_data(source)
    complete()
    window.share.setChecked(True)
    for index in range(2):
        window.question.setPlainText(f"Calcula la media, consulta {index + 1}")
        window.send_chat()
        complete()
        assert "La media es 2" in window.chat.toPlainText()
    assert source.read_bytes() == original
    report = base / "resultados.docx"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a: (str(report), ""))
    window.export_word()
    assert report.is_file() and not window.folder.exists()
    archive = base / "resultados.analizar"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a: (str(archive), ""))
    window.save_session()
    assert archive.is_file() and not window.folder.exists()
    monkeypatch.setattr(ui.QFileDialog, "getOpenFileName", lambda *a: (str(archive), ""))
    monkeypatch.setattr(ui.QMessageBox, "question", lambda *a: ui.QMessageBox.Yes)
    window.open_session()
    assert not window.folder.exists()
    assert "x" in window.workspace.read_text(window.profile["data_for_r"])
    window.close()
    assert not window.folder.exists() and not window.workspace.files
    assert report.is_file() and archive.is_file() and source.read_bytes() == original


def test_cancelacion_limpia_disco_y_conserva_el_diagnostico(window, monkeypatch):
    import analisisr_ui as ui

    warnings = []
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda *a: warnings.append(a[-1]))
    window.start("chat", window.endpoint(), lambda _: pytest.fail("No debe aceptar un cálculo cancelado"))
    auxiliary = window.folder / "operacion_001" / "analizar_chat_r_interrumpido"
    auxiliary.mkdir()
    (auxiliary / "chat.R").write_text("código interrumpido", encoding="utf-8")
    window.proc.done.emit(-1)
    assert warnings and not window.folder.exists()
    assert window.workspace.read_text(auxiliary / "chat.R") == "código interrumpido"


def test_cerrar_detiene_proceso_activo_y_borra_temporales(window, monkeypatch):
    import sys
    import analisisr_ui as ui

    monkeypatch.setattr(ui.QMessageBox, "warning", lambda *a: pytest.fail(str(a[-1])))
    window.start("chat", window.endpoint(), lambda _: pytest.fail("No debe interpretar al cerrar"))
    window.proc.p.start(sys.executable, ["-c", "import time; time.sleep(30)"])
    assert window.proc.p.waitForStarted(5000)
    assert window.proc.running
    window.close()
    assert window.proc is None or not window.proc.running
    assert not window.folder.exists() and not window.workspace.files


def test_version_compilada_lanza_el_trabajador_ejecutable(window, monkeypatch):
    import sys
    import analisisr_ui as ui

    calls = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(window.folder.parent / "AnalizaR.exe"))
    monkeypatch.setattr(ui.Proc, "start", lambda self, *args: calls.append(args))
    window.start("diagnose", {}, lambda _: None)
    program, args, *_ = calls[0]
    assert Path(program).name == "AnalizaRWorker.exe"
    assert args[0] == "--worker" and len(args) == 2


def test_endpoint_muestra_y_fija_presupuesto_cero(window):
    import analisisr_ui as ui

    assert window.endpoint()["reasoning_budget"] == 0
    assert any("presupuesto 0 (fijo)" in label.text() for label in window.findChildren(ui.QLabel))
    window.show_probe({"kind": "local"})
    assert "Razonamiento solicitado: desactivado (presupuesto 0)" in window.probe_result.toPlainText()


def test_casilla_de_razonamiento_solo_se_aplica_a_consultas_manuales_locales(window, monkeypatch):
    calls = []
    monkeypatch.setattr(window, "start", lambda action, request, callback: calls.append(request))
    assert window.manual_reasoning.isEnabled() and not window.manual_reasoning.isChecked()
    window.send_chat("Explica la media")
    window.manual_reasoning.setChecked(True)
    window.send_chat("Explica la media")
    window.send_chat("Calcula la media", "Descriptivos")
    assert [request["reasoning_budget"] for request in calls] == [0, 64000, 0]
    window.provider.setCurrentIndex(window.provider.findData("openai"))
    assert not window.manual_reasoning.isEnabled() and not window.manual_reasoning.isChecked()


def test_guardar_rechaza_modelo_con_razonamiento_obligatorio(window, monkeypatch):
    import analisisr_ui as ui

    window.provider.setCurrentIndex(window.provider.findData("openai"))
    window.model.setText("o3")
    saved, warnings = [], []
    monkeypatch.setattr(app.secrets, "upsert", lambda *a: saved.append(a))
    monkeypatch.setattr(ui.QMessageBox, "warning", lambda *a: warnings.append(a[-1]))
    window.save_endpoint()
    assert not saved and "no permite desactivar" in warnings[0]


@pytest.mark.parametrize("name,field,expected", [
    ("Regresión multinomial", "referencia", "La categoría de referencia de la respuesta es b"),
    ("Regresión ordinal", "orden", "de menor a mayor, lo ha declarado el usuario: 3, 2, 1"),
])
def test_referencia_y_orden_se_eligen_entre_las_categorias_de_la_respuesta(window, monkeypatch, name, field, expected):
    """Sin estos campos el modelo se detenía a preguntar en vez de calcular."""
    import analisisr_ui as ui

    avisos = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: avisos.append(args[-1]))
    source = window.folder / "source.csv"
    source.write_text("nivel,clase,x\n1,a,5\n2,b,6\n3,c,7\n1,a,8\n2,b,9\n3,c,1\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()

    def choose(dialog):
        respuesta = dialog.findChild(ui.QComboBox, "respuesta")
        respuesta.setCurrentText("clase" if field == "referencia" else "nivel")
        dialog.findChild(ui.QListWidget, "predictores").item(2).setSelected(True)
        if field == "referencia":
            combo = dialog.findChild(ui.QComboBox, "referencia")
            assert [combo.itemText(i) for i in range(1, combo.count())] == ["a", "b", "c"]
            assert not combo.isEditable()
            combo.setCurrentText("b")
        else:
            orden = dialog.findChild(ui.QLineEdit, "orden")
            assert orden.text() == "1, 2, 3"
            orden.setText("3, 2")
            dialog.findChild(ui.QDialogButtonBox).accepted.emit()
            assert avisos and "1, 2, 3" in avisos[-1]
            avisos.clear()
            orden.setText("3, 2, 1")
        dialog.findChild(ui.QDialogButtonBox).accepted.emit()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", choose)
    window.templates.setCurrentText(name)
    window.use_template()
    assert not avisos, avisos
    assert expected in enviado(window)


def test_vista_previa_y_etiquetas_de_valores_en_la_pestana_datos(window, monkeypatch):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("nivel,peso\n1,10.5\n2,12.1\n2,15.3\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source), "classes": {"nivel": "ordinal"}}, window.folder))
    window.applied_request = window.data_request()
    assert window.views.tabText(0) == "Vista de variables"
    assert window.preview.rowCount() == 3 and window.preview.item(1, 0).text() == "2"
    assert "3 de 3 filas" in window.views.tabText(1)
    fila_peso = window.table_row("peso")
    assert not window.table.cellWidget(fila_peso, 5).isEnabled(), "una variable de escala no lleva etiquetas"

    def escribir(dialog):
        tabla = dialog.findChild(ui.QTableWidget, "value_labels")
        assert [tabla.item(f, 0).text() for f in range(tabla.rowCount())] == ["1", "2"]
        tabla.item(0, 1).setText("Bajo")
        tabla.item(1, 1).setText("Alto")
        tabla.cellWidget(1, 2).click()  # la papelera borra la etiqueta del código 2
        assert tabla.rowCount() == 1 and tabla.item(0, 0).text() == "1"
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(ui.QDialog, "exec", escribir)
    window.table.cellWidget(window.table_row("nivel"), 5).click()
    assert window.table.cellWidget(window.table_row("nivel"), 5).text() == "Editar… (1)"
    assert window.data_request()["value_labels"] == {"nivel": {"1": "Bajo"}}
    assert window.data_request() != window.applied_request, "las etiquetas nuevas exigen aplicar"


def test_valores_perdidos_por_variable_y_globales_en_la_vista_de_variables(window, monkeypatch):
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("nivel,peso\n1,10.5\n9,12.1\n2,99\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    assert "missing_values" not in window.applied_request and "global_missing" not in window.applied_request

    def rellenar(valores):
        def exec_(dialog):
            for i, v in enumerate(valores):
                dialog.findChild(ui.QLineEdit, f"missing_{i}").setText(v)
            dialog.accept()
            return dialog.result()
        return exec_

    monkeypatch.setattr(ui.QDialog, "exec", rellenar(["9", "", "9"]))
    window.table.cellWidget(window.table_row("nivel"), 7).click()
    assert window.table.cellWidget(window.table_row("nivel"), 7).text() == "9"
    monkeypatch.setattr(ui.QDialog, "exec", rellenar(["99", "-9"]))
    window.global_missing_button.click()
    assert window.global_missing_button.text() == "Valores perdidos globales… (99, -9)"
    peticion = window.data_request()
    assert peticion["missing_values"] == {"nivel": ["9"]} and peticion["global_missing"] == ["99", "-9"]
    perfil = app.prepare_data(peticion, window.folder)
    assert perfil["missing_applied"] == {"nivel": 1, "peso": 1}


def test_guardar_como_exige_aplicar_y_lanza_la_exportacion(window, monkeypatch):
    import analisisr_ui as ui

    avisos = []
    monkeypatch.setattr(ui.QMessageBox, "information", lambda *args: avisos.append(args[-1]))
    source = window.folder / "source.csv"
    source.write_text("nivel,peso\n1,10.5\n2,12.1\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    destino = window.folder.parent / "copia.sav"
    monkeypatch.setattr(ui.QFileDialog, "getSaveFileName", lambda *a: (str(destino.with_suffix("")), "SPSS (*.sav)"))
    window.recode.setPlainText("nivel = invertir 1..2")
    window.save_data_button.click()
    assert avisos and "Aplica el tratamiento" in avisos[-1] and window.proc is None
    window.recode.clear()
    window.save_data_button.click()
    assert window.proc is not None
    request = json.loads((window.folder / f"operacion_{window.job:03d}" / "request.json").read_text(encoding="utf-8"))
    assert request["action"] == "export_data" and request["destination"] == str(destino)


def test_probar_un_modelo_local_ajusta_max_tokens_a_su_contexto(window):
    window.provider.setCurrentIndex(window.provider.findData("local"))
    window.tokens.setValue(64000)
    window.show_probe({"kind": "local", "host": "http://127.0.0.1:8090", "n_ctx": 131072})
    assert window.tokens.value() == 131072
    assert "Máx. tokens ajustado a la ventana de contexto: 131072" in window.probe_result.toPlainText()
    window.tokens.setValue(64000)
    window.show_probe({"kind": "openai", "host": "https://api.openai.com/v1", "n_ctx": 128000})
    assert window.tokens.value() == 64000, "solo en local"


def test_el_indicador_de_actividad_gira_durante_la_operacion_y_desaparece_al_terminar(window):
    window.start("diagnose", {}, lambda result: None)
    assert window.spinner_timer.isActive()
    mensaje = window.statusBar().currentMessage()
    assert mensaje[0] in "◐◓◑◒" and "Operación en curso… 0 s" in mensaje
    cerrar(window, "ok")
    assert not window.spinner_timer.isActive() and "Operación en curso" not in window.statusBar().currentMessage()


def test_con_r_listo_la_ventana_abre_en_datos(window):
    """Con R detectado el primer paso útil es cargar datos; sin R se queda en Entorno R."""
    esperada = window.data_page if window.r_ready else window.environment_page
    window.update_r_state()
    assert window.tabs.currentWidget() is esperada or not window.r_ready


def test_la_plantilla_elegida_muestra_su_descripcion_y_enlace_a_la_guia(window):
    """La descripción sale de la entrada de la guía; sin plantilla elegida no se muestra nada."""
    window.templates.setCurrentText("Normalidad")
    assert not window.template_hint.isHidden()
    assert "Ver en la guía" in window.template_hint.text() and "MVN" in window.template_hint.text()
    window.templates.setCurrentIndex(0)
    assert window.template_hint.isHidden()


def test_la_etiqueta_de_la_variable_se_edita_en_la_vista_de_variables(window):
    """Solo esa celda es editable; lo escrito viaja en la petición y obliga a aplicar."""
    import analisisr_ui as ui

    source = window.folder / "source.csv"
    source.write_text("nivel,peso\n1,10.5\n2,12.1\n", encoding="utf-8")
    window.loaded(app.prepare_data({"data": str(source)}, window.folder))
    window.applied_request = window.data_request()
    fila = window.table_row("peso")
    assert window.table.item(fila, 6).flags() & ui.Qt.ItemIsEditable
    assert not window.table.item(fila, 0).flags() & ui.Qt.ItemIsEditable, "el nombre no se renombra aquí"
    window.table.item(fila, 6).setText("Peso al nacer (kg)")
    assert window.data_request()["variable_labels"]["peso"] == "Peso al nacer (kg)"
    assert window.data_request() != window.applied_request, "la etiqueta nueva exige aplicar"
