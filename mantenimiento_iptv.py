"""Mantenimiento conservador de metadatos M3U. No modifica enlaces ni grupos."""
import concurrent.futures
import hashlib
from html.parser import HTMLParser
import struct
import zlib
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

def epg_sin_identidad(nombre):
    return re.fullmatch(r"OFF(?:\s*\*{1,2})?", nombre.strip(), re.IGNORECASE) is not None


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

CATALOGOS_LOGOS = {
    "davidmuma/picons_dobleM": ("master", "icon/"),
    "tv-logo/tv-logos": ("main", "countries/"),
}


def datos_github(url, *, etag="", limite=7_500_000):
    cabeceras = {"User-Agent": "Mozilla/5.0", "Accept": "application/vnd.github+json"}
    if etag:
        cabeceras["If-None-Match"] = etag
    try:
        peticion = urllib.request.Request("https://api.github.com/repos/" + url, headers=cabeceras)
        with urllib.request.urlopen(peticion, timeout=16) as respuesta:
            datos = respuesta.read(limite + 1)
            if len(datos) > limite:
                raise ValueError("catálogo demasiado grande")
            return json.loads(datos), respuesta.headers.get("ETag", "")
    except urllib.error.HTTPError as error:
        if error.code == 304 and etag:
            return None, etag
        raise


def espera_metadatos(intervalo, fallos):
    return min(intervalo, 3600 * 2 ** (min(fallos, 6) - 1)) if fallos else intervalo


def actualizar_catalogos_logos(anteriores, *, forzar=False):
    ahora = time.time()
    catalogos = {}
    for repo, (rama, prefijo) in CATALOGOS_LOGOS.items():
        previo = anteriores.get(repo, {})
        fallos = previo.get("fallos", int(previo.get("vigente") is False))
        if (fallos or not forzar) and 0 <= ahora - previo.get("intento", 0) < espera_metadatos(86400, fallos):
            catalogos[repo] = previo
            continue
        try:
            revision, etag = datos_github(
                f"{repo}/git/ref/heads/{rama}", etag=previo.get("etag", ""), limite=16_000
            )
            if revision is None:
                if not previo.get("archivos"):
                    raise ValueError("sin catálogo local")
                catalogo = previo
            else:
                commit = revision["object"]["sha"]
                if commit == previo.get("commit"):
                    arbol = previo["arbol"]
                else:
                    datos_commit, _ = datos_github(f"{repo}/git/commits/{commit}", limite=128_000)
                    if datos_commit["sha"] != commit:
                        raise ValueError("commit de catálogo distinto")
                    arbol = datos_commit["tree"]["sha"]
                if not all(re.fullmatch(r"[a-f0-9]{40}", x) for x in (commit, arbol)):
                    raise ValueError("identidad de catálogo no verificable")
                if previo.get("arbol") == arbol and previo.get("archivos"):
                    archivos = previo["archivos"]
                else:
                    inventario, _ = datos_github(f"{repo}/git/trees/{arbol}?recursive=1")
                    if inventario.get("truncated") or inventario.get("sha") != arbol:
                        raise ValueError("catálogo incompleto")
                    archivos = {}
                    for item in inventario.get("tree", []):
                        ruta, huella = item.get("path", ""), item.get("sha", "")
                        if item.get("type") == "blob" and ruta.startswith(prefijo) and ruta.lower().endswith(".png"):
                            if re.fullmatch(r"[a-f0-9]{40}", huella) and not re.search(r'[\r\n"\\]|(?:^|/)\.\.?(?:/|$)', ruta):
                                archivos[ruta] = huella
                    if not archivos:
                        raise ValueError("catálogo sin imágenes")
                catalogo = {"commit": commit, "arbol": arbol, "archivos": archivos, "etag": etag}
            catalogos[repo] = {**catalogo, "intento": ahora, "vigente": True, "fallos": 0}
        except (OSError, ValueError, TypeError, KeyError) as error:
            print(f"AVISO catalogo logos: {repo}: {type(error).__name__}")
            catalogos[repo] = {**previo, "intento": ahora, "vigente": False, "fallos": min(fallos + 1, 6)}
    return catalogos


def url_logo_catalogado(repo, revision, ruta):
    return f"https://raw.githubusercontent.com/{repo}/{revision}/" + urllib.parse.quote(ruta, safe="/")


def referencia_logo(url, verificados):
    if not url.startswith("https://raw.githubusercontent.com/"):
        return None
    partes = urllib.parse.urlsplit(url)
    if partes.scheme != "https" or partes.netloc != "raw.githubusercontent.com" or partes.query or partes.fragment:
        return None
    piezas = urllib.parse.unquote(partes.path).lstrip("/").split("/", 3)
    if len(piezas) != 4:
        return None
    propietario, nombre, revision, ruta = piezas
    repo = f"{propietario}/{nombre}"
    rama, prefijo = CATALOGOS_LOGOS.get(repo, ("", ""))
    if not prefijo or not ruta.startswith(prefijo) or not ruta.lower().endswith(".png"):
        return None
    anterior = verificados.get(f"{repo}/{ruta}", {})
    if revision == rama or (anterior.get("fijado") and revision == anterior.get("commit")):
        return repo, ruta


def revisar_logo_publico(url, catalogos, verificados):
    ref = referencia_logo(url, verificados)
    if not ref:
        return url, comprobar_logo(url), None, None
    repo, ruta = ref
    clave = f"{repo}/{ruta}"
    previo = verificados.get(clave)
    catalogo = catalogos.get(repo, {})
    if not catalogo.get("vigente"):
        estado = "ok" if previo else comprobar_logo(url)
        return url, estado, clave, previo
    sha = catalogo.get("archivos", {}).get(ruta)
    if previo and sha == previo["sha"]:
        if previo["fijado"]:
            url = url_logo_catalogado(repo, previo["commit"], ruta)
        return url, "ok", clave, previo
    if sha:
        candidata = url_logo_catalogado(repo, catalogo["commit"], ruta)
        if comprobar_logo(candidata) == "ok":
            fijado = previo is not None
            return candidata if fijado else url, "ok", clave, {
                "sha": sha, "commit": catalogo["commit"], "fijado": fijado
            }
    if previo:
        conservada = url_logo_catalogado(repo, previo["commit"], ruta)
        return conservada, "ok", clave, {**previo, "fijado": True}
    return url, comprobar_logo(url), clave, None


# La guía oficial asocia cada PNG a su señal por el título exacto.
GUIA_LOGOS = "https://www.movistarplus.es/programacion-tv"
MARCA_HYPERMOTION = "https://www.movistarplus.es/recorte/m-DP/canal/MLIGS.png"
RUTA_LOGO_GUIA = re.compile(r"https://www\.movistarplus\.es/recorte/m-DPBLAN/guiamovil/[A-Z0-9]+\.png")
ALIAS_LOGO = {
    "HYPERMOTION": "LALIGA TV HYPERMOTION",
    "TVE 1": "LA 1", "RTVE 1": "LA 1",
    "TVG TV GALICIA": "TVG",
}


def nombre_ficha_logo(linea):
    if not linea.startswith("#EXTINF:"):
        return ""
    partes = re.split(r',(?=(?:[^"]*"[^"]*")*[^"]*$)', linea, maxsplit=1)
    return partes[1].strip() if len(partes) == 2 else ""


def identidad_logo(nombre, clave_canal):
    # OP. n es una opción de reproducción. El país y el número de señal se conservan.
    k = re.sub(r" OP \d+$", "", clave_canal(nombre))
    return ALIAS_LOGO.get(k, k)


def leer_publico(url, anterior, limite):
    cabeceras = {"User-Agent": "Mozilla/5.0"}
    for campo, header in (("etag", "If-None-Match"), ("modificado", "If-Modified-Since")):
        if anterior.get(campo):
            cabeceras[header] = anterior[campo]
    try:
        req = urllib.request.Request(url, headers=cabeceras)
        with urllib.request.urlopen(req, timeout=7) as respuesta:
            if urllib.parse.urlsplit(respuesta.url).netloc != urllib.parse.urlsplit(url).netloc:
                raise ValueError("origen de logo inesperado")
            datos = respuesta.read(limite + 1)
            if len(datos) > limite:
                raise ValueError("respuesta de logos demasiado grande")
            return datos, {"etag": respuesta.headers.get("ETag", ""),
                           "modificado": respuesta.headers.get("Last-Modified", "")}
    except urllib.error.HTTPError as error:
        if error.code == 304 and (anterior.get("etag") or anterior.get("modificado")):
            return None, {}
        raise


def directorio_oficial(anterior, clave_canal, ahora, forzar):
    fallos = anterior.get("fallos", 0)
    if (fallos or not forzar) and 0 <= ahora - anterior.get("intento", 0) < espera_metadatos(86400, fallos):
        return anterior
    try:
        bruto, cabeceras = leer_publico(GUIA_LOGOS, anterior, 1_000_000)
        if bruto is None:
            if not anterior.get("canales"):
                raise ValueError("guía condicionada sin caché")
            return {**anterior, "intento": ahora, "fallos": 0}
        class Guia(HTMLParser):
            def __init__(self):
                super().__init__()
                self.urls = {}

            def handle_starttag(self, tag, atributos):
                if tag == "img":
                    attr = dict(atributos)
                    nombre, url = attr.get("title"), attr.get("src")
                    if nombre and url and RUTA_LOGO_GUIA.fullmatch(url):
                        k = identidad_logo(nombre, clave_canal)
                        if k and "|" not in k:
                            self.urls.setdefault(k, set()).add(url)

        guia = Guia()
        guia.feed(bruto.decode("utf-8"))
        canales = {k: next(iter(urls)) for k, urls in guia.urls.items() if len(urls) == 1}
        if len(canales) < 25 or not {"LA 1", "LALIGA TV HYPERMOTION"} <= canales.keys():
            raise ValueError("guía de canales incompleta")
        return {"canales": canales, "intento": ahora, "fallos": 0, **cabeceras}
    except (OSError, ValueError):
        return {**anterior, "intento": ahora, "fallos": min(fallos + 1, 6)}


def png_verificado(datos):
    if not datos.startswith(b"\x89PNG\r\n\x1a\n"):
        return False
    pos = 8
    contenido = False
    while pos + 12 <= len(datos):
        largo = int.from_bytes(datos[pos:pos + 4], "big")
        fin = pos + 8 + largo
        if fin + 4 > len(datos):
            return False
        tipo = datos[pos + 4:pos + 8]
        if pos == 8:
            if tipo != b"IHDR" or largo != 13:
                return False
            ancho, alto = struct.unpack_from(">II", datos, pos + 8)
            if not 16 <= ancho <= 4096 or not 16 <= alto <= 4096:
                return False
        if zlib.crc32(datos[pos + 4:fin]) != int.from_bytes(datos[fin:fin + 4], "big"):
            return False
        contenido |= tipo == b"IDAT" and largo > 0
        pos = fin + 4
        if tipo == b"IEND":
            return contenido and largo == 0 and pos == len(datos)
    return False


def comprobar_oficial(url, anterior, ahora, forzar):
    igual = anterior.get("fuente") == url
    fallos = anterior.get("fallos", 0) if anterior.get("probada") == url else 0
    if (fallos or not forzar) and anterior.get("probada") == url:
        if 0 <= ahora - anterior.get("intento", 0) < espera_metadatos(86400, fallos):
            return anterior
    try:
        datos, cabeceras = leer_publico(url, anterior if igual else {}, 600_000)
        if datos is None:
            if not anterior.get("sha256"):
                raise ValueError("imagen condicionada sin caché")
            return {**anterior, "probada": url, "intento": ahora, "fallos": 0}
        if not png_verificado(datos):
            raise ValueError("PNG no verificable")
        huella = hashlib.sha256(datos).hexdigest()
        cambio = bool(anterior.get("sha256") and anterior["sha256"] != huella)
        if igual and not cambio:
            publicada = anterior["url"]
        else:
            publicada = url
            if cambio and igual:
                # Si el distribuidor sobrescribe el mismo recurso, la URL cambia para el cliente.
                candidata = url + "?v=" + huella[:16]
                version, _ = leer_publico(candidata, {}, 600_000)
                if version is None or hashlib.sha256(version).hexdigest() != huella:
                    raise ValueError("versión pública no coincide")
                publicada = candidata
        return {"fuente": url, "url": publicada, "sha256": huella, "probada": url,
                "intento": ahora, "fallos": 0, "cambio": cambio or anterior.get("cambio", False),
                **cabeceras}
    except (OSError, ValueError):
        return {**anterior, "probada": url, "intento": ahora, "fallos": min(6, fallos + 1)}


def renovar_logos_vigentes(textos, estado, clave_canal, catalogos, preferentes, *, forzar=False):
    """Resuelve primero la identidad y después la imagen publicada, en ambos bloques."""
    ahora = time.time()
    memoria = estado.get("logos_vigentes", {})
    guia = directorio_oficial(memoria.get("guia", {}), clave_canal, ahora, forzar)
    grupos = {}
    for texto in textos:
        for linea in texto.splitlines():
            if nombre := nombre_ficha_logo(linea):
                if not epg_sin_identidad(nombre):
                    k = identidad_logo(nombre, clave_canal)
                    if k:
                        grupos.setdefault(k, set()).add(atributo(linea, "tvg-logo"))
    candidatos = {k: url for k, url in guia.get("canales", {}).items() if k in grupos}
    if "LALIGA TV HYPERMOTION" in grupos:
        candidatos["LALIGA TV HYPERMOTION"] = MARCA_HYPERMOTION
    previas = memoria.get("imagenes", {})
    # Todas las variantes y cuatro listas comparten una comprobación por recurso.
    grupos_url = {}
    for k, url in candidatos.items():
        grupos_url.setdefault(url, []).append(k)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        verificadas = dict(zip(grupos_url, pool.map(
            lambda url: comprobar_oficial(url, previas.get(grupos_url[url][0], {}), ahora, forzar),
            grupos_url,
        )))
    imagenes = {k: verificadas[url] for k, url in candidatos.items()}
    imagenes.update({k: v for k, v in previas.items() if k in grupos and k not in candidatos})
    oficiales_previos = estado.get("logos_publicos", {})
    elegidos = {}
    for k, originales in grupos.items():
        verificada = imagenes.get(k, {})
        if verificada.get("url"):
            previo = previas.get(k, {})
            cambio = bool(previo.get("sha256") and previo["sha256"] != verificada.get("sha256"))
            elegidos[k] = (verificada["url"], cambio or k == "LALIGA TV HYPERMOTION")
            continue
        # Entre variantes de identidad exacta, un único recurso del catálogo
        # ya comprobado puede completar o unificar sin mover un logo personal elegido.
        referencias = {r for url in originales if (r := referencia_logo(url, oficiales_previos))}
        if len(referencias) == 1:
            repo, ruta = next(iter(referencias))
            probado = oficiales_previos.get(f"{repo}/{ruta}", {})
            vigente = catalogos.get(repo, {})
            if vigente.get("vigente") and probado.get("sha") == vigente.get("archivos", {}).get(ruta) and probado.get("commit"):
                elegidos[k] = (url_logo_catalogado(repo, probado["commit"], ruta)
                               if probado.get("fijado") else url_logo_catalogado(repo, CATALOGOS_LOGOS[repo][0], ruta),
                               False)
    anteriores = {v.get("url") for k, v in previas.items() if k in grupos}
    seleccion = set()

    def aplicar(texto):
        salida = []
        for l in texto.splitlines(keepends=True):
            if nombre := nombre_ficha_logo(l):
                original = l.rstrip("\r\n")
                k = identidad_logo(nombre, clave_canal)
                if k in elegidos:
                    url, cambio = elegidos[k]
                    actual = atributo(original, "tvg-logo")
                    manejado = not actual or bool(referencia_logo(actual, oficiales_previos)) or actual in anteriores
                    if url != actual and (cambio or (manejado and not preferentes(k))):
                        l = poner(original, "tvg-logo", url) + l[len(original):]
                        seleccion.add(k)
            salida.append(l)
        return "".join(salida)

    estado["logos_vigentes"] = {"guia": guia, "imagenes": imagenes}
    return tuple(map(aplicar, textos)), seleccion


def anotar_logos_vigentes(anterior, nuevo, estado, clave_canal, elegidos):
    def mapa(texto):
        filas = {}
        for l in texto.splitlines():
            if nombre := nombre_ficha_logo(l):
                if identidad_logo(nombre, clave_canal) in elegidos:
                    etiqueta = f"{atributo(l, 'group-title')} / {nombre}"
                    filas.setdefault(etiqueta, set()).add(atributo(l, "tvg-logo"))
        return filas
    antes, despues = mapa(anterior), mapa(nuevo)
    renovados = sorted(k for k in antes.keys() & despues.keys() if antes[k] != despues[k])
    if renovados:
        estado["cambios"] = sorted(set(estado.get("cambios", ())) |
                                  {k + ": logo reparado" for k in renovados})
        estado.update(fecha=time.time(), version=2)
    return renovados


def revisar(
    automatico, personal, registros, fuentes, vigentes, carpeta, logo_buscar, *,
    forzar=False, catalogos_buscar=None,
):
    estado = leer_json(carpeta / "mantenimiento.json")
    ahora = time.time()
    fecha_diaria = float(estado.get("fecha_diaria", estado.get("fecha", 0)))
    diario = (
        forzar or estado.get("version") != 2 or ahora - fecha_diaria >= 86400
        or (catalogos_buscar is not None and "logos_publicos" not in estado)
    )
    logos_previos = estado.get("logos_publicos", {})
    logos_publicos = logos_previos
    catalogos = catalogos_buscar() if catalogos_buscar is not None else {}
    aplicados = estado.get("catalogos_aplicados", {})
    pendientes = set(estado.get("catalogos_pendientes", ()))
    revisiones = {repo: cat["commit"] for repo, cat in catalogos.items() if cat.get("vigente") and cat.get("commit")}
    revisar_catalogos = {repo for repo, rev in revisiones.items()
                         if repo in pendientes or (repo in aplicados and aplicados[repo] != rev)}
    alias, por_id = {}, {}
    for url in fuentes:
        for cid, nombres in registros.get(url, {}).get("canales", {}).items():
            por_id.setdefault(cid, set()).update(nombres)
            for n in [cid, *nombres]:
                alias.setdefault(clave(n), set()).add(cid)
    textos = [automatico, personal]
    entradas = [(l, es_personal) for t, es_personal in zip(textos, (False, True))
                for l in t.splitlines() if l.startswith("#EXTINF:")]
    reparaciones = estado.get("reparaciones", {}) if not diario else {}
    desactualizadas = {
        url for url in fuentes
        if not 0 <= ahora - float(registros.get(url, {}).get("fecha", 0)) < registros.get(url, {}).get("frescura_maxima", 8 * 3600)
    }
    fallidas = {url for url in fuentes if registros.get(url, {}).get("fallo")
                or registros.get(url, {}).get("intento", 0) > registros.get(url, {}).get("fecha", 0)}
    sin_comprobar = desactualizadas | fallidas
    vigentes_comprobados = {cid for url in fuentes if url not in sin_comprobar
                           for cid, fin in registros.get(url, {}).get("vigencia", {}).items() if fin > ahora}
    completas = all(registros.get(url, {}).get("complementaria") for url in sin_comprobar)
    if diario or revisar_catalogos:
        urls = {atributo(l, "tvg-logo") for l, _ in entradas} - {""}
        if not diario:
            urls = {url for url in urls if (ref := referencia_logo(url, logos_previos)) and ref[0] in revisar_catalogos}
        urls = sorted(urls)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            resultado = dict(zip(urls, pool.map(
                lambda url: revisar_logo_publico(url, catalogos, logos_previos), urls
            )))
        logos_publicos = {
            **logos_publicos,
            **{clave_logo: datos for _, _, clave_logo, datos in resultado.values() if clave_logo and datos},
        }
        comprobaciones_extra = {logo: estado for logo, estado, _, _ in resultado.values()}
        incidencias, cambios, revisadas = set(), set(), set()
        for l, es_personal in entradas:
            if not diario and atributo(l, "tvg-logo") not in resultado:
                continue
            nombre = l.rsplit(",", 1)[-1].strip()
            zona = atributo(l, "group-title")
            etiqueta = f"{zona} / {nombre}"
            revisadas.add(etiqueta)
            cid, tvg = atributo(l, "tvg-id"), atributo(l, "tvg-name")
            nuevo = l
            # Un ID existente nunca se sustituye por falta temporal de programas.
            # Un ID inexistente solo se corrige si el nombre XMLTV es inequivoco.
            if (diario and cid not in por_id and (not es_personal or not cid) and not epg_sin_identidad(nombre)
                    and atributo(l, "epg-provisional") != "1"
                    and atributo(l, "epg-senal-sin-verificar") != "1"):
                candidatos = alias.get(clave(tvg), set()) if tvg else set()
                # No corregir si faltan fuentes o si el cache esta caducado.
                if completas and len(candidatos) == 1 and next(iter(candidatos)) in vigentes_comprobados:
                    destino = next(iter(candidatos))
                    nuevo = poner(nuevo, "tvg-id", destino)
                    cambios.add(f"{etiqueta}: EPG {cid or '(vacio)'} -> {destino}")
                    cid = destino

            logo = atributo(l, "tvg-logo")
            logo_revisado, estado_logo, referencia, _ = resultado.get(logo, ("", "", None, None))
            if logo_revisado != logo:
                nuevo = poner(nuevo, "tvg-logo", logo_revisado)
                previo = logos_previos.get(referencia, {})
                anterior_fijado = ""
                if previo.get("fijado"):
                    repo, ruta = referencia_logo(logo, logos_previos)
                    anterior_fijado = url_logo_catalogado(repo, previo["commit"], ruta)
                if logo_revisado != anterior_fijado:
                    cambios.add(f"{etiqueta}: logo reparado")
            elif es_personal and logo and not referencia:
                if estado_logo != "ok":
                    incidencias.add(f"{etiqueta}: logo no verificable (se conserva)")
            elif not logo or estado_logo == "roto":
                try:
                    candidato = logo_buscar(nombre, descartar=logo)
                except Exception:
                    candidato = None
                if candidato and candidato != logo and candidato not in comprobaciones_extra:
                    comprobaciones_extra[candidato] = comprobar_logo(candidato)
                if candidato and candidato != logo and comprobaciones_extra.get(candidato) == "ok":
                    nuevo = poner(nuevo, "tvg-logo", candidato)
                    cambios.add(f"{etiqueta}: logo reparado")
                else:
                    incidencias.add(f"{etiqueta}: logo ausente o no encontrado")
            elif estado_logo != "ok":
                incidencias.add(f"{etiqueta}: logo no verificable (se conserva)")
            if nuevo != l:
                reparaciones[l] = nuevo
        if not diario:
            incidencias.update(d for d in estado.get("incidencias_logos", [])
                               if d.rsplit(": logo ", 1)[0] not in revisadas)
        if diario or cambios:
            estado.update(fecha=ahora, cambios=sorted(cambios))
        estado.update(version=2, fecha_diaria=ahora if diario else fecha_diaria,
                      reparaciones=reparaciones, logos_publicos=logos_publicos,
                      incidencias_logos=sorted(incidencias), canales=len(entradas))
    estado["catalogos_aplicados"] = {**aplicados, **revisiones}
    estado["catalogos_pendientes"] = sorted(repo for repo, cat in catalogos.items() if not cat.get("vigente"))
    def aplicar(t):
        lineas = []
        for linea in t.splitlines(keepends=True):
            if not linea.startswith("#EXTINF:"):
                lineas.append(linea)
                continue
            original = linea.rstrip("\r\n")
            nueva = reparaciones.get(original, original)
            ref = referencia_logo(atributo(nueva, "tvg-logo"), logos_publicos)
            if ref:
                repo, ruta = ref
                datos = logos_publicos.get(f"{repo}/{ruta}", {})
                if datos.get("fijado"):
                    nueva = poner(nueva, "tvg-logo", url_logo_catalogado(repo, datos["commit"], ruta))
            lineas.append(nueva + linea[len(original):])
        return "".join(lineas)
    auto_revisado, personal_revisado = aplicar(automatico), aplicar(personal)
    # La programación se comprueba por ciclo usando la caché ya cargada.
    # La revisión de logos y las reparaciones mantienen el calendario diario.
    if "incidencias_logos" not in estado:
        estado["incidencias_logos"] = [
            detalle for detalle in estado.get("incidencias", [])
            if detalle.endswith((": logo ausente o no encontrado", ": logo no verificable (se conserva)"))
        ]
    ids_recientes = {
        cid for url in fuentes if url not in sin_comprobar
        for cid in registros.get(url, {}).get("canales", {})
    }
    ids_sin_comprobar = {cid for url in sin_comprobar for cid in registros.get(url, {}).get("canales", {})}
    incidencias_epg, etiquetas = set(), set()
    for texto in (auto_revisado, personal_revisado):
        for linea in texto.splitlines():
            if not linea.startswith("#EXTINF:"):
                continue
            zona = atributo(linea, "group-title")
            nombre = linea.rsplit(",", 1)[-1].strip()
            etiqueta = f"{zona} / {nombre}"
            if epg_sin_identidad(nombre):
                continue
            etiquetas.add(etiqueta)
            cid, tvg = atributo(linea, "tvg-id"), atributo(linea, "tvg-name")
            if (cid in vigentes_comprobados or atributo(linea, "epg-provisional") == "1"
                    or atributo(linea, "epg-senal-sin-verificar") == "1"):
                continue
            if cid not in por_id:
                incidencias_epg.add(f"{etiqueta}: identificador EPG sin confirmar ({cid or 'vacio'})")
            elif cid not in ids_recientes or cid in ids_sin_comprobar:
                incidencias_epg.add(f"{etiqueta}: programación no verificable; falta una guía reciente ({cid})")
            else:
                incidencias_epg.add(f"{etiqueta}: sin programas vigentes confirmados en las guías consultadas ({cid})")
                candidatos = alias.get(clave(tvg), set()) if tvg else set()
                if candidatos and cid not in candidatos:
                    incidencias_epg.add(f"{etiqueta}: nombre EPG apunta a otro identificador ({tvg})")
    estado["incidencias"] = sorted(
        incidencias_epg
        | {detalle for detalle in estado["incidencias_logos"] if detalle.rsplit(": logo ", 1)[0] in etiquetas}
        | {f"Fuente EPG sin descarga reciente: {url}" for url in desactualizadas - fallidas}
        | {f"Fuente EPG: falló la última descarga ({url})" for url in fallidas}
    )
    informe = ["", "## Mantenimiento diario", f"- Canales revisados: {estado.get('canales', 0)}",
               "- Ultima revision: " + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(estado.get("fecha_diaria", estado.get("fecha", ahora))))]
    informe += ["", "### Reparaciones"] + ["- " + x for x in estado.get("cambios", [])] if estado.get("cambios") else ["", "### Reparaciones", "- Ninguna."]
    informe += ["", "### Incidencias"] + ["- " + x for x in estado.get("incidencias", [])] if estado.get("incidencias") else ["", "### Incidencias", "- Ninguna."]
    return auto_revisado, personal_revisado, estado, informe

def finalizar(carpeta, estado):
    # La publicación verificada entrega los avisos mediante la cola de Elcano.
    if os.environ.get("ELCANO_AREA_VERIFICADA"):
        guardar_json(carpeta / "mantenimiento.json", estado)
        return
    # Credenciales exclusivamente locales; nunca se escriben en GitHub.
    config = leer_json(carpeta / "telegram.json")
    token = os.environ.get("IPTV_TELEGRAM_TOKEN") or config.get("token")
    chat = os.environ.get("IPTV_TELEGRAM_CHAT_ID") or config.get("chat_id")
    # La cola persistente es la unica que acredita cambios y recuperaciones de EPG.
    def incidencia_logo(detalle):
        return (": logo " in detalle
                and not epg_sin_identidad(detalle.split(": logo ", 1)[0].rsplit(" / ", 1)[-1]))

    actuales = {d for d in estado.get("incidencias", []) if incidencia_logo(d)}
    anteriores = {d for d in estado.get("avisado", []) if incidencia_logo(d)}
    novedades = sorted(actuales - anteriores)
    resueltas = sorted(anteriores - actuales)
    cambios = [d for d in estado.get("cambios", []) if incidencia_logo(d)] if estado.get("fecha") != estado.get("fecha_avisada") else []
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
