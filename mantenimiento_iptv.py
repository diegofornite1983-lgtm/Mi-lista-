"""Mantenimiento conservador de metadatos M3U. No modifica enlaces ni grupos."""
import concurrent.futures
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

def leer_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}

def guardar_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporal = path.with_suffix(".tmp")
    temporal.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(temporal, path)

def atributo(linea, nombre):
    m = re.search(r'\b' + re.escape(nombre) + r'="([^"]*)"', linea)
    return m.group(1) if m else ""

def poner(linea, nombre, valor):
    if not valor or any(c in valor for c in '"\r\n'):
        return linea
    patron = r'\b' + re.escape(nombre) + r'="[^"]*"'
    if re.search(patron, linea):
        return re.sub(patron, lambda _: nombre + '="' + valor + '"', linea, count=1)
    return linea.replace("#EXTINF:-1", '#EXTINF:-1 ' + nombre + '="' + valor + '"', 1)

def clave(nombre):
    return " ".join(nombre.casefold().split())

def comprobar_logo(url):
    if not url.startswith(("https://", "http://")):
        return "desconocido"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-63"})
        with urllib.request.urlopen(req, timeout=8) as f:
            datos = f.read(64)
            if datos.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")) or (datos[:4] == b"RIFF" and datos[8:12] == b"WEBP"):
                return "ok"
            return "desconocido"
    except urllib.error.HTTPError as e:
        return "roto" if e.code in (404, 410) else "desconocido"
    except Exception:
        return "desconocido"

def revisar(automatico, personal, registros, fuentes, vigentes, carpeta, logo_buscar):
    estado = leer_json(carpeta / "mantenimiento.json")
    ahora = time.time()
    diario = estado.get("version") != 2 or ahora - float(estado.get("fecha", 0)) >= 86400
    alias, por_id = {}, {}
    for url in fuentes:
        for cid, nombres in registros.get(url, {}).get("canales", {}).items():
            por_id.setdefault(cid, set()).update(nombres)
            for n in [cid, *nombres]:
                alias.setdefault(clave(n), set()).add(cid)
    textos = [automatico, personal]
    entradas = [l for t in textos for l in t.splitlines() if l.startswith("#EXTINF:")]
    reparaciones = estado.get("reparaciones", {}) if not diario else {}
    if diario:
        desactualizadas = [
            url for url in fuentes
            if ahora - float(registros.get(url, {}).get("fecha", 0))
            >= registros.get(url, {}).get("frescura_maxima", 8 * 3600)
        ]
        completas = all(registros.get(url, {}).get("complementaria") for url in desactualizadas)
        urls = sorted({atributo(l, "tvg-logo") for l in entradas} - {""})
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            estados_logo = dict(zip(urls, pool.map(comprobar_logo, urls)))
        incidencias, cambios = set(), set()
        logos_id = {}
        for l in entradas:
            cid, logo = atributo(l, "tvg-id"), atributo(l, "tvg-logo")
            if cid in por_id and estados_logo.get(logo) == "ok":
                logos_id.setdefault(cid, set()).add(logo)
        for l in entradas:
            nombre = l.rsplit(",", 1)[-1].strip()
            zona = atributo(l, "group-title")
            etiqueta = f"{zona} / {nombre}"
            cid, tvg = atributo(l, "tvg-id"), atributo(l, "tvg-name")
            nuevo = l
            # Un ID existente nunca se sustituye por falta temporal de programas.
            # Un ID inexistente solo se corrige si el nombre XMLTV es inequivoco.
            if cid not in por_id:
                candidatos = alias.get(clave(tvg), set()) if tvg else set()
                # No corregir si faltan fuentes o si el cache esta caducado.
                if completas and len(candidatos) == 1 and next(iter(candidatos)) in vigentes:
                    destino = next(iter(candidatos))
                    nuevo = poner(nuevo, "tvg-id", destino)
                    cambios.add(f"{etiqueta}: EPG {cid or '(vacio)'} -> {destino}")
                    cid = destino
                else:
                    incidencias.add(f"{etiqueta}: identificador EPG sin confirmar ({cid or 'vacio'})")
            if cid in por_id and cid not in vigentes:
                incidencias.add(f"{etiqueta}: sin programas vigentes ({cid})")
            candidatos_nombre = alias.get(clave(tvg), set()) if tvg else set()
            # Un ID exacto con programacion vigente tiene prioridad sobre alias de otras guias.
            if cid in por_id and cid not in vigentes and candidatos_nombre and cid not in candidatos_nombre:
                incidencias.add(f"{etiqueta}: nombre EPG apunta a otro identificador ({tvg})")
            logo = atributo(l, "tvg-logo")
            if not logo or estados_logo.get(logo) == "roto":
                alternativas = logos_id.get(cid, set()) - {logo}
                candidato = next(iter(alternativas)) if len(alternativas) == 1 else None
                if candidato is None and cid in por_id:
                    # Buscar por nombre oficial, no por el nombre visible abreviado.
                    try:
                        candidato = logo_buscar(cid)
                    except Exception:
                        candidato = None
                if candidato and candidato != logo and comprobar_logo(candidato) == "ok":
                    nuevo = poner(nuevo, "tvg-logo", candidato)
                    cambios.add(f"{etiqueta}: logo reparado")
                else:
                    incidencias.add(f"{etiqueta}: logo ausente o no encontrado")
            elif estados_logo.get(logo) != "ok":
                incidencias.add(f"{etiqueta}: logo no verificable (se conserva)")
            if nuevo != l:
                reparaciones[l] = nuevo
        for url in desactualizadas:
            incidencias.add(f"Fuente EPG sin descarga reciente: {url}")
        estado = {"version": 2, "fecha": ahora, "reparaciones": reparaciones,
                  "incidencias": sorted(incidencias), "cambios": sorted(cambios),
                  "canales": len(entradas), "avisado": estado.get("avisado", []),
                  "fecha_avisada": estado.get("fecha_avisada")}
    def aplicar(t):
        return "".join(reparaciones.get(l.rstrip("\r\n"), l.rstrip("\r\n")) + l[len(l.rstrip("\r\n")):] if l.startswith("#EXTINF:") else l for l in t.splitlines(keepends=True))
    informe = ["", "## Mantenimiento diario", f"- Canales revisados: {estado.get('canales', 0)}",
               "- Ultima revision: " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(estado.get("fecha", ahora)))]
    informe += ["", "### Reparaciones"] + ["- " + x for x in estado.get("cambios", [])] if estado.get("cambios") else ["", "### Reparaciones", "- Ninguna."]
    informe += ["", "### Incidencias"] + ["- " + x for x in estado.get("incidencias", [])] if estado.get("incidencias") else ["", "### Incidencias", "- Ninguna."]
    return aplicar(automatico), aplicar(personal), estado, informe

def finalizar(carpeta, estado):
    # La publicación verificada entrega los avisos mediante la cola de Elcano.
    if os.environ.get("ELCANO_AREA_VERIFICADA"):
        guardar_json(carpeta / "mantenimiento.json", estado)
        return
    # Credenciales exclusivamente locales; nunca se escriben en GitHub.
    config = leer_json(carpeta / "telegram.json")
    token = os.environ.get("IPTV_TELEGRAM_TOKEN") or config.get("token")
    chat = os.environ.get("IPTV_TELEGRAM_CHAT_ID") or config.get("chat_id")
    actuales = set(estado.get("incidencias", []))
    anteriores = set(estado.get("avisado", []))
    novedades = sorted(actuales - anteriores)
    resueltas = sorted(anteriores - actuales)
    cambios = estado.get("cambios", []) if estado.get("fecha") != estado.get("fecha_avisada") else []
    if token and chat and (novedades or resueltas or cambios):
        mensaje = "\n".join(["Mantenimiento IPTV", *["Reparado: " + x for x in cambios], *["Aviso: " + x for x in novedades], *["Resuelto: " + x for x in resueltas]])
        try:
            # Dividir mensajes sin exceder el limite de Telegram.
            for i in range(0, len(mensaje), 3500):
                datos = urllib.parse.urlencode({"chat_id": chat, "text": mensaje[i:i+3500]}).encode()
                req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=datos)
                with urllib.request.urlopen(req, timeout=15) as f:
                    if not json.load(f).get("ok"):
                        raise ValueError("Telegram no confirmado")
            estado["avisado"] = sorted(actuales)
            estado["fecha_avisada"] = estado.get("fecha")
        except Exception:
            print("AVISO: no se pudo enviar el mantenimiento por Telegram.")
    elif not token or not chat:
        print("Mantenimiento: Telegram sin configurar; informe disponible en ultimos_cambios.md.")
    guardar_json(carpeta / "mantenimiento.json", estado)
