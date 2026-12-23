"""AnalizaR Desktop: datos, endpoints y procedimientos estadísticos conversacionales con R.

Ejecutar: C:/Users/Eulogio/anaconda3/python.exe AnalisisR.py
Aplicación independiente con módulos propios situados junto a este archivo.
"""
from __future__ import annotations

import csv
import io
import itertools
import html
import json
import time as _time
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

import analisisr_core as engine
import analisisr_secrets as secrets
from analisisr_session import (SessionWorkspace, configure_temporaries, temporary_file, replace_file,
                               temporary_root)

MANUAL_REASONING_BUDGET = 64000
ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
MARKDOWN_TABLE = re.compile(r"^\|[^\n]*\|[ \t]*\n\|(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*$", re.M)
# Los prompts, plantillas y bibliografía viven en assets/prompts.json: es la fuente única
# que comparten esta versión y la de Rust. Se editan allí, no en el código.
PROMPTS = json.loads((ROOT / "assets" / "prompts.json").read_text(encoding="utf-8"))
VERSION = PROMPTS["version"]
RESULT_FORMAT = PROMPTS["result_format"]
TEMPLATES = dict(PROMPTS["templates"])
REFERENCIAS = PROMPTS["referencias"]
CITAS = PROMPTS["citas"]
SYSTEM = PROMPTS["system"]
# Cada entrada: qué pide la consulta, una marca que indica que ya trae la guía, y la guía.
GUIAS_API = tuple((re.compile(p), marca, guia) for p, marca, guia in PROMPTS["guias_api"])
# Funciones cuya firma se lee cuando la consulta nombra el paquete sin escribir pkg::fn.
FUNCIONES_POR_TEMA = tuple((re.compile(p), tuple(f)) for p, f in PROMPTS["funciones_por_tema"])
# Bibliografía para consultas escritas a mano: se toma prestada de la plantilla del tema.
TEMAS_BIBLIO = tuple((re.compile(p), tema) for p, tema in PROMPTS["temas_biblio"])
TEMAS_MAX = PROMPTS["temas_max"]
# Llamada a la función local de cada plantilla que la tiene: se ejecuta antes de consultar al
# modelo, que solo interpreta. Ahorra una consulta entera y el riesgo de escribirla mal.
LLAMADAS = PROMPTS.get("llamadas", {})
CAMPOS_VECTOR = {"variables", "predictores", "ítems", "covariables", "medidas", "evaluaciones", "orden",
                 "pruebas_multivariantes", "pruebas_univariantes", "adicionales"}


VERSION_R = 'cat("\\nVersión de R:", R.version.string, "\\n")'


def descripciones_plantillas() -> dict[str, str]:
    """Descripción de cada plantilla tomada de su entrada en la guía, que los tests mantienen al día."""
    try:
        guia = (ROOT / "assets" / "guia.html").read_text(encoding="utf-8")
    except OSError:
        return {}
    seccion = guia.split("<h3>Plantillas con procedimientos e interpretación</h3>", 1)[-1].split("</ul>", 1)[0]
    limpia = lambda t: " ".join(html.unescape(re.sub(r"<[^>]+>", "", t)).split())
    return {n: limpia(d) for n, d in re.findall(r"<li[^>]*><b>([^:<]+):</b>(.*?)</li>", seccion, re.S)}


def llamada_inicial(plantilla: str, selections: dict) -> str | None:
    """Código R de la plantilla con sus campos: vector c(...) en los múltiples, texto o NULL en el resto."""
    patron = LLAMADAS.get(plantilla)
    if not patron:
        return None

    def valor(m):
        elegidos = list(selections.get(m[1]) or [])
        if m[1] == "orden" and elegidos:
            elegidos = [c.strip() for c in elegidos[0].split(",") if c.strip()]
        if m[1] in CAMPOS_VECTOR:
            return "c(" + ", ".join(json.dumps(v) for v in elegidos) + ")"
        return json.dumps(elegidos[0]) if elegidos else "NULL"

    return re.sub(r"\{([^}]+)\}", valor, patron)


def guias_necesarias(ask: str) -> list[str]:
    """Guías de uso de paquete que la consulta necesita y todavía no incluye."""
    return [guia for patron, marca, guia in GUIAS_API if patron.search(ask) and marca not in ask]


def bibliografia_para(ask: str) -> list[str]:
    """Obras citables de los temas que toca una consulta escrita a mano."""
    obras, vistas = [], set()
    for patron, tema in TEMAS_BIBLIO:
        if len(vistas) >= TEMAS_MAX:
            break
        if patron.search(ask) and tema not in vistas:
            vistas.add(tema)
            obras.extend(o for o in REFERENCIAS[tema] if o not in obras)
    return obras


def funciones_a_documentar(ask: str) -> list[str]:
    """Funciones cuya firma real conviene leer antes de que el modelo escriba el código."""
    # El punto final de la frase se pega al nombre: stats::lm. no existe y gastaría una consulta.
    nombres = [f"{pkg}::{fn.rstrip('.')}"
               for pkg, fn in re.findall(r"\b([A-Za-z][\w.]*)::([\w.]+)", ask) if fn.strip(".")]
    for patron, funciones in FUNCIONES_POR_TEMA:
        if patron.search(ask):
            nombres.extend(funciones)
    return list(dict.fromkeys(nombres))


def write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def recent_data_files() -> list[Path]:
    try:
        values = json.loads((secrets.config_dir() / "recent_data.json").read_text(encoding="utf-8"))
        if not isinstance(values, list):
            return []
        return list(dict.fromkeys(Path(p).resolve() for p in values if isinstance(p, str)))[:5]
    except (OSError, ValueError):
        return []


def remember_data_file(path: Path) -> None:
    path = Path(path).resolve()
    recent = [path] + [p for p in recent_data_files() if p != path]
    target = secrets.config_dir() / "recent_data.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    with temporary_file() as temporary:
        write_json(temporary, [str(p) for p in recent[:5]])
        replace_file(temporary, target)


def prepare_data(request: dict, folder: Path) -> dict:
    """Normaliza y transforma una copia, conservando los metadatos del origen."""
    source = Path(request["data"]).resolve()
    header, rows, meta = engine.read_table(source, folder)
    if not header or any(not name for name in header) or len(set(header)) != len(header):
        raise ValueError("Las columnas deben tener nombres únicos y no vacíos.")
    original = engine.phase1_profile(source, folder)
    recuperados = original.get("class_overrides")
    classes = {c["column"]: c["class"] for c in original["columns"]}
    classes.update(request.get("classes", {}))
    # Valores perdidos de los metadatos, con los pedidos encima; se aplican antes de recodificar,
    # sobre los códigos del archivo, y así todos los análisis los ven como ausentes.
    guardados = engine.load_metadata(source)
    missing = engine.clean_missing_map(guardados.get("missing_values"))
    if "missing_values" in request:
        missing = engine.clean_missing_map({**missing, **(request["missing_values"] or {})})
    global_missing = engine.clean_missing(request["global_missing"] if "global_missing" in request
                                          else guardados.get("global_missing"), " globales")
    # Lo que el perfil cuenta como ausente (-, N/A, null…) va en blanco: R solo reconoce "" y NA,
    # y sin esto una columna numérica con un guion llegaba a R como texto.
    rows = [["" if (c or "").strip().lower() in engine.MISSING_VALUES else c for c in fila] for fila in rows]
    rows, missing_applied = engine.apply_missing(header, rows, missing, global_missing)
    rows, recoding = engine.apply_recode(header, rows,
                                        engine.parse_recode(request.get("recode", "")))
    collapsing = []
    minimum = request.get("collapse", 0)
    if minimum:
        ordinal = [name for name in header if classes.get(name) == "ordinal"]
        rows, collapsing = engine.collapse_rare_categories(header, rows, ordinal, minimum)
    binarias = [name for name in header if classes.get(name) == "binary"]
    rows, binarizing, codebook = engine.binarize(header, rows, binarias, meta.get("codebook", {}))
    selected = request.get("keep", header)
    if not selected or set(selected) - set(header):
        raise ValueError("Selecciona al menos una variable válida.")
    indices = [header.index(name) for name in selected]
    data = folder / "datos.csv"
    with data.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(selected)
        writer.writerows([[row[i] for i in indices] for row in rows])
    # Etiquetas de variable: las del archivo, encima las guardadas y encima las pedidas; "" borra una.
    del_archivo = engine.clean_variable_labels((codebook or {}).get("variable_labels"))
    decididas = engine.clean_variable_labels(guardados.get("variable_labels"), keep_empty=True)
    if "variable_labels" in request:
        decididas = {**decididas, **engine.clean_variable_labels(request["variable_labels"], keep_empty=True)}
    # Solo se guarda lo que difiere del archivo: un vacío únicamente cuando borra una etiqueta suya.
    decididas = {c: v for c, v in decididas.items() if v != del_archivo.get(c, "")}
    rotulos = {c: v for c, v in {**del_archivo, **decididas}.items() if v and c in selected}
    codebook = {**(codebook or {}), "variable_labels": rotulos}
    profile = engine.phase1_profile(data, folder, overrides=classes)
    profile.update(source_file=str(source), codebook=codebook,
                   recoding=recoding, collapsing=collapsing, binarizing=binarizing)
    if recuperados:
        profile["metadata_applied"] = recuperados
    # Etiquetas de valores sobre los códigos de la copia de trabajo; las pedidas mandan por variable.
    labels = engine.clean_value_labels(engine.load_metadata(source).get("value_labels"))
    labels = {**engine.clean_value_labels((profile.get("codebook") or {}).get("value_labels")), **labels}
    if "value_labels" in request:
        labels = engine.clean_value_labels({**labels, **{c: v for c, v in (request["value_labels"] or {}).items()}})
        labels = {c: v for c, v in labels.items() if (request["value_labels"] or {}).get(c, v)}
    profile["value_labels"] = {c: v for c, v in labels.items() if c in selected}
    if meta.get("encoding_forced"):
        profile["encoding_forced"] = meta["encoding_forced"]
    profile.update(missing_values={c: v for c, v in missing.items() if c in selected},
                   global_missing=global_missing, missing_applied=missing_applied)
    # Tipos, etiquetas y valores perdidos declarados se conservan junto a los datos.
    if (request.get("classes") or "value_labels" in request or "missing_values" in request
            or "global_missing" in request or "variable_labels" in request):
        try:
            profile["metadata_file"] = str(engine.save_metadata(source, classes, labels, missing, global_missing,
                                                                decididas))
        except OSError as exc:
            profile["metadata_error"] = f"No se pudieron guardar los metadatos: {exc}"
    write_json(folder / "profile.json", profile)
    return profile


def make_backend(request: dict) -> engine.Backend:
    kind = request["backend"]
    if kind == "none" or kind not in engine.PROVIDERS:
        raise ValueError("Selecciona un backend de IA activo.")
    budget = (MANUAL_REASONING_BUDGET
              if kind == "local" and request.get("action") == "chat" and not request.get("plantilla")
              and request.get("reasoning_budget") == MANUAL_REASONING_BUDGET else 0)
    backend = engine.Backend(kind, request["host"], request["model"],
                             request.get("max_tokens", 64000), budget, 0.2,
                             request.get("timeout", 300))
    backend._no_reasoning_options()
    return backend


def unfence_tables(text: str) -> str:
    return re.sub(r"```(?:markdown|md|text)?[ \t]*\n(.*?)```",
                  lambda match: match[1].strip("\n") if MARKDOWN_TABLE.search(match[1]) else match[0],
                  text, flags=re.S | re.I)


def format_r_output(output: str, ok: bool) -> str:
    if not ok:
        return "```text\n" + output + "\n```"
    output = unfence_tables(output)
    if MARKDOWN_TABLE.search(output):
        return output
    lines = [re.sub(r"([\\`*_{}\[\]()#+.!<>|~-])", r"\\\1", line)
             for line in output.splitlines() if line.strip()]
    return "| Resultado |\n| --- |\n" + "\n".join("| " + line + " |" for line in lines)


r_etiquetas = engine.r_etiquetas


EXPORT_FORMATS = {".csv": "CSV", ".sav": "SPSS", ".dta": "Stata"}


def export_data(request: dict, folder: Path) -> dict:
    """Copia con los cambios aplicados: la copia de trabajo, con sus etiquetas en SPSS y Stata."""
    profile = request["profile"]
    destino = Path(request["destination"]).resolve()
    formato = destino.suffix.lower()
    if formato not in EXPORT_FORMATS:
        raise ValueError("Formato no admitido: guarda como .csv, .sav (SPSS) o .dta (Stata).")
    # Los datos nunca se modifican en su sitio ni se mezclan con los temporales de la sesión.
    if destino == Path(profile["source_file"]).resolve():
        raise ValueError("No se puede sobrescribir el archivo de origen: elige otro nombre.")
    if destino.is_relative_to(temporary_root().resolve()):
        raise ValueError("Guarda la copia fuera de la carpeta temporal de trabajo.")
    origen = Path(profile.get("data_for_r") or profile["file"])
    destino.parent.mkdir(parents=True, exist_ok=True)
    with temporary_file(formato) as tmp:
        if formato == ".csv":
            # Con BOM, Excel en español abre el UTF-8 con sus tildes.
            tmp.write_bytes(b"\xef\xbb\xbf" + origen.read_bytes())
        else:
            rs = engine.find_rscript()
            if not rs:
                raise RuntimeError("Para guardar en formato SPSS o Stata hace falta Rscript.")
            columnas = [c["column"] for c in profile["columns"]]
            script = folder / "exportar.R"
            script.write_text(f"origen <- {json.dumps(str(origen))}\ndestino <- {json.dumps(str(tmp))}\n"
                              f"formato <- {json.dumps(formato[1:])}\n" + r_etiquetas(profile, columnas)
                              + PROMPTS["r_exportar"], encoding="utf-8")
            engine.log(f"PASO: Guardando los datos en formato {EXPORT_FORMATS[formato]}")
            out, err, code = engine.run_process([rs, str(script)], timeout=request.get("timeout", 300))
            if code != 0 or "EXPORT_OK" not in out:
                lineas = (err or out).strip().splitlines()
                raise RuntimeError("No se pudieron guardar los datos: " + (" | ".join(lineas[-3:]) or "sin detalle de R"))
        replace_file(tmp, destino)
    return {"path": str(destino), "format": EXPORT_FORMATS[formato],
            "n_rows": profile["n_rows"], "n_cols": profile["n_cols"]}


def local_descriptives(request: dict, folder: Path) -> dict:
    profile = request["profile"]
    columns = {col["column"]: (index, col["class"])
               for index, col in enumerate(profile["columns"], 1)}
    variables = request["variables"]
    group = request.get("group")
    if (not isinstance(variables, list) or not variables
            or any(not isinstance(name, str) or name not in columns for name in variables)
            or len(set(variables)) != len(variables)
            or (group is not None and (not isinstance(group, str)
                                       or group not in columns or group in variables))):
        raise ValueError("Selecciona variables válidas y una variable de agrupación distinta.")

    indices = ", ".join(str(columns[name][0]) for name in variables)
    # Tipo de resumen por nivel de medida; identificadores y texto libre no se resumen.
    tipos = ", ".join(json.dumps(engine.TIPO_RESUMEN.get(columns[name][1], "excluida")) for name in variables)
    group_index = columns[group][0] if group is not None else 0
    used_columns = variables + ([group] if group is not None else [])
    text_columns = tuple(columns[name][0] for name in used_columns if columns[name][1] != "continuous")
    code = (f"columnas <- c({indices})\ntipos <- c({tipos})\ngrupo_col <- {group_index}L\n"
            + r_etiquetas(profile, variables) + PROMPTS["r_descriptivos"])
    script = folder / "descriptivos.R"
    script.write_text(engine.chat_r_script(code, profile, text_columns=text_columns), encoding="utf-8")
    engine.log("PASO: Calculando descriptivos en R")
    # Sin modelo de por medio no hay contexto que proteger: las tablas salen completas.
    ok, output = engine.chat_run_r(code, profile, engine.find_rscript(), limit=10 ** 9,
                                   timeout=request.get("timeout", 300), temp_dir=folder, text_columns=text_columns)
    (folder / "salida_1.txt").write_text(output, encoding="utf-8")
    title = "Descriptivos en R" if ok else "La ejecución R falló"
    return {"answer": "### " + title + "\n\n" + format_r_output(output, ok),
            "scripts": [str(script)]}


def recorte_error(output: str, cabeza: int = 800, cola: int = 3000) -> str:
    """Lo que identifica un error: su principio y su final. Un bloque que falla tras miles de
    avisos llevaba 150000 caracteres al contexto sin aportar nada para corregirlo."""
    if len(output) <= cabeza + cola + 200:
        return output
    return (output[:cabeza] + f"\n[...{len(output) - cabeza - cola} caracteres omitidos de la salida del error...]\n"
            + output[-cola:])


def converse(request: dict, folder: Path, backend=None) -> dict:
    backend = backend or make_backend(request)
    rs = engine.find_rscript()
    profile = request.get("profile")
    context = []
    if profile:
        context.append("DICCIONARIO (sin filas):\n" +
                       engine.dictionary_text(profile, exposure="schema"))
    else:
        context.append("No hay datos cargados. No se puede calcular sobre datos locales.")
    enabled = request.get("run_r", False)
    context.append("Ejecución local de R: " + ("habilitada" if enabled else "deshabilitada"))
    if enabled and rs:
        # Sin esta lista el modelo adivina la disponibilidad y aborta análisis que sí podía hacer.
        # La interfaz la envía si ya la conoce: recalcularla cuesta unos dos segundos por turno.
        try:
            diagnostico = {"packages": request["packages"]} if request.get("packages") else engine.diagnose_r()
            hay = [p["package"] for p in diagnostico.get("packages", []) if p["installed"]]
            faltan = [p["package"] for p in diagnostico.get("packages", []) if not p["installed"]]
            if hay or faltan:
                context.append("PAQUETES R INSTALADOS Y DISPONIBLES: " + (", ".join(hay) or "ninguno")
                               + ". No instalados: " + (", ".join(faltan) or "ninguno")
                               + ". Esta lista es la del R que ejecutará tu código: no supongas "
                                 "que falta un paquete que aparece como disponible.")
        except Exception as exc:                                   # noqa: BLE001
            engine.log(f"no se pudo listar los paquetes de R: {exc}")
    for turn in request.get("history", [])[-20:]:
        context.append(f"{turn['role']}: {turn['content']}")
    context.append("USUARIO: " + request["ask"])
    # Solo para consultas escritas a mano: las plantillas ya llevan sus propias reglas.
    for guia in ([] if request.get("plantilla") else guias_necesarias(request["ask"])):
        context.append("USO CORRECTO DEL PAQUETE EN LAS VERSIONES INSTALADAS, "
                       "comprobado contra este mismo R:" + guia)
    # Una consulta a mano también merece sus referencias: la plantilla las lleva dentro.
    if not request.get("plantilla"):
        obras = bibliografia_para(request["ask"])
        if obras:
            context.append("BIBLIOGRAFÍA DE ESTA CONSULTA." + CITAS + " ".join(obras))
    documented = set()
    # La ayuda y las firmas proceden del R que ejecutará el análisis.
    if enabled and rs:
        objetivo = funciones_a_documentar(request["ask"])
        if not objetivo and not request.get("plantilla"):
            ask = request["ask"].casefold()
            procedure = max((name for name in TEMPLATES if re.search(r"(?<!\w)" + re.escape(name.casefold()) + r"(?!\w)", ask)),
                            key=len, default=None)
            if procedure:
                objetivo = funciones_a_documentar(TEMPLATES[procedure])
        if objetivo:
            # Los paquetes se nombran todos: con la lista recortada no se veía si una
            # biblioteca pedida en la consulta se había comprobado o no.
            paquetes = list(dict.fromkeys(f.split("::")[0] for f in objetivo))
            engine.log(f"PASO: Consultando en R la firma real y la ayuda resumida de {len(objetivo)} funciones de "
                       + ", ".join(paquetes))
            firmas = engine.function_signatures(rs, objetivo, temp_dir=folder)
            if firmas:
                documented.update(objetivo[:engine.FIRMAS_MAX])
                context.append(
                    "FIRMAS REALES Y AYUDA RESUMIDA DE LAS FUNCIONES DEL R DE ESTE EQUIPO. "
                    "Consulta el uso, los argumentos y los detalles de la versión instalada: "
                    "usa exactamente estos argumentos y no inventes ninguno que no aparezca, "
                    "aunque lo recuerdes de otra versión del paquete.\n" + firmas)
    context.append("FORMATO OBLIGATORIO: " + RESULT_FORMAT)
    scripts = []
    last_ok, last_output = False, ""
    last_syntax_error = None
    last_api_error = None
    r_attempts, syntax_errors, help_rounds = 0, 0, 0
    fence_asked = False
    calculated = []
    previos = []  # código de los bloques que terminaron sin error
    # Del último intento fallido aún en el contexto: (posición, entradas, resumen). Al llegar el
    # siguiente intento se sustituye por su resumen: reenviar cada fallo superado no aporta nada.
    fallo = None

    def olvidar_fallo():
        nonlocal fallo
        if fallo:
            posicion, entradas, resumen = fallo
            context[posicion:posicion + entradas] = [resumen]
            fallo = None

    def anotar_fallo(entradas, resumen):
        nonlocal fallo
        olvidar_fallo()
        fallo = (len(context), len(entradas), resumen)
        context.extend(entradas)
    # Cada salida de R puede ocupar hasta una cuarta parte del contexto del modelo (unos 4
    # caracteres por token); sin contexto conocido, el límite fijo.
    contexto = getattr(backend, "context_tokens", lambda: None)()
    limite = max(engine.CHAT_R_LIMITE_SALIDA, contexto or 0)
    if contexto:
        engine.log(f"Contexto del modelo: {contexto} tokens; salida de R hasta {limite} caracteres por bloque")

    def finish(answer):
        answer = unfence_tables(answer)
        if calculated and not MARKDOWN_TABLE.search(answer):
            answer += "\n\n### Resultados calculados\n\n" + "\n\n".join(
                format_r_output(output, True) for _, output in calculated)
        if scripts and not last_ok:
            answer += "\n\n### Último error de R\n\n" + format_r_output(last_output, False)
        if last_syntax_error and last_syntax_error not in answer:
            answer += "\n\nEl último bloque R no se ejecutó por un error de sintaxis.\n\n```text\n" + last_syntax_error + "\n```"
        if last_api_error:
            answer += "\n\nEl último bloque R no se ejecutó por incompatibilidades con la API instalada:\n\n" + last_api_error
        return {"answer": answer, "scripts": scripts}

    def incomplete(reason):
        parts = [reason, "El análisis no se ha completado; se conservan las salidas obtenidas."]
        for step, output in calculated:
            parts.append(f"### Resultados calculados (paso {step})\n\n" + format_r_output(output, True))
        if not calculated:
            parts.append("No se obtuvieron resultados válidos de R.")
        if last_syntax_error:
            parts.append("### Último error de sintaxis\n\n```text\n" + last_syntax_error + "\n```")
        return finish("\n\n".join(parts))

    # Seis propuestas R, tres consultas de ayuda y una respuesta final sin ejecución.
    for attempt in range(1, 11):
        final_only = r_attempts >= 6
        system = SYSTEM
        if final_only:
            system += ("\nFASE FINAL: se agotó el presupuesto de ejecución. Responde solo con tablas "
                       "e interpretación de las salidas recibidas, sin bloques R ni consultas AYUDA. "
                       "Indica qué se calculó, qué falló y qué no se pudo estimar; no inventes resultados.")
        engine.log(f"PASO: {'Redactando la interpretación final' if final_only else 'Consultando al endpoint'}"
                   + (f" (consulta {attempt})" if attempt > 1 else "")
                   + f"; {sum(len(c) for c in context)} caracteres de contexto")
        inicio = _time.perf_counter()
        if attempt == 1 and request.get("r_inicial") and enabled and profile and rs:
            # El cálculo de la plantilla no necesita al modelo: se ejecuta ya y el modelo interpreta.
            engine.log("PASO: Calculando directamente en R las tablas de la plantilla")
            # La versión real de R, para que la referencia no lleve un año inventado.
            response = "```r\n" + request["r_inicial"] + "\n" + VERSION_R + "\n```"
        else:
            response = engine.strip_think(backend.chat(system, "\n\n".join(context)))
        if attempt == 1 and getattr(backend, "rb", 0) == MANUAL_REASONING_BUDGET:
            backend.rb = 0
        engine.log(f"PASO: Respuesta recibida en {_time.perf_counter() - inicio:.1f} s "
                   f"({len(response)} caracteres); analizando lo que pide")
        if backend.last_truncated:
            return finish(response + "\n\nRespuesta truncada; aumenta Máx. tokens.")
        topics = re.findall(r"^\s*AYUDA:\s*(.+?)\s*$", response, re.M)
        code = engine.extract_r(response)
        if final_only or not response:
            if code or topics or not response:
                return incomplete("La IA no cerró la interpretación con las salidas disponibles.")
            return finish(response)
        if topics and enabled:
            if help_rounds >= 3:
                return incomplete("Se alcanzó el límite de consultas de ayuda de R.")
            help_rounds += 1
            engine.log("PASO: Consultando la ayuda de R sobre " + ", ".join(topics)[:120])
            help_text = engine.chat_r_help(rs, topics, temp_dir=folder)
            context.append("AYUDA R:\n" + (help_text or "Ayuda no disponible."))
            continue
        # Código R sin cerca ```r: extract_r no lo ve, se mostraría como prosa y el análisis
        # quedaría sin ejecutar. Se pide una sola vez, bien marcado.
        if (not code and enabled and profile and rs and not fence_asked
                and engine.unfenced_r(response)):
            fence_asked = True
            engine.log("PASO: La respuesta traía código R sin marcar; pidiéndolo como bloque ejecutable")
            context.extend(["ASISTENTE:\n" + response,
                            "Ese código R no se ha ejecutado porque llegó sin la cerca de apertura "
                            "```r. Reenvía solo ese bloque, completo, dentro de una "
                            "cerca ```r, sin mezclar la interpretación con el código."])
            continue
        if not code or not enabled:
            if last_syntax_error:
                response = "No se ejecutó el último código R: contenía un error de sintaxis.\n\n" + response
            return finish(response)
        if not profile or not rs:
            return {"answer": "No se ejecutó R: carga datos y comprueba que Rscript está instalado.\n\n"
                              + response, "scripts": scripts}
        if not engine.chat_r_guard(code):
            docs, issues = engine.check_r_calls(rs, code, documented, folder)
            if docs:
                engine.log("PASO: Consultada la ayuda de funciones nuevas antes de ejecutar R")
                context.append("AYUDA RESUMIDA DE FUNCIONES NUEVAS EN R:\n" + docs)
            if issues:
                last_api_error = "\n".join("- " + issue for issue in issues)
                if help_rounds >= 3:
                    return incomplete("Se alcanzó el límite de revisiones de la API de R.")
                help_rounds += 1
                anotar_fallo(["ASISTENTE:\n" + code, "El bloque aún no se ha ejecutado. Corrige estas "
                              "incompatibilidades usando la documentación de R y devuelve un bloque R:\n" + last_api_error],
                             "INTENTO ANTERIOR NO EJECUTADO por incompatibilidades con la API: " + last_api_error[:300])
                continue
        last_api_error = None
        r_attempts += 1
        script = folder / f"analisis_{attempt}.R"
        # El script que se conserva acumula los bloques correctos: se reproduce por sí solo.
        script.write_text(engine.chat_r_script("\n\n".join(previos + [code]), profile), encoding="utf-8")
        engine.log(f"PASO: Ejecutando el bloque {r_attempts} de código R")
        inicio = _time.perf_counter()
        try:
            ok, output = engine.chat_run_r(code, profile, rs, timeout=request.get("timeout", 300),
                                           temp_dir=folder, state=folder / "estado_r.RData", limit=limite)
            engine.log(f"PASO: R terminó en {_time.perf_counter() - inicio:.1f} s; "
                       + ("la salida permanece local" if not request.get("share_output", False)
                          else "enviando sus resultados para interpretarlos" if ok
                          # Sin el motivo en el registro, un bloque rechazado es indiagnosticable:
                          # la carpeta de la operación se borra al terminar la sesión.
                          else "devolviendo el error para que lo corrija: "
                               + " ".join(output.strip().splitlines()[-3:])[:300]))
        except engine.RSyntaxError as exc:
            syntax_errors += 1
            last_syntax_error = str(exc)
            (folder / f"sintaxis_{attempt}.txt").write_text(last_syntax_error, encoding="utf-8")
            if syntax_errors >= 3:
                return finish("No se ejecutó el último código R: sigue conteniendo un error de sintaxis.\n\n"
                              + "```text\n" + last_syntax_error + "\n```")
            # El analizador no evalúa el código: este diagnóstico no contiene salida de los datos.
            anotar_fallo(["ASISTENTE:\n" + code,
                            "ERROR DE SINTAXIS (detectado sin ejecutar ni leer datos):\n" + last_syntax_error,
                            # Reenviar el mismo bloque enorme agota los tres intentos: el error
                            # siempre aparece en una función anónima larga dentro de otra llamada.
                            "Corrige la sintaxis y devuelve únicamente un bloque R completo, más "
                            "corto y simple que el anterior: deja solo lo que falte por calcular, "
                            "parte las funciones anónimas largas en pasos con nombre y revisa las "
                            "llaves y las comas alrededor de la línea indicada. No se ha ejecutado "
                            "este código y no hay resultados que interpretar."],
                         "INTENTO ANTERIOR CON ERROR DE SINTAXIS: " + last_syntax_error[:300])
            continue
        last_syntax_error = None
        syntax_errors = 0
        scripts.append(str(script))
        last_ok, last_output = ok, output
        if ok:
            calculated.append((attempt, output))
            previos.append(code)
        (folder / f"salida_{attempt}.txt").write_text(output, encoding="utf-8")
        # La salida de un script puede incluir filas: no se envía sin consentimiento.
        if not request.get("share_output", False):
            formatted = format_r_output(output, ok)
            return {"answer": ("Resultado de R" if ok else "La ejecución R falló") +
                    ":\n\n" + formatted + "\n\n"
                    "La salida permanece local. Activa su envío si deseas una interpretación por IA.",
                    "scripts": scripts,
                    "context_answer": "Se ejecutó R; la salida se conservó sólo localmente."}
        entradas = ["ASISTENTE:\n" + code,
                    f"SALIDA R ({'OK' if ok else 'ERROR'}):\n{output if ok else recorte_error(output)}",
                    # Sin esta aclaración el modelo cerraba el turno dejando los diagnósticos
                    # anunciados como pendientes: creía que ya no podía enviar más código.
                    "Si falló, devuelve código corregido. Si la petición pide cálculos que esta "
                    "salida todavía no contiene, devuelve otro bloque R con los que falten, "
                    "siempre dentro de una cerca ```r, porque sin ella no se ejecuta: "
                    f"quedan {6 - r_attempts} ejecuciones disponibles. Interpreta la salida sin "
                    "bloque R solo cuando no quede nada por calcular, y entonces no anuncies "
                    "ninguna prueba como pendiente. No inventes cifras."]
        if ok:
            # Un bloque correcto deja el intento fallido anterior en su resumen y su salida completa.
            olvidar_fallo()
            context.extend(entradas)
        else:
            cola = " ".join(output.strip().splitlines()[-3:])[:300]
            anotar_fallo(entradas, f"INTENTO ANTERIOR FALLIDO EN R (bloque {r_attempts}): {cola}")
    raise RuntimeError("No se obtuvo respuesta.")


def worker(request_path: Path) -> int:
    request_path = request_path.resolve()
    folder = request_path.parent
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        action = request["action"]
        if action == "profile":
            result = prepare_data(request, folder)
        elif action == "export_data":
            result = export_data(request, folder)
        elif action == "diagnose":
            result = engine.diagnose_r()
        elif action == "selftest":
            import analisisr_ui as ui
            application = ui.QApplication.instance() or ui.QApplication([])
            window = create_window()
            try:
                application.processEvents()
                result = {"title": window.windowTitle(), "tabs": window.tabs.count(),
                          "templates": window.templates.count() - 1,
                          "guide": (ROOT / "assets" / "guia.html").is_file(),
                          "icon": not window.windowIcon().isNull(),
                          "version": VERSION,
                          "frozen": bool(getattr(sys, "frozen", False)),
                          "r_ready": window.r_ready,
                          "tempdir": tempfile.gettempdir(), "session_folder": str(window.folder),
                          "rscript": engine.find_rscript(),
                          "max_tokens": window.tokens.value(), "timeout": window.timeout.value()}
            finally:
                window.close()
        elif action == "probe":
            result = make_backend(request).probe()
            if result.get("error"):
                raise RuntimeError(result["error"])
        elif action == "descriptives":
            result = local_descriptives(request, folder)
        elif action == "chat":
            with engine.RunLock(request["backend"], request["host"]):
                result = converse(request, folder)
        else:
            raise ValueError("Acción desconocida.")
        write_json(folder / "result.json", result)
        return 0
    except (Exception, SystemExit) as exc:
        write_json(folder / "result.json", {"error": str(exc)})
        return 1
    finally:
        write_json(folder / "manifest.json", {
            "schema": "analizar.operation/1",
            "artifacts": {path.name: {"sha256": engine.sha256_file(path)}
                          for path in sorted(folder.iterdir())
                          if path.is_file() and path.name != "manifest.json"},
        })


def create_window():
    import analisisr_ui as ui

    class Window(ui.QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle("AnalizaR Desktop — Estadística con lenguaje natural")
            self.setWindowIcon(ui.QIcon(str(ROOT / "assets" / "analizar.ico")))
            self.resize(1200, 850)
            self.workspace = SessionWorkspace()
            self.folder = self.workspace.folder
            self.profile = None
            self.history = []
            self.proc = None
            self.closing = False
            self.job = 0
            self.r_ready = False
            self.r_diagnosis = []
            self.tabs = ui.QTabWidget()
            self.setCentralWidget(self.tabs)
            self.build_environment()
            self.build_data()
            self.build_endpoints()
            self.build_chat()
            # Sin R no hay cálculo posible: todo lo demás espera a que se detecte.
            self.r_pages = [self.data_page, self.endpoint_page, self.chat_page]
            self.locked_pages = [self.environment_page, self.data_page, self.endpoint_page]
            file_menu = self.menuBar().addMenu("Archivo")
            self.session_actions = []
            for label, shortcut, handler in (
                    ("Guardar sesión…", "Ctrl+S", self.save_session),
                    ("Abrir sesión…", "Ctrl+O", self.open_session),
                    ("Exportar informe a Word…", "Ctrl+Shift+E", self.export_word)):
                action = file_menu.addAction(label)
                action.setShortcut(ui.QKeySequence(shortcut))
                action.triggered.connect(handler)
                self.session_actions.append(action)
            help_action = ui.QAction("Guía de AnalizaR Desktop", self)
            help_action.setObjectName("help_guide")
            help_action.setShortcut(ui.QKeySequence("F1"))
            help_action.triggered.connect(self.open_help)
            help_menu = self.menuBar().addMenu("Ayuda")
            help_menu.addAction(help_action)
            self.diagnose_action = help_menu.addAction("Diagnóstico de R y paquetes")
            self.diagnose_action.triggered.connect(lambda: self.start("diagnose", {}, self.show_diagnosis))
            about_menu = self.menuBar().addMenu("Acerca de")
            about_action = about_menu.addAction("Acerca de AnalizaR Desktop…", self.show_about)
            about_action.setObjectName("about_app")
            # Indicador de actividad en el propio mensaje de la barra, donde se mira: sin él, un
            # cálculo largo de R parecía un programa colgado.
            self.spinner_timer = ui.QTimer(self)
            self.spinner_timer.timeout.connect(self.tick_spinner)
            self.busy_since = None
            self.load_endpoint()
            self.statusBar().showMessage(f"Sesión local: {self.folder}")
            self.update_r_state()
            # Con R listo, el primer paso útil es cargar datos; sin R se queda en Entorno R.
            if self.r_ready:
                self.tabs.setCurrentWidget(self.data_page)

        def build_environment(self):
            page = ui.QWidget()
            layout = ui.QVBoxLayout(page)
            self.r_state = ui.QLabel()
            self.r_state.setWordWrap(True)
            self.r_state.setTextInteractionFlags(ui.Qt.TextSelectableByMouse)
            layout.addWidget(self.r_state)
            row = ui.QHBoxLayout()
            self.r_home = ui.QLineEdit(engine.configured_r_home())
            self.r_home.setPlaceholderText("Carpeta de R, solo si no se detecta automáticamente "
                                           "(por ejemplo C:/Program Files/R/R-4.6.1)")
            browse = ui.QPushButton("Examinar…")
            browse.clicked.connect(self.browse_r_home)
            detect = ui.QPushButton("Volver a detectar")
            detect.clicked.connect(self.refresh_r)
            self.r_check = ui.QPushButton("Comprobar R y paquetes")
            self.r_check.clicked.connect(lambda: self.start("diagnose", {}, self.show_diagnosis))
            row.addWidget(self.r_home, 1)
            row.addWidget(browse)
            row.addWidget(detect)
            row.addWidget(self.r_check)
            layout.addLayout(row)
            self.r_packages = ui._table(["Paquete", "Estado", "Versión"])
            layout.addWidget(self.r_packages, 1)
            self.r_install = ui.QPlainTextEdit()
            self.r_install.setReadOnly(True)
            self.r_install.setMaximumHeight(110)
            layout.addWidget(self.r_install)
            self.environment_page = page
            self.tabs.addTab(page, "1 · Entorno R")

        def browse_r_home(self):
            folder = ui.QFileDialog.getExistingDirectory(self, "Carpeta de instalación de R",
                                                         self.r_home.text() or "C:/Program Files/R")
            if folder:
                self.r_home.setText(folder)
                self.refresh_r()

        def refresh_r(self):
            """Guarda la ruta indicada y vuelve a detectar R sin cerrar la aplicación."""
            chosen = self.r_home.text().strip()
            if chosen and not engine.rscript_in(chosen):
                ui.QMessageBox.warning(self, "Entorno R",
                                       f"No se encuentra {engine.RSCRIPT_NAME} en la carpeta bin de:\n{chosen}")
                return
            try:
                engine.save_r_home(chosen)
            except OSError as exc:
                ui.QMessageBox.warning(self, "Entorno R", f"No se pudo guardar la ruta: {exc}")
                return
            self.update_r_state()

        def update_r_state(self):
            """Aplica el estado de R: sin Rscript no se habilita ninguna otra pestaña."""
            rscript = engine.find_rscript()
            self.r_ready = bool(rscript)
            for page in self.r_pages:
                page.setEnabled(self.r_ready)
            for index in range(self.tabs.count()):
                self.tabs.setTabEnabled(index, self.tabs.widget(index) is self.environment_page or self.r_ready)
            if self.r_ready:
                self.r_state.setText(
                    f"R detectado.\nRscript: {rscript}\n"
                    "Pulsa «Comprobar R y paquetes» para ver la versión y los paquetes instalados.")
                # Si antes faltaba R, la tabla y el aviso de instalación ya no describen el estado.
                if self.r_packages.rowCount() and self.r_packages.item(0, 1).text() == "R no detectado":
                    self.r_packages.setRowCount(0)
                    self.r_install.clear()
                self.statusBar().showMessage(f"Sesión local: {self.folder}")
                return
            required = [name for name in engine.DIAGNOSTIC_PACKAGES if name != "stats"]
            self.r_state.setText(
                "No se ha detectado R, y AnalizaR Desktop no puede funcionar sin él: todos los "
                "procedimientos estadísticos se calculan en R y no hay alternativa en Python.\n\n"
                "Instala R 4.x desde https://cran.r-project.org y, dentro de R, los paquetes "
                "que figuran abajo. Si ya lo tienes en una ruta poco habitual, indícala aquí "
                "y pulsa «Volver a detectar».")
            self.r_packages.setRowCount(len(required))
            for row, name in enumerate(required):
                for col, text in enumerate((name, "R no detectado", "—")):
                    self.r_packages.setItem(row, col, ui.QTableWidgetItem(text))
            self.r_install.setPlainText(
                "Paquetes requeridos. En una consola de R, fuera de AnalizaR Desktop:\n"
                "install.packages(c(" + ", ".join(json.dumps(name) for name in required) + "))")
            self.statusBar().showMessage("Sin R: instala R y sus paquetes para poder trabajar.")

        def build_data(self):
            page = ui.QWidget()
            layout = ui.QVBoxLayout(page)
            row = ui.QHBoxLayout()
            self.data = ui.QLineEdit()
            self.data.setPlaceholderText("CSV, Excel, SPSS, Stata o SAS")
            browse = ui.QPushButton("Importar…")
            browse.clicked.connect(self.browse)
            self.recent = ui.QPushButton("Abrir reciente")
            self.recent_menu = ui.QMenu(self.recent)
            self.recent.setMenu(self.recent_menu)
            self.recent_menu.aboutToShow.connect(self.refresh_recent)
            self.refresh_recent()
            row.addWidget(self.data, 1)
            row.addWidget(browse)
            row.addWidget(self.recent)
            layout.addLayout(row)
            # La columna de etiquetas va al final: el resto del código accede por posición.
            self.table = ui._table(["Usar / Variable", "Tipo", "Ausentes", "Media", "DE", "Etiquetas de valores",
                                   "Etiqueta de la variable", "Valores perdidos"])
            # Solo la etiqueta de la variable es editable: el resto de celdas lo impide con sus banderas.
            self.table.setEditTriggers(ui.QAbstractItemView.DoubleClicked | ui.QAbstractItemView.EditKeyPressed
                                       | ui.QAbstractItemView.AnyKeyPressed)
            self.preview = ui._table([])
            self.views = ui.QTabWidget()
            self.views.setObjectName("data_views")
            self.views.addTab(self.table, "Vista de variables")
            self.views.addTab(self.preview, "Vista previa de datos")
            self.views.currentChanged.connect(lambda _: self.refresh_preview())
            layout.addWidget(self.views, 1)
            self.value_labels = {}
            self.missing_values = {}
            self.global_missing = None
            self.recode = ui.QPlainTextEdit()
            self.recode.setPlaceholderText("Recodificación, una regla por línea:\nx2 = invertir 1..5\n"
                                           "grupo = 1,2 -> 1; 3,4 -> 2; resto -> NA")
            self.recode.setMaximumHeight(100)
            layout.addWidget(self.recode)
            self.collapse = ui.QSpinBox()
            self.collapse.setRange(0, 10000)
            self.collapse.setPrefix("Fusionar categorías ordinales con menos de: ")
            self.collapse.setSpecialValueText("Sin fusión de categorías")
            layout.addWidget(self.collapse)
            acciones = ui.QHBoxLayout()
            apply_button = ui.QPushButton("Aplicar tratamiento y selección")
            apply_button.clicked.connect(self.apply_data)
            self.global_missing_button = ui.QPushButton("Valores perdidos globales…")
            self.global_missing_button.setObjectName("global_missing")
            self.global_missing_button.setToolTip("Hasta 5 códigos que cuentan como ausentes en todas las variables.")
            self.global_missing_button.clicked.connect(self.edit_global_missing)
            self.save_data_button = ui.QPushButton("Guardar como…")
            self.save_data_button.setObjectName("save_data_as")
            self.save_data_button.setToolTip("Copia de los datos con los cambios aplicados, en CSV, SPSS o Stata.")
            self.save_data_button.clicked.connect(self.save_data_as)
            acciones.addWidget(apply_button)
            acciones.addWidget(self.global_missing_button)
            acciones.addWidget(self.save_data_button)
            acciones.addStretch()
            layout.addLayout(acciones)
            hint = ui.QLabel("Las transformaciones afectan a una copia. Los originales se conservan. "
                            "Aplicar limpia el chat para evitar mezclar resultados de datos diferentes.")
            hint.setWordWrap(True)
            layout.addWidget(hint)
            self.data_page = page
            self.tabs.addTab(page, "2 · Datos")

        def build_endpoints(self):
            page = ui.QWidget()
            form = ui.QFormLayout(page)
            form.setFormAlignment(ui.Qt.AlignTop)
            self.provider = ui.QComboBox()
            for kind, defaults in engine.PROVIDERS.items():
                if kind != "none":
                    self.provider.addItem(defaults["label"], kind)
            self.host = ui.QLineEdit()
            self.model = ui.QLineEdit()
            self.key = ui.QLineEdit()
            self.key.setEchoMode(ui.QLineEdit.Password)
            self.key.setPlaceholderText("Clave nueva; vacío conserva la guardada o usa el entorno")
            self.tokens = ui.QSpinBox()
            self.tokens.setRange(256, 200000)
            self.tokens.setValue(64000)
            self.timeout = ui.QSpinBox()
            self.timeout.setRange(10, 3600)
            self.timeout.setValue(300)
            self.timeout.setSuffix(" s")
            for label, widget in (("Proveedor", self.provider), ("URL base", self.host),
                                  ("Modelo", self.model), ("API key", self.key),
                                  ("Máx. tokens", self.tokens), ("Tiempo por operación", self.timeout)):
                form.addRow(label, widget)
            form.addRow("Razonamiento en la prueba", ui.QLabel("Desactivado · presupuesto 0 (fijo)"))
            save = ui.QPushButton("Guardar endpoint y clave cifrada")
            save.clicked.connect(self.save_endpoint)
            probe = ui.QPushButton("Probar conexión")
            probe.clicked.connect(lambda: self.start("probe", self.endpoint(), self.show_probe))
            actions = ui.QHBoxLayout()
            actions.addWidget(save)
            actions.addWidget(probe)
            actions.addStretch()
            form.addRow(actions)
            self.probe_result = ui.QPlainTextEdit()
            self.probe_result.setReadOnly(True)
            self.probe_result.setPlaceholderText("Pulsa Probar conexión para comprobar el endpoint y el modelo.")
            self.probe_result.setMinimumHeight(140)
            self.probe_result.setMaximumHeight(220)
            form.addRow("Resultado", self.probe_result)
            note = ui.QLabel("Los perfiles cifrados son propios de AnalizaR Desktop. Selecciona un modelo "
                            "que permita desactivar el razonamiento. Cambiar de endpoint limpia la conversación.")
            note.setWordWrap(True)
            form.addRow(note)
            self.provider.currentIndexChanged.connect(self.load_endpoint)
            self.host.textChanged.connect(self.clear_chat)
            self.model.textChanged.connect(self.clear_chat)
            for field in (self.host, self.model, self.key):
                field.textChanged.connect(self.probe_result.clear)
            self.endpoint_page = page
            self.tabs.addTab(page, "3 · Endpoints IA")

        def build_chat(self):
            page = ui.QWidget()
            layout = ui.QVBoxLayout(page)
            self.chat = ui.QTextBrowser()
            self.chat.setObjectName("ai_response")
            self.txt_chat = self.chat
            self.chat.setOpenExternalLinks(False)
            zoom = ui.QHBoxLayout()
            zoom.addStretch()
            for label, description, change in (
                ("A−", "Disminuir el tamaño de letra de la salida", self.chat.zoomOut),
                ("A+", "Aumentar el tamaño de letra de la salida", self.chat.zoomIn),
            ):
                button = ui.QPushButton(label)
                button.setAccessibleName(description)
                button.setToolTip(description)
                button.clicked.connect(lambda checked=False, change=change: change())
                zoom.addWidget(button)
            layout.addLayout(zoom)
            layout.addWidget(self.chat, 1)
            self.question = ui.PromptEdit()
            self.question.variables_requested.connect(self.insert_variables)
            self.question.setObjectName("ai_prompt")
            self.question.setPlaceholderText("Escribe tu consulta. Usa @ para insertar variables del dataset.")
            self.question.setMaximumHeight(95)
            templates = ui.QHBoxLayout()
            self.templates = ui.QComboBox()
            self.templates.addItem("Seleccionar plantilla…")
            self.templates.addItems(TEMPLATES)
            use_template = ui.QPushButton("Usar plantilla")
            use_template.clicked.connect(self.use_template)
            templates.addWidget(self.templates)
            templates.addWidget(use_template)
            templates.addStretch()
            layout.addLayout(templates)
            # Qué hace la plantilla elegida, con enlace a su entrada de la guía.
            self.template_hint = ui.QLabel()
            self.template_hint.setObjectName("template_hint")
            self.template_hint.setWordWrap(True)
            self.template_hint.setTextFormat(ui.Qt.RichText)
            self.template_hint.linkActivated.connect(lambda _: self.open_help())
            self.template_hint.hide()
            self.descripciones = descripciones_plantillas()
            self.templates.currentTextChanged.connect(self.show_template_hint)
            layout.addWidget(self.template_hint)
            layout.addWidget(self.question)
            self.run_r = ui.QCheckBox("Ejecutar el R generado en este equipo")
            self.run_r.setChecked(True)
            self.run_r.setToolTip("El código generado se ejecuta con tus permisos. El filtro de "
                                 "operaciones de AnalizaR Desktop no es un aislamiento de seguridad.")
            self.show_code = ui.QCheckBox("Mostrar código R")
            self.show_code.setToolTip("Añade al final de la respuesta el último script R ejecutado.")
            budget_label = f"{MANUAL_REASONING_BUDGET:,}".replace(",", ".")
            self.manual_reasoning = ui.QCheckBox(f"Razonamiento manual (máx. {budget_label} tokens)")
            self.manual_reasoning.setToolTip("Disponible con Local (llama-server). Aplica a la primera llamada "
                                             "de cada consulta escrita a mano.")
            self.share = ui.QCheckBox()
            self.share.setToolTip("Si la activas, el proveedor recibe la salida de R, que puede contener datos.")
            self.host.textChanged.connect(lambda: self.share.setChecked(False))
            execution = ui.QHBoxLayout()
            execution.addWidget(self.run_r)
            execution.addWidget(self.show_code)
            execution.addWidget(self.manual_reasoning)
            execution.addStretch()
            layout.addLayout(execution)
            layout.addWidget(self.share)
            row = ui.QHBoxLayout()
            self.send = ui.QPushButton("Enviar")
            self.send.clicked.connect(self.send_chat)
            clear = ui.QPushButton("Limpiar conversación")
            clear.clicked.connect(self.clear_chat)
            self.cancel = ui.QPushButton("Cancelar")
            self.cancel.setEnabled(False)
            self.cancel.clicked.connect(lambda: self.proc.kill() if self.proc else None)
            files = ui.QPushButton("Abrir archivos de sesión")
            files.clicked.connect(lambda: ui.QDesktopServices.openUrl(ui.QUrl.fromLocalFile(str(self.folder))))
            self.export_button = ui.QPushButton("Exportar a Word")
            self.export_button.clicked.connect(self.export_word)
            for button in (self.send, clear, self.cancel, files, self.export_button):
                row.addWidget(button)
            row.addStretch()
            layout.addLayout(row)
            self.log = ui.QPlainTextEdit()
            self.log.setReadOnly(True)
            self.log.setMaximumHeight(120)
            layout.addWidget(self.log)
            note = ui.QLabel("El endpoint recibe el diccionario sin filas. El texto que escribas y, "
                            "si lo autorizas, las salidas R también se envían. Resultados sin auditoría automática.")
            note.setWordWrap(True)
            layout.addWidget(note)
            ui.QShortcut(ui.QKeySequence("Ctrl+Return"), self.question, self.send_chat)
            self.chat_page = page
            self.tabs.addTab(page, "4 · Chat y R")
            self.clear_chat()

        def insert_variables(self):
            if not self.profile:
                self.question.insertPlainText("@")
                self.statusBar().showMessage("Importa un dataset para seleccionar sus variables con @.")
                return
            cursor = self.question.textCursor()
            popup = ui.QDialog(self.question, ui.Qt.Popup)
            popup.setWindowTitle("Variables del dataset")
            popup.resize(340, 320)
            layout = ui.QVBoxLayout(popup)
            layout.addWidget(ui.QLabel("Selecciona una o varias variables"))
            variables = ui.QListWidget()
            variables.addItems([column["column"] for column in self.profile["columns"]])
            variables.setSelectionMode(ui.QAbstractItemView.MultiSelection)
            layout.addWidget(variables)
            buttons = ui.QDialogButtonBox(ui.QDialogButtonBox.Ok | ui.QDialogButtonBox.Cancel)
            buttons.button(ui.QDialogButtonBox.Ok).setText("Insertar variables")
            buttons.button(ui.QDialogButtonBox.Ok).setEnabled(False)
            variables.itemSelectionChanged.connect(lambda: buttons.button(ui.QDialogButtonBox.Ok).setEnabled(
                bool(variables.selectedItems())))
            buttons.accepted.connect(popup.accept)
            buttons.rejected.connect(popup.reject)
            layout.addWidget(buttons)
            position = self.question.mapToGlobal(self.question.cursorRect().bottomLeft())
            available = self.screen().availableGeometry()
            position.setX(max(available.left(), min(position.x(), available.right() - popup.width())))
            position.setY(max(available.top(), min(position.y(), available.bottom() - popup.height())))
            popup.move(position)
            if popup.exec() == ui.QDialog.Accepted:
                cursor.insertText(", ".join(item.text() for item in variables.selectedItems()))
                self.question.setTextCursor(cursor)
            self.question.setFocus()

        def use_template(self):
            if self.proc or self.templates.currentText() not in TEMPLATES:
                return
            if not self.profile:
                ui.QMessageBox.information(self, "Usar plantilla", "Importa tus datos para seleccionar sus variables.")
                return
            try:
                current = self.data_request()
            except ValueError as exc:
                ui.QMessageBox.information(self, "Usar plantilla", str(exc))
                return
            if current != self.applied_request:
                ui.QMessageBox.information(self, "Usar plantilla", "Aplica el tratamiento y la selección de variables antes de usar una plantilla.")
                return
            name = self.templates.currentText()
            text = TEMPLATES[name]
            # Un campo repetido en el prompt es un solo campo del formulario: sin esto la
            # plantilla de mediación pedía cuatro veces cada variable y solo contaba la última.
            fields = list(dict.fromkeys(re.findall(r"\[([^\]]+)\]", text)))
            columns = [c["column"] for c in self.profile["columns"]]
            # Campos cuyas opciones son pruebas, no columnas: el código entre paréntesis
            # es el valor exacto que espera MVN.
            opciones = {
                "pruebas_multivariantes": ["Mardia (mardia)", "Henze-Zirkler (hz)",
                                           "Henze-Wagner (hw)", "Royston (royston)",
                                           "Doornik-Hansen (doornik_hansen)", "Energía (energy)"],
                "pruebas_univariantes": ["Shapiro-Wilk (SW)", "Shapiro-Francia (SF)",
                                         "Anderson-Darling (AD)", "Cramér-von Mises (CVM)",
                                         "Lilliefors (Lillie)"],
                "adicionales": ["Análisis de dominancia", "Test de supresión"],
            }
            labels = {"variables": "Variables del análisis", "grupo": "Variable de agrupación",
                      "puntuación": "Variable a comparar", "antes": "Medida antes", "después": "Medida después",
                      "variable_1": "Primera variable", "variable_2": "Segunda variable",
                      "respuesta": "Variable dependiente", "predictores": "Variables predictoras", "ítems": "Ítems de la escala",
                      "filas": "Variable de filas", "columnas": "Variable de columnas", "capa": "Variable de capa (opcional)",
                      "covariables": "Covariables cuantitativas", "exposición": "Exposición (opcional)",
                      "predictor": "Variable independiente", "mediador": "Variable mediadora",
                      "moderador": "Variable moderadora", "agrupamiento": "Agrupación de nivel superior",
                      "medidas": "Medidas repetidas", "evaluaciones": "Columnas de evaluaciones",
                      "tiempo": "Tiempo hasta el evento", "evento": "Evento (1 = ocurre, 0 = censurado)",
                      "factores": "Variables latentes e indicadores",
                      "pruebas_multivariantes": "Pruebas multivariantes",
                      "pruebas_univariantes": "Pruebas univariantes",
                      "referencia": "Categoría de referencia de la respuesta",
                      "orden": "Orden de las categorías, de menor a mayor",
                      "adicionales": "Análisis adicionales (opcionales)"}

            def categorias(columna):
                """Categorías conocidas en el perfil: niveles nominales o categorías ordinales."""
                c = next((c for c in self.profile["columns"] if c["column"] == columna), {})
                valores = c.get("categories") or c.get("levels") or []
                return [engine._fmt_num(v) if isinstance(v, float) else str(v) for v in valores]
            dialog = ui.QDialog(self)
            dialog.setWindowTitle("Preparar consulta: " + name)
            dialog.resize(560, 400)
            form = ui.QFormLayout(dialog)
            explanation = ui.QLabel("Elige las variables de tus datos.")
            explanation.setWordWrap(True)
            form.addRow(explanation)
            if name == "Descriptivos":
                local = ui.QCheckBox("Ejecutar en R sin IA")
                local.setChecked(True)
                form.addRow(local)
            widgets = {}
            for field in fields:
                if field in opciones:
                    widget = ui.QListWidget()
                    widget.setSelectionMode(ui.QAbstractItemView.NoSelection)
                    for texto in opciones[field]:
                        casilla = ui.QListWidgetItem(texto)
                        casilla.setFlags((casilla.flags() | ui.Qt.ItemIsUserCheckable)
                                         & ~ui.Qt.ItemIsSelectable)
                        casilla.setCheckState(ui.Qt.Unchecked)
                        widget.addItem(casilla)
                elif field == "factores":
                    widget = ui.FactorBuilder(columns)
                elif field in ("variables", "predictores", "ítems", "covariables", "medidas", "evaluaciones"):
                    widget = ui.QListWidget()
                    widget.addItems(columns)
                    widget.setSelectionMode(ui.QAbstractItemView.MultiSelection)
                elif field == "orden":
                    widget = ui.QLineEdit()
                    widget.setPlaceholderText("Elige antes la variable dependiente; categorías separadas por comas")
                elif field == "referencia":
                    widget = ui.QComboBox()
                    widget.addItem("Elige antes la variable dependiente…")
                else:
                    widget = ui.QComboBox()
                    widget.addItem("Sin agrupar" if name == "Descriptivos" and field == "grupo" else
                                   "Sin exposición (modelar recuentos)" if field == "exposición" else
                                   "Sin capa (tabla de dos variables)" if field == "capa" else "Selecciona una variable…")
                    widget.addItems(columns)
                widget.setObjectName(field)
                widgets[field] = widget
                form.addRow(labels[field], widget)
            # La referencia y el orden dependen de la variable dependiente elegida.
            if "respuesta" in widgets and ("referencia" in widgets or "orden" in widgets):
                def respuesta_elegida(_):
                    respuesta = widgets["respuesta"]
                    cats = categorias(respuesta.currentText()) if respuesta.currentIndex() > 0 else []
                    if "referencia" in widgets:
                        # Sin categorías conocidas, la referencia se escribe a mano.
                        referencia = widgets["referencia"]
                        referencia.clear()
                        referencia.setEditable(not cats and respuesta.currentIndex() > 0)
                        if referencia.isEditable():
                            referencia.lineEdit().setPlaceholderText("Escribe la categoría de referencia")
                        else:
                            referencia.addItem("Selecciona la categoría de referencia…" if cats
                                               else "Elige antes la variable dependiente…")
                            referencia.addItems(cats)
                    if "orden" in widgets:
                        widgets["orden"].setText(", ".join(cats))
                widgets["respuesta"].currentIndexChanged.connect(respuesta_elegida)
            # La variable dependiente no se ofrece como predictora.
            if "respuesta" in widgets and "predictores" in widgets:
                def excluir_respuesta(_):
                    respuesta = widgets["respuesta"]
                    elegida = respuesta.currentText() if respuesta.currentIndex() > 0 else None
                    lista = widgets["predictores"]
                    for i in range(lista.count()):
                        item = lista.item(i)
                        fuera = item.text() == elegida
                        item.setFlags(item.flags() & ~ui.Qt.ItemIsEnabled if fuera
                                      else item.flags() | ui.Qt.ItemIsEnabled)
                        if fuera:
                            item.setSelected(False)
                widgets["respuesta"].currentIndexChanged.connect(excluir_respuesta)
            buttons = ui.QDialogButtonBox(ui.QDialogButtonBox.Ok | ui.QDialogButtonBox.Cancel)
            buttons.button(ui.QDialogButtonBox.Ok).setText("Ejecutar análisis")
            selections = {}

            def accept():
                for field, widget in widgets.items():
                    chosen = ([widget.item(i).text() for i in range(widget.count())
                               if widget.item(i).checkState() == ui.Qt.Checked] if field in opciones
                              else [widget.text()] if isinstance(widget, ui.FactorBuilder) and widget.factors
                              else [] if isinstance(widget, ui.FactorBuilder)
                              else [item.text() for item in widget.selectedItems()] if isinstance(widget, ui.QListWidget)
                              else ([widget.text().strip()] if widget.text().strip() else []) if isinstance(widget, ui.QLineEdit)
                              else ([widget.currentText().strip()] if widget.currentText().strip() else [])
                              if isinstance(widget, ui.QComboBox) and widget.isEditable()
                              else ([widget.currentText()] if widget.currentIndex() > 0 else []))
                    if not chosen and field == "factores":
                        ui.QMessageBox.information(dialog, "Completar selección",
                                                   "Define al menos una variable latente y pulsa "
                                                   "Añadir variable latente.")
                        return
                    if not chosen and not (name == "Descriptivos" and field == "grupo" or field in ("exposición", "capa", "adicionales")):
                        ui.QMessageBox.information(dialog, "Completar selección", "Selecciona: " + labels[field])
                        return
                    selections[field] = chosen
                for first, second in (("puntuación", "grupo"), ("antes", "después"),
                                      ("variable_1", "variable_2"), ("filas", "columnas"),
                                      ("filas", "capa"), ("columnas", "capa"),
                                      ("predictor", "mediador"), ("predictor", "moderador"),
                                      ("respuesta", "predictor"), ("respuesta", "mediador"),
                                      ("respuesta", "moderador"), ("tiempo", "evento")):
                    if first in selections and second in selections and selections[first] == selections[second]:
                        ui.QMessageBox.information(dialog, "Completar selección", "Elige variables distintas para cada campo.")
                        return
                if ("respuesta" in selections and "predictores" in selections
                        and selections["respuesta"][0] in selections["predictores"]):
                    ui.QMessageBox.information(dialog, "Completar selección", "La variable dependiente no puede ser también predictora.")
                    return
                if "covariables" in selections and any(value in selections["covariables"]
                                                       for value in selections["puntuación"] + selections["grupo"]):
                    ui.QMessageBox.information(dialog, "Completar selección", "Las covariables deben ser distintas de la respuesta y del grupo.")
                    return
                multiples = [f for f in ("variables", "predictores", "ítems", "covariables",
                                         "medidas", "evaluaciones") if f in selections]
                for single in ("grupo", "agrupamiento", "tiempo", "evento", "predictor",
                               "mediador", "moderador", "respuesta", "puntuación"):
                    elegido = selections.get(single) or []
                    if elegido and any(elegido[0] in selections[f] for f in multiples):
                        ui.QMessageBox.information(dialog, "Completar selección",
                                                   labels[single] + " no puede estar también entre las "
                                                   "variables analizadas.")
                        return
                if selections.get("exposición") and selections["exposición"][0] in selections["respuesta"] + selections["predictores"]:
                    ui.QMessageBox.information(dialog, "Completar selección", "La exposición debe ser distinta de la respuesta y de los predictores.")
                    return
                if "ítems" in selections and len(selections["ítems"]) < 2:
                    ui.QMessageBox.information(dialog, "Completar selección", "Selecciona al menos dos ítems.")
                    return
                if selections.get("orden"):
                    orden = [c.strip() for c in selections["orden"][0].split(",") if c.strip()]
                    conocidas = categorias(selections["respuesta"][0])
                    if len(set(orden)) != len(orden) or (conocidas and sorted(orden) != sorted(conocidas)):
                        ui.QMessageBox.information(dialog, "Completar selección",
                                                   "El orden debe contener una vez cada categoría observada"
                                                   + (": " + ", ".join(conocidas) if conocidas else "") + ".")
                        return
                    selections["orden"] = [", ".join(orden)]
                field, minimum = {"Análisis clúster": ("variables", 2),
                                  "Análisis factorial exploratorio": ("variables", 3),
                                  "Ausentes e imputación múltiple": ("variables", 2),
                                  "ANOVA de medidas repetidas": ("medidas", 2),
                                  "Acuerdo entre evaluaciones": ("evaluaciones", 2),
                                  "Correlación": ("variables", 2),
                                  "Normalidad": ("variables", 2)}.get(name, (None, 0))
                if field and len(selections[field]) < minimum:
                    ui.QMessageBox.information(dialog, "Completar selección",
                                               f"Selecciona al menos {minimum}: " + labels[field])
                    return
                dialog.accept()

            buttons.accepted.connect(accept)
            buttons.rejected.connect(dialog.reject)
            form.addRow(buttons)
            if dialog.exec() == ui.QDialog.Accepted:
                if name == "Descriptivos" and local.isChecked():
                    label = "Descriptivos en R sin IA"
                    request = {"profile": self.profile, "variables": selections["variables"],
                               "group": next(iter(selections["grupo"]), None), "timeout": self.timeout.value()}
                    show_code = self.show_code.isChecked()
                    ui.render_chat(self.chat, "Tú", label)
                    self.start("descriptives", request, lambda result: self.answered(
                        label, result, show_code, local=True))
                    return
                if name == "Descriptivos" and not selections["grupo"]:
                    text = text.replace(" por [grupo]", "")
                if "capa" in selections and not selections["capa"]:
                    text = text.replace(", estratificada por [capa]", "")
                if "adicionales" in selections and not selections["adicionales"]:
                    text = re.sub(r" Análisis adicionales elegidos por el usuario: \[adicionales\][^.]*\.", "", text)
                # Un corchete que no sea un campo se deja intacto: antes lanzaba KeyError
                # dentro del slot de Qt y la consulta se quedaba vacía sin explicación.
                text = re.sub(r"\[([^\]]+)\]",
                              lambda m: (", ".join(selections[m[1]]) or "no especificada")
                              if m[1] in selections else m[0], text)
                # El prompt no pasa por el cuadro de consulta: se envía directamente.
                self.send_chat(text.strip(), name, llamada_inicial(name, selections))

        def save_session(self):
            if self.proc:
                return
            name, _ = ui.QFileDialog.getSaveFileName(self, "Guardar sesión", "sesion.analizar",
                                                    "Sesión AnalizaR Desktop (*.analizar)")
            if not name:
                return
            try:
                import analisisr_session as sessions
                columns = []
                for row in range(self.table.rowCount()):
                    columns.append({"column": self.table.item(row, 0).text(),
                                    "class": self.table.cellWidget(row, 1).currentText(),
                                    "n_missing": self.table.item(row, 2).text(),
                                    "mean": self.table.item(row, 3).text(), "sd": self.table.item(row, 4).text()})
                state = {"profile": self.profile, "history": self.history,
                         "table_profile": dict(self.profile, columns=columns) if self.profile else None,
                         "data_request": self.data_request() if self.profile else None,
                         "applied_request": getattr(self, "applied_request", None),
                         "endpoint": self.endpoint(), "question": self.question.toPlainText(),
                         "show_code": self.show_code.isChecked(),
                         "job": self.job}
                path = Path(name).with_suffix(".analizar")
                self.workspace.restore()
                sessions.save_session(path, self.folder, state)
                self.statusBar().showMessage(f"Sesión guardada: {path}")
            except Exception as exc:
                ui.QMessageBox.warning(self, "Guardar sesión", str(exc))
            finally:
                self.clean_temporaries()

        def open_session(self):
            if self.proc:
                return
            # .analisisr es la extensión del nombre anterior: se sigue abriendo.
            name, _ = ui.QFileDialog.getOpenFileName(self, "Abrir sesión", "",
                                                     "Sesión AnalizaR Desktop (*.analizar *.analisisr)")
            if not name:
                return
            if (self.history or self.profile or self.question.toPlainText().strip()) and ui.QMessageBox.question(
                    self, "Abrir sesión", "¿Abrir otra sesión? Guarda antes la actual si deseas conservarla.",
                    ui.QMessageBox.Yes | ui.QMessageBox.No, ui.QMessageBox.No) != ui.QMessageBox.Yes:
                return
            candidate = None
            try:
                import analisisr_session as sessions
                candidate = SessionWorkspace()
                folder = candidate.folder
                state = sessions.load_session(Path(name), folder)
                profile = state.get("profile")
                if profile and not Path(profile.get("data_for_r") or profile["file"]).is_file():
                    raise ValueError("La copia de datos de la sesión no está disponible.")
                self.key.clear()
                self.workspace.close()
                self.workspace = candidate
                self.folder = folder
                self.profile = None
                self.table.setRowCount(0)
                self.data.clear()
                self.recode.clear()
                self.collapse.setValue(0)
                if profile:
                    self.loaded(state.get("table_profile") or profile)
                    self.profile = profile
                    treatment = state["data_request"]
                    keep = treatment["keep"]
                    for row in range(self.table.rowCount()):
                        self.table.item(row, 0).setCheckState(
                            ui.Qt.Checked if self.table.item(row, 0).text() in keep else ui.Qt.Unchecked)
                    self.recode.setPlainText(treatment.get("recode", ""))
                    self.value_labels = dict(treatment.get("value_labels") or {})
                    self.missing_values = {k: list(v) for k, v in (treatment.get("missing_values") or {}).items()}
                    self.global_missing = (list(treatment["global_missing"]) if "global_missing" in treatment
                                           else self.global_missing)
                    for row in range(self.table.rowCount()):
                        self.update_labels_button(self.table.item(row, 0).text())
                        self.update_missing_button(self.table.item(row, 0).text())
                    self.update_missing_button(None)
                    self.collapse.setValue(treatment.get("collapse", 0))
                self.applied_request = state.get("applied_request")
                self.job = int(state.get("job", 0))
                self.history = state.get("history", [])
                self.chat.clear()
                for turn in self.history:
                    ui.render_chat(self.chat, "Tú" if turn["role"] == "user" else "AnalizaR Desktop", turn["content"])
                self.question.setPlainText(state.get("question", ""))
                self.show_code.setChecked(state.get("show_code", False))
                self.statusBar().showMessage("Sesión abierta. Se mantienen el endpoint y las opciones de ejecutar R y enviar su salida.")
            except Exception as exc:
                ui.QMessageBox.warning(self, "Abrir sesión", str(exc))
            finally:
                if candidate is self.workspace:
                    self.clean_temporaries()
                elif candidate is not None:
                    candidate.close()

        def export_word(self):
            if self.proc:
                return
            if not self.history:
                ui.QMessageBox.information(self, "Exportar a Word", "Aún no hay resultados para exportar.")
                return
            name, _ = ui.QFileDialog.getSaveFileName(self, "Exportar informe a Word", "AnalizaR.docx",
                                                    "Documento Word (*.docx)")
            if not name:
                return
            try:
                from analisisr_docx import markdown_to_docx
                parts = []
                for turn in self.history:
                    parts.append("## " + ("Pregunta" if turn["role"] == "user" else "Resultado"))
                    parts.append(turn["content"])
                    if turn.get("scripts") and not turn.get("code_displayed"):
                        try:
                            code = self.workspace.read_text(turn["scripts"][-1])
                            parts.append("### Código R\n\n```r\n" + code + "\n```")
                        except OSError:
                            parts.append("El archivo de código R ya no está disponible en esta sesión.")
                destination = Path(name).with_suffix(".docx")
                if destination.resolve().is_relative_to(self.folder):
                    raise ValueError("Guarda el informe fuera de la carpeta temporal de trabajo.")
                path = markdown_to_docx("\n\n".join(parts), destination,
                                        titulo="Informe de AnalizaR Desktop", pie="Resultados sin auditoría estadística automática.")
                self.statusBar().showMessage(f"Informe Word guardado: {path}")
            except Exception as exc:
                ui.QMessageBox.warning(self, "Exportar a Word", str(exc))



        def show_diagnosis(self, result):
            """Resultado del diagnóstico en la pestaña Entorno R, su único sitio."""
            self.tabs.setCurrentIndex(self.tabs.indexOf(self.environment_page))
            packages = result.get("packages", [])
            self.r_diagnosis = packages          # se reenvía al chat para no recalcularlo
            absent = [item["package"] for item in packages if not item["installed"]]
            # La guía documenta esta misma lista: la comprobación debe decir si está completa.
            verdict = ("Faltan " + str(len(absent)) + " de " + str(len(packages))
                       + " bibliotecas requeridas: " + ", ".join(absent)) if absent else (
                "Todas las bibliotecas requeridas están disponibles ("
                + str(len(packages)) + " comprobadas).")
            self.r_state.setText(result.get("message") or
                                 (f"{result.get('version', '')}\nRscript: {result.get('rscript')}\n"
                                  + "Bibliotecas: " + "; ".join(result.get("libraries", []))
                                  + "\n" + verdict))
            self.r_packages.setRowCount(len(packages))
            for row, item in enumerate(packages):
                for col, text in enumerate((item["package"], "Instalado" if item["installed"] else "Falta instalar",
                                            item["version"] if item["installed"] else "—")):
                    self.r_packages.setItem(row, col, ui.QTableWidgetItem(text))
            self.r_install.setPlainText(
                "Faltan bibliotecas requeridas. En una consola de R, fuera de AnalizaR Desktop:\n"
                "install.packages(c(" + ", ".join(json.dumps(name) for name in absent) + "))"
                if absent else "Todas las bibliotecas comprobadas están instaladas.")

        def show_about(self):
            ui.QMessageBox.about(self, "Acerca de AnalizaR Desktop",
                                f"<h3>AnalizaR Desktop {VERSION}</h3>"
                                "<p>Desarrollado por Eulogio Cordón 2026.</p>")

        def show_template_hint(self, name):
            texto = self.descripciones.get(name)
            self.template_hint.setVisible(bool(texto))
            if texto:
                # shortcut: abre la guía por el principio, porque Windows descarta el #ancla de un
                # archivo local al pasarlo al navegador; servir la guía por HTTP local si hiciera falta.
                self.template_hint.setText(f"{html.escape(texto)} <a href='guia'>Ver en la guía</a>")

        def open_help(self):
            path = ROOT / "assets" / "guia.html"
            if not path.is_file():
                ui.QMessageBox.warning(self, "Ayuda", f"No se encuentra el archivo de ayuda:\n{path}")
            elif not ui.QDesktopServices.openUrl(ui.QUrl.fromLocalFile(str(path))):
                ui.QMessageBox.warning(self, "Ayuda", f"No se pudo abrir el navegador. Abre este archivo:\n{path}")

        def clear_chat(self, *_):
            self.history.clear()
            if hasattr(self, "chat"):
                self.chat.setPlainText("Plantea un procedimiento estadístico. Para calcular, carga datos y activa R.")

        def load_endpoint(self, *_):
            kind = self.provider.currentData()
            defaults = engine.provider_defaults(kind)
            saved = secrets.load().get(kind, {})
            self.host.setText(saved.get("host") or defaults.get("host", ""))
            self.model.setText(saved.get("model") or defaults.get("model") or "")
            self.share.setText(f"Permitir enviar la salida de R a {self.provider.currentText()}")
            self.share.setChecked(kind == "local")
            self.manual_reasoning.setChecked(False)
            self.manual_reasoning.setEnabled(kind == "local")
            self.key.clear()
            self.clear_chat()

        def endpoint(self):
            return {"backend": self.provider.currentData(), "host": self.host.text().strip(),
                    "model": self.model.text().strip(), "max_tokens": self.tokens.value(),
                    "timeout": self.timeout.value(), "reasoning_budget": 0}

        def save_endpoint(self):
            try:
                info = self.endpoint()
                make_backend(info)
                secrets.upsert(info["backend"], info["host"], info["model"], self.key.text() or None)
                self.key.clear()
                self.statusBar().showMessage("Endpoint guardado; clave cifrada si se proporcionó.")
            except Exception as exc:
                ui.QMessageBox.warning(self, "No se pudo guardar", str(exc))

        def browse(self):
            name, _ = ui.QFileDialog.getOpenFileName(
                self, "Importar datos", "", "Datos (" + " ".join("*" + ext for ext in engine.INPUT_FORMATS) + ")")
            if name:
                self.open_data(name)

        def refresh_recent(self):
            self.recent_menu.clear()
            paths = recent_data_files()
            for path in paths:
                action = self.recent_menu.addAction(str(path).replace("&", "&&"))
                action.triggered.connect(lambda checked=False, selected=path: self.open_data(selected))
            self.recent.setEnabled(bool(paths))

        def open_data(self, path):
            if self.proc:
                return
            if not Path(path).is_file():
                ui.QMessageBox.warning(self, "Importar datos", f"El archivo ya no está disponible:\n{path}")
                return
            self.start("profile", {"data": str(path)}, self.imported)

        def imported(self, profile):
            self.loaded(profile)
            try:
                remember_data_file(Path(profile["source_file"]))
                self.refresh_recent()
            except OSError as exc:
                self.log.appendPlainText(f"No se pudo actualizar la lista de archivos recientes: {exc}")

        def loaded(self, profile):
            self.profile = profile
            self.data.setText(profile["source_file"])
            self.clear_chat()
            self.recode.clear()
            self.collapse.setValue(0)
            self.table.setRowCount(len(profile["columns"]))
            for row, column in enumerate(profile["columns"]):
                item = ui.QTableWidgetItem(column["column"])
                item.setFlags((item.flags() | ui.Qt.ItemIsUserCheckable) & ~ui.Qt.ItemIsEditable)
                item.setCheckState(ui.Qt.Checked)
                self.table.setItem(row, 0, item)
                combo = ui.QComboBox()
                combo.addItems(list(engine.MEASURE_TYPES))
                combo.setCurrentText(column["class"])
                self.table.setCellWidget(row, 1, combo)
                for index, key in enumerate(("n_missing", "mean", "sd"), 2):
                    value = ui.QTableWidgetItem(str(column.get(key, "")))
                    value.setFlags(value.flags() & ~ui.Qt.ItemIsEditable)
                    self.table.setItem(row, index, value)
                editar = ui.QPushButton()
                editar.setObjectName("labels_" + column["column"])
                editar.clicked.connect(lambda _=False, name=column["column"], col=column: self.edit_labels(name, col))
                self.table.setCellWidget(row, 5, editar)
                rotulo = ((profile.get("codebook") or {}).get("variable_labels") or {}).get(column["column"])
                rotulo = ui.QTableWidgetItem(rotulo if isinstance(rotulo, str) else "")
                rotulo.setToolTip("Doble clic para escribir o cambiar la etiqueta; vacía la quita.")
                self.table.setItem(row, 6, rotulo)
                perdidos = ui.QPushButton()
                perdidos.setObjectName("missing_" + column["column"])
                perdidos.clicked.connect(lambda _=False, name=column["column"]: self.edit_missing(name))
                self.table.setCellWidget(row, 7, perdidos)
                combo.currentTextChanged.connect(lambda _, name=column["column"]: self.update_labels_button(name))
            self.value_labels = dict(profile.get("value_labels") or {})
            self.missing_values = {k: list(v) for k, v in (profile.get("missing_values") or {}).items()}
            self.global_missing = list(profile["global_missing"]) if profile.get("global_missing") else None
            for column in profile["columns"]:
                self.update_labels_button(column["column"])
                self.update_missing_button(column["column"])
            self.update_missing_button(None)
            aplicados = profile.get("missing_applied") or {}
            if aplicados:
                self.log.appendPlainText("Valores perdidos convertidos en ausentes: "
                                         + ", ".join(f"{c}: {n}" for c, n in aplicados.items()))
            self.refresh_preview()
            # Solo .get(): una línea de registro no puede abortar la importación.
            recuperados = (profile.get("metadata_applied") or {}).get("applied") or []
            if recuperados:
                cambios = ", ".join(f"{c.get('column')}: {c.get('from')} → {c.get('to')}"
                                    for c in recuperados)
                self.log.appendPlainText("Tipos recuperados del archivo de metadatos: " + cambios)
            for cambio in profile.get("binarizing") or []:
                if cambio.get("recoded"):
                    self.log.appendPlainText(
                        f"Variable binaria {cambio.get('column')} recodificada a 0/1: "
                        f"{cambio.get('reference')}=0 (referencia), {cambio.get('event')}=1")
            if profile.get("encoding_forced"):
                self.log.appendPlainText("El archivo declaraba un juego de caracteres no admitido; se ha leído como "
                                         + profile["encoding_forced"] + ". Revisa que las tildes se vean bien.")
            if profile.get("metadata_file"):
                self.log.appendPlainText("Tipos guardados en " + profile["metadata_file"])
            if profile.get("metadata_error"):
                self.log.appendPlainText(profile["metadata_error"])
            self.statusBar().showMessage(f"{profile['n_rows']} filas · {profile['n_cols']} variables · {self.folder}")

        def table_row(self, name):
            return next(row for row in range(self.table.rowCount()) if self.table.item(row, 0).text() == name)

        def update_labels_button(self, name):
            """Solo las ordinales y nominales llevan etiquetas de valores."""
            row = self.table_row(name)
            button = self.table.cellWidget(row, 5)
            button.setEnabled(self.table.cellWidget(row, 1).currentText() in ("ordinal", "nominal", "binary"))
            total = len(self.value_labels.get(name) or {})
            button.setText(f"Editar… ({total})" if total else "Editar…")

        def edit_labels(self, name, column):
            """Tabla código → etiqueta, con los códigos observados ya propuestos."""
            codigos = self.observed_codes(name)
            actuales = dict(self.value_labels.get(name) or {})
            codigos += [c for c in actuales if c not in codigos]
            dialog = ui.QDialog(self)
            dialog.setWindowTitle("Etiquetas de valores: " + name)
            dialog.resize(480, 380)
            layout = ui.QVBoxLayout(dialog)
            layout.addWidget(ui.QLabel("Escribe qué significa cada código. Usa la papelera para borrar una etiqueta."))
            tabla = ui.QTableWidget(0, 3)
            tabla.setObjectName("value_labels")
            tabla.setHorizontalHeaderLabels(["Código", "Etiqueta", ""])
            tabla.horizontalHeader().setSectionResizeMode(1, ui.QHeaderView.Stretch)
            tabla.horizontalHeader().setSectionResizeMode(2, ui.QHeaderView.ResizeToContents)
            tabla.verticalHeader().setVisible(False)
            papelera = dialog.style().standardIcon(ui.QStyle.SP_TrashIcon)

            def poner_fila(codigo="", etiqueta=""):
                fila = tabla.rowCount()
                tabla.insertRow(fila)
                tabla.setItem(fila, 0, ui.QTableWidgetItem(codigo))
                tabla.setItem(fila, 1, ui.QTableWidgetItem(etiqueta))
                borrar = ui.QToolButton()
                borrar.setIcon(papelera)
                borrar.setToolTip("Borrar esta etiqueta")
                borrar.setAccessibleName("Borrar esta etiqueta")
                # La fila se busca al pulsar: las de encima pueden haberse borrado ya.
                borrar.clicked.connect(lambda: tabla.removeRow(tabla.indexAt(borrar.pos()).row()))
                tabla.setCellWidget(fila, 2, borrar)

            for codigo in codigos:
                poner_fila(codigo, actuales.get(codigo, ""))
            layout.addWidget(tabla, 1)
            anadir = ui.QPushButton("Añadir código")
            anadir.clicked.connect(lambda: poner_fila())
            layout.addWidget(anadir, 0, ui.Qt.AlignLeft)
            buttons = ui.QDialogButtonBox(ui.QDialogButtonBox.Ok | ui.QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if dialog.exec() != ui.QDialog.Accepted:
                return
            texto = lambda fila, col: (tabla.item(fila, col).text().strip() if tabla.item(fila, col) else "")
            etiquetas = {texto(f, 0): texto(f, 1) for f in range(tabla.rowCount()) if texto(f, 0) and texto(f, 1)}
            # Un vacío explícito borra también las etiquetas guardadas en los metadatos.
            self.value_labels[name] = etiquetas
            self.update_labels_button(name)
            self.statusBar().showMessage("Etiquetas modificadas: pulsa Aplicar tratamiento y selección para usarlas.")

        def observed_codes(self, name, limit=200):
            """Códigos distintos de la copia de trabajo: el perfil no los guarda para todos los tipos."""
            try:
                texto = self.workspace.read_text(self.profile.get("data_for_r") or self.profile["file"])
            except (OSError, KeyError):
                return []
            vistos = {(v or "").strip() for fila in csv.DictReader(io.StringIO(texto)) for v in [fila.get(name)]}
            vistos = {v for v in vistos if v.lower() not in engine.MISSING_VALUES}
            orden = lambda v: (engine.as_float(v) is None, engine.as_float(v) or 0, v)
            # shortcut: 200 códigos como máximo; una variable con más no es categórica en la práctica.
            return sorted(vistos, key=orden)[:limit]

        def update_missing_button(self, name):
            """Resumen de los valores perdidos en su botón; `None` es el botón de los globales."""
            if name is None:
                valores = self.global_missing or []
                self.global_missing_button.setText("Valores perdidos globales…"
                                                   + (f" ({', '.join(valores)})" if valores else ""))
                return
            valores = self.missing_values.get(name) or []
            self.table.cellWidget(self.table_row(name), 7).setText(", ".join(valores) if valores else "Definir…")

        def ask_missing(self, titulo, actuales):
            """Cinco casillas de código; devuelve la lista o None si se cancela."""
            dialog = ui.QDialog(self)
            dialog.setWindowTitle(titulo)
            layout = ui.QFormLayout(dialog)
            layout.addRow(ui.QLabel(f"Hasta {engine.MAX_MISSING} códigos que cuentan como ausentes, "
                                    "por ejemplo 99 o -9. Deja en blanco los que no uses."))
            casillas = []
            for i in range(engine.MAX_MISSING):
                casilla = ui.QLineEdit(actuales[i] if i < len(actuales) else "")
                casilla.setObjectName(f"missing_{i}")
                casillas.append(casilla)
                layout.addRow(f"Valor {i + 1}", casilla)
            buttons = ui.QDialogButtonBox(ui.QDialogButtonBox.Ok | ui.QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addRow(buttons)
            if dialog.exec() != ui.QDialog.Accepted:
                return None
            return engine.clean_missing([c.text() for c in casillas])

        def edit_missing(self, name):
            valores = self.ask_missing("Valores perdidos: " + name, self.missing_values.get(name) or [])
            if valores is None:
                return
            # Una lista vacía explícita borra también los guardados en los metadatos.
            self.missing_values[name] = valores
            self.update_missing_button(name)
            self.statusBar().showMessage("Valores perdidos modificados: pulsa Aplicar tratamiento y selección para usarlos.")

        def edit_global_missing(self):
            if not self.profile:
                ui.QMessageBox.information(self, "Valores perdidos", "Importa un archivo antes de definirlos.")
                return
            valores = self.ask_missing("Valores perdidos globales", self.global_missing or [])
            if valores is None:
                return
            self.global_missing = valores
            self.update_missing_button(None)
            self.statusBar().showMessage("Valores perdidos modificados: pulsa Aplicar tratamiento y selección para usarlos.")

        def refresh_preview(self, limit=100):
            """Primeras filas de la copia de trabajo que lee R (ya con su tratamiento)."""
            self.preview.setRowCount(0)
            self.preview.setColumnCount(0)
            if not self.profile:
                return
            try:
                texto = self.workspace.read_text(self.profile.get("data_for_r") or self.profile["file"])
            except (OSError, KeyError) as exc:
                self.log.appendPlainText(f"No se pudo leer la vista previa: {exc}")
                return
            filas = list(itertools.islice(csv.reader(io.StringIO(texto)), limit + 1))
            if not filas:
                return
            self.preview.setColumnCount(len(filas[0]))
            self.preview.setHorizontalHeaderLabels(filas[0])
            self.preview.setRowCount(len(filas) - 1)
            for fila, valores in enumerate(filas[1:]):
                for col, valor in enumerate(valores):
                    self.preview.setItem(fila, col, ui.QTableWidgetItem(valor))
            self.views.setTabText(1, f"Vista previa de datos ({len(filas) - 1} de {self.profile['n_rows']} filas)")

        def data_request(self):
            if not self.profile or Path(self.data.text()).resolve() != Path(self.profile["source_file"]):
                raise ValueError("Importa el archivo con el botón Importar antes de continuar.")
            keep, classes = [], {}
            for row in range(self.table.rowCount()):
                name = self.table.item(row, 0).text()
                classes[name] = self.table.cellWidget(row, 1).currentText()
                if self.table.item(row, 0).checkState() == ui.Qt.Checked:
                    keep.append(name)
            if not keep:
                raise ValueError("Selecciona al menos una variable.")
            request = {"data": self.data.text(), "keep": keep, "classes": classes,
                       "recode": self.recode.toPlainText(), "collapse": self.collapse.value(),
                       # La tabla entera: una celda vaciada borra también la etiqueta del archivo.
                       "variable_labels": {self.table.item(row, 0).text(): self.table.item(row, 6).text().strip()
                                           for row in range(self.table.rowCount())}}
            # Sin etiquetas la petición queda igual que antes: las sesiones antiguas siguen valiendo.
            if self.value_labels:
                request["value_labels"] = {k: dict(v) for k, v in sorted(self.value_labels.items())}
            if self.missing_values:
                request["missing_values"] = {k: list(v) for k, v in sorted(self.missing_values.items())}
            if self.global_missing is not None:
                request["global_missing"] = list(self.global_missing)
            return request

        def save_data_as(self):
            """Guarda la copia de trabajo, ya aplicada, sin tocar el archivo de origen."""
            if self.proc:
                return
            if not self.profile:
                ui.QMessageBox.information(self, "Guardar como", "Importa un archivo antes de guardarlo.")
                return
            try:
                pendiente = self.data_request() != self.applied_request
            except ValueError as exc:
                ui.QMessageBox.information(self, "Guardar como", str(exc))
                return
            if pendiente:
                ui.QMessageBox.information(self, "Guardar como", "Aplica el tratamiento y la selección antes de "
                                           "guardar: se guarda lo que muestran las vistas.")
                return
            origen = Path(self.profile["source_file"])
            filtros = {"CSV UTF-8 (*.csv)": ".csv", "SPSS (*.sav)": ".sav", "Stata (*.dta)": ".dta"}
            name, elegido = ui.QFileDialog.getSaveFileName(
                self, "Guardar datos como", str(origen.with_name(origen.stem + "_tratado.csv")), ";;".join(filtros))
            if not name:
                return
            destino = Path(name)
            if destino.suffix.lower() not in filtros.values():
                destino = destino.with_suffix(filtros.get(elegido, ".csv"))
            self.start("export_data", {"profile": self.profile, "destination": str(destino),
                                       "timeout": self.timeout.value()},
                       lambda r: self.statusBar().showMessage(
                           f"Datos guardados en {r['format']}: {r['path']} ({r['n_rows']} filas, {r['n_cols']} variables)"))

        def apply_data(self):
            try:
                request = self.data_request()
                # Se parte siempre del origen; así una inversión no se aplica dos veces.
                self.start("profile", request, self.applied)
            except ValueError as exc:
                ui.QMessageBox.warning(self, "Datos", str(exc))

        def applied(self, profile):
            # Mantener las reglas permite reconstruir la misma copia en cada consulta.
            self.profile = profile
            self.clear_chat()
            by_name = {col["column"]: col for col in profile["columns"]}
            for row in range(self.table.rowCount()):
                column = by_name.get(self.table.item(row, 0).text())
                if column:
                    for index, key in enumerate(("n_missing", "mean", "sd"), 2):
                        self.table.item(row, index).setText(str(column.get(key, "")))
            self.refresh_preview()
            self.statusBar().showMessage(f"Tratamiento aplicado: {profile['n_cols']} variables seleccionadas.")

        def send_chat(self, ask=None, plantilla=None, r_inicial=None):
            # clicked(bool) conecta aquí: solo una cadena cuenta como consulta.
            ask = ask.strip() if isinstance(ask, str) else self.question.toPlainText().strip()
            if self.proc or not ask:
                return
            try:
                fields = {field for text in TEMPLATES.values() for field in re.findall(r"\[([^\]]+)\]", text)}
                columns = {c["column"] for c in self.profile["columns"]} if self.profile else set()
                pending = [field for field in re.findall(r"(?<![\w.])\[([^\[\]\n]+)\]", ask)
                           if field in fields and "[" + field + "]" not in columns]
                if pending:
                    raise ValueError("La consulta conserva campos de una plantilla sin completar: " + ", ".join(pending)
                                     + ". Usa una plantilla para elegir las variables o sustituye esos campos por sus nombres.")
                if self.profile and self.data_request() != self.applied_request:
                    raise ValueError("Aplica el tratamiento y la selección antes de enviar la consulta.")
                request = dict(self.endpoint(), ask=ask,
                               profile=self.profile,
                               history=[{"role": turn["role"],
                                         "content": turn.get("context", turn["content"])}
                                        for turn in self.history if not turn.get("local")],
                               run_r=self.run_r.isChecked(), share_output=self.share.isChecked(),
                               show_code=self.show_code.isChecked(), packages=self.r_diagnosis,
                               plantilla=plantilla or "", r_inicial=r_inicial or "")
                if not plantilla and self.manual_reasoning.isChecked() and request["backend"] == "local":
                    request["reasoning_budget"] = MANUAL_REASONING_BUDGET
                etiqueta = "Análisis solicitado: " + plantilla if plantilla else request["ask"]
                ui.render_chat(self.chat, "Tú",
                               "Realizando análisis solicitado… Espere por favor."
                               if plantilla else request["ask"])
                self.start("chat", request, lambda result: self.answered(
                    request["ask"], result, request["show_code"], etiqueta))
            except ValueError as exc:
                ui.QMessageBox.warning(self, "Datos pendientes", str(exc))

        def progress(self, line):
            """Todo va al registro; los pasos marcados se anuncian además en el chat."""
            self.log.appendPlainText(line)
            marca = "PASO: "
            if marca in line:
                ui.render_step(self.chat, line.split(marca, 1)[1].strip())

        def answered(self, question, result, show_code=False, display=None, local=False):
            answer = result["answer"]
            code_displayed = False
            if show_code and result.get("scripts"):
                try:
                    code = self.workspace.read_text(result["scripts"][-1])
                    answer += "\n\n### Código R\n\n```r\n" + code.rstrip() + "\n```"
                    code_displayed = True
                except OSError as exc:
                    self.log.appendPlainText(f"No se pudo leer el código R: {exc}")
            self.history.extend([{"role": "user", "content": display or question,
                                  "context": question, "local": local},
                                 {"role": "assistant", "content": answer,
                                  "scripts": result.get("scripts", []), "code_displayed": code_displayed,
                                  "context": result.get("context_answer", result["answer"]), "local": local}])
            self.chat.clear()
            for turn in self.history:
                ui.render_chat(self.chat, "Tú" if turn["role"] == "user" else "AnalizaR Desktop",
                                          turn["content"])
            self.question.clear()
            for script in result.get("scripts", []):
                self.log.appendPlainText("Script conservado en la sesión: " + Path(script).name)

        def show_probe(self, result):
            error = result.get("error")
            status = "No se pudo conectar" if error else "Conexión correcta"
            kind = result.get("kind") or result.get("backend") or self.provider.currentData()
            alias = result.get("model_alias")
            models = result.get("available_models") or []
            detected = alias or (models[0] if len(models) == 1 else None)
            if not error and isinstance(detected, str) and detected.strip():
                self.model.setText(detected.strip())
            lines = [status,
                     f"Proveedor: {engine.provider_defaults(kind)['label']}",
                     f"URL: {result.get('host') or self.host.text()}",
                     f"Modelo configurado: {self.model.text() or 'Sin especificar'}",
                     f"Modelo informado por el servidor: {alias or 'No informado'}"]
            lines.append("Razonamiento solicitado: desactivado (presupuesto 0)")
            if error:
                lines.append(f"Error: {error}")
            if result.get("n_ctx") is not None:
                lines.append(f"Ventana de contexto: {result['n_ctx']} tokens")
            # En local, Máx. tokens toma la ventana de contexto que informa el servidor.
            if not error and kind == "local" and isinstance(result.get("n_ctx"), int) and result["n_ctx"] > 0:
                self.tokens.setValue(min(result["n_ctx"], self.tokens.maximum()))
                lines.append(f"Máx. tokens ajustado a la ventana de contexto: {self.tokens.value()}")
            if models:
                lines.append("Modelos disponibles: " + ", ".join(models))
            if result.get("warning"):
                lines.append("Aviso: " + result["warning"])
            self.probe_result.setPlainText("\n".join(lines))
            self.statusBar().showMessage(status + ". Detalles en Endpoints IA.")

        def start(self, action, request, callback):
            if self.proc:
                return
            if action != "diagnose" and not self.r_ready:
                ui.QMessageBox.warning(self, "Entorno R",
                                       "Sin R instalado no se puede ejecutar ninguna operación. "
                                       "Configura el entorno en la pestaña Entorno R.")
                return
            if action == "probe":
                self.probe_result.setPlainText("Comprobando conexión…")
            try:
                self.workspace.restore()
                env = {}
                if action in ("probe", "chat"):
                    token = secrets.load().get(request["backend"], {}).get("api_key", "")
                    key = self.key.text() or (secrets.decrypt(token) if token else "")
                    if key:
                        env["ANALIZAR_API_KEY"] = key
                        provider_env = engine.provider_defaults(request["backend"]).get("key_env")
                        if provider_env:
                            env[provider_env] = key
                self.job += 1
                folder = self.folder / f"operacion_{self.job:03d}"
                folder.mkdir()
                request = dict(request, action=action)
                write_json(folder / "request.json", request)
                self.proc = ui.Proc(self)
                self.proc.line.connect(self.progress)
                self.proc.failed.connect(lambda message: self.finished(folder, -1, callback, request, message))
                self.proc.done.connect(lambda code: self.finished(folder, code, callback, request))
                for page in self.locked_pages:
                    page.setEnabled(False)
                self.send.setEnabled(False)
                self.cancel.setEnabled(True)
                self.question.setEnabled(False)
                for item in self.session_actions + [self.diagnose_action, self.export_button]:
                    item.setEnabled(False)
                self.statusBar().showMessage("Operación en curso…")
                self.busy_since = _time.monotonic()
                self.tick_spinner()
                self.spinner_timer.start(120)
                if getattr(sys, "frozen", False):
                    worker_name = "AnalizaRWorker.exe" if sys.platform.startswith("win") else "AnalizaRWorker"
                    program = str(Path(sys.executable).with_name(worker_name))
                    args = ["--worker", str(folder / "request.json")]
                else:
                    program = sys.executable
                    args = [str(Path(__file__).resolve()), "--worker", str(folder / "request.json")]
                self.proc.start(program, args, ROOT, env)
            except Exception as exc:
                if self.proc is not None:
                    self.finished(folder, -1, callback, request, str(exc))
                elif action == "probe":
                    self.show_probe(dict(request, error=str(exc)))
                else:
                    ui.QMessageBox.warning(self, "Operación", str(exc))
                if self.proc is None:
                    self.clean_temporaries()

        def tick_spinner(self):
            # ◐◓◑◒ están en cualquier fuente habitual; los caracteres braille no siempre.
            marcos = "◐◓◑◒"
            transcurrido = int(_time.monotonic() - self.busy_since) if self.busy_since is not None else 0
            self.statusBar().showMessage(f"{marcos[int(_time.monotonic() * 6) % len(marcos)]} "
                                         f"Operación en curso… {transcurrido} s")

        def stop_spinner(self):
            self.spinner_timer.stop()
            self.busy_since = None

        def finished(self, folder, code, callback, request, error=""):
            if self.proc is None:
                return
            self.proc.deleteLater()
            self.proc = None
            self.stop_spinner()
            if self.closing:
                return
            for page in self.locked_pages:
                page.setEnabled(True)
            self.send.setEnabled(True)
            self.cancel.setEnabled(False)
            self.question.setEnabled(True)
            for item in self.session_actions + [self.diagnose_action, self.export_button]:
                item.setEnabled(True)
            self.statusBar().showMessage(f"Sesión: {self.folder}")
            self.update_r_state()
            try:
                path = folder / "result.json"
                result = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                if code != 0 or "error" in result:
                    raise RuntimeError(result.get("error") or error or "Operación cancelada o interrumpida.")
                callback(result)
                if request["action"] == "profile":
                    self.applied_request = self.data_request()
            except Exception as exc:
                self.log.appendPlainText(str(exc))
                if request["action"] == "probe":
                    self.show_probe(dict(request, error=str(exc)))
                else:
                    ui.QMessageBox.warning(self, "Operación", str(exc))
            finally:
                self.clean_temporaries()
                if not self.folder.exists():
                    self.statusBar().showMessage("Sesión en memoria. Archivos temporales eliminados.")

        def clean_temporaries(self):
            try:
                self.workspace.suspend()
                engine.cleanup_stale_locks()
            except (OSError, ValueError, MemoryError) as exc:
                self.log.appendPlainText(f"No se pudieron limpiar los temporales: {exc}")
                self.statusBar().showMessage("No se pudieron limpiar todos los temporales; consulta el registro.")

        def closeEvent(self, event):
            self.closing = True
            if self.proc and self.proc.running:
                process = self.proc.p
                self.proc.kill()
                process.waitForFinished(3000)
                if self.proc and self.proc.running:
                    self.closing = False
                    ui.QMessageBox.warning(self, "Cerrar", "No se ha detenido el proceso. Vuelve a intentar cerrar.")
                    event.ignore()
                    return
            try:
                self.workspace.close()
                engine.cleanup_stale_locks()
            except (OSError, ValueError) as exc:
                self.closing = False
                ui.QMessageBox.warning(self, "Limpieza de temporales", str(exc))
                event.ignore()
                return
            event.accept()

    return Window()


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--worker":
        # El registro va por stdout: sin fijar UTF-8 el ejecutable congelado usa la página
        # de códigos del sistema y las tildes llegan al panel como signos raros.
        for flujo in (sys.stdout, sys.stderr):
            try:
                flujo.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError, ValueError):
                pass
        configure_temporaries(Path(sys.argv[2]).parent)
        return worker(Path(sys.argv[2]))
    configure_temporaries()
    import analisisr_ui as ui

    app = ui.QApplication(sys.argv)
    app.setApplicationName("AnalizaR Desktop")
    app.setWindowIcon(ui.QIcon(str(ROOT / "assets" / "analizar.ico")))
    app.setStyle("Fusion")
    app.setStyleSheet(ui.QSS)
    window = create_window()
    window.showMaximized()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
