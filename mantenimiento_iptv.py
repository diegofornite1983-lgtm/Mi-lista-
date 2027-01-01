"""Mantenimiento conservador de metadatos M3U. No modifica enlaces ni grupos."""
import concurrent.futures
import hashlib
import unicodedata
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from functools import lru_cache
from itertools import groupby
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


def dimensiones_logo(datos):
    if datos.startswith(b"\x89PNG\r\n\x1a\n") and len(datos) >= 24 and datos[12:16] == b"IHDR":
        return int.from_bytes(datos[16:20], "big"), int.from_bytes(datos[20:24], "big")
    if datos.startswith((b"GIF87a", b"GIF89a")) and len(datos) >= 10:
        return int.from_bytes(datos[6:8], "little"), int.from_bytes(datos[8:10], "little")
    if datos[:4] == b"RIFF" and datos[8:12] == b"WEBP":
        if datos[12:16] == b"VP8X" and len(datos) >= 30:
            return 1 + int.from_bytes(datos[24:27], "little"), 1 + int.from_bytes(datos[27:30], "little")
        if datos[12:16] == b"VP8 " and len(datos) >= 30 and datos[23:26] == b"\x9d\x01\x2a":
            return int.from_bytes(datos[26:28], "little") & 0x3fff, int.from_bytes(datos[28:30], "little") & 0x3fff
        if datos[12:16] == b"VP8L" and len(datos) >= 25 and datos[20] == 47:
            medidas = int.from_bytes(datos[21:25], "little")
            return 1 + (medidas & 0x3fff), 1 + ((medidas >> 14) & 0x3fff)
    if datos.startswith(b"\xff\xd8"):
        i = 2
        while i + 4 < len(datos) and datos[i] == 255:
            i += 1
            if datos[i] == 255:
                continue
            marca = datos[i]
            i += 1
            largo = int.from_bytes(datos[i:i + 2], "big")
            if marca in {192, 193, 194, 195, 197, 198, 199, 201, 202, 203, 205, 206, 207}:
                if largo >= 8 and i + 7 <= len(datos):
                    return int.from_bytes(datos[i+5:i+7], "big"), int.from_bytes(datos[i+3:i+5], "big")
                break
            if largo < 2 or marca in (217, 218):
                break
            i += largo


@lru_cache(maxsize=256)
def medir_logo(url, limite=65536):
    if not url.startswith(("https://", "http://")):
        return "desconocido", None
    try:
        peticion = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0", "Range": f"bytes=0-{limite-1}"
        })
        with urllib.request.urlopen(peticion, timeout=7) as f:
            datos = f.read(limite)
            dimensiones = dimensiones_logo(datos)
        if limite == 64 and (datos.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
                or (datos[:4] == b"RIFF" and datos[8:12] == b"WEBP")):
            return "ok", dimensiones
        if dimensiones and 0 < min(dimensiones) <= max(dimensiones) <= 12000:
            return "ok", dimensiones
        return "desconocido", None
    except urllib.error.HTTPError as error:
        return ("roto" if error.code in (404, 410) else "desconocido"), None
    except (OSError, ValueError):
        return "desconocido", None


def suficiente(medidas):
    # Resolución de origen. La imagen se entrega sin ampliarla ni reprocesarla.
    return bool(medidas and max(medidas) >= 180 and min(medidas) >= 42)


def comprobar_logo(url, *, calidad=False):
    estado, medidas = medir_logo(url, 65536 if calidad else 64)
    return "insuficiente" if calidad and estado == "ok" and not suficiente(medidas) else estado


LOGO_ARTIFICIAL = "https://raw.githubusercontent.com/diegofornite1983-lgtm/Mi-lista-/main/logos/elcano/"
FICHA_LOGO = re.compile(r',(?=(?:[^"]*"[^"]*")*[^"]*$)')


def identidad_logo(nombre, clave_canal):
    # Solo se fusionan variantes de reproducción. El país y la señal permanecen.
    nombre = re.sub(r"[\u2b50\u2605\u2606\ufe0f]", "", nombre)
    return clave_canal(nombre)


def ficha_logo(linea):
    if not linea.startswith("#EXTINF:"):
        return ""
    campos = FICHA_LOGO.split(linea, maxsplit=1)
    return campos[1].strip() if len(campos) == 2 else ""


def logo_directo(url):
    return url.startswith(("https://", "http://")) and not url.startswith(LOGO_ARTIFICIAL)


def rango_catalogo(url):
    return int(any(url.startswith(f"https://raw.githubusercontent.com/{repo}/")
                   for repo in CATALOGOS_LOGOS))


def valorar_logos(urls, cache, *, forzar=False):
    ahora = time.time()
    urls = {u for u in urls if logo_directo(u)}
    vencidas = [u for u in urls if forzar or not 0 <= ahora - cache.get(u, {}).get("fecha", 0) < 86400]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        for u, (estado, medidas) in zip(vencidas, pool.map(medir_logo, vencidas)):
            cache[u] = {"estado": estado, "medida": medidas, "fecha": ahora}


def escoger_logo(urls, cache, preferido=""):
    def valor(url):
        ancho, alto = cache[url]["medida"]
        return (url == preferido, rango_catalogo(url), min(ancho, alto), max(ancho, alto), url)
    aptos = {u for u in urls if logo_directo(u) and cache.get(u, {}).get("estado") == "ok"
             and suficiente(cache[u].get("medida"))}
    return max(aptos, key=valor) if aptos else ""


# Catálogos ya descargados por el mantenimiento normal: no se añade otra tarea.
_CATALOGOS_LOGOS_CICLO = {}


def candidatos_catalogo_logos(grupos, clave_canal):
    """Coincidencias exactas, sin mezclar países, numeraciones o señales."""
    indice = {}
    for repo, cat in _CATALOGOS_LOGOS_CICLO.items():
        if repo not in CATALOGOS_LOGOS or not cat.get("vigente"):
            continue
        rev = cat.get("commit", "")
        if not re.fullmatch(r"[a-f0-9]{40}", rev):
            continue
        for ruta, sha in cat.get("archivos", {}).items():
            if not re.fullmatch(r"[a-f0-9]{40}", sha):
                continue
            base = Path(ruta).stem
            pais = ""
            if repo == "tv-logo/tv-logos":
                m = re.search(r"-([a-z]{2})$", base, re.I)
                if not m:
                    continue
                pais = m[1].upper()
                if pais == "GB":
                    pais = "UK"
                base = base[:m.start()].replace("-", " ")
            k = identidad_logo(base, clave_canal)
            if pais:
                if "|" in k and k.split("|", 1)[0] != pais:
                    continue
                k = pais + "|" + k.split("|", 1)[-1]
            indice.setdefault(k, {}).setdefault(repo, []).append((ruta, sha, rev))
    salida = {}
    for k, fichas in grupos.items():
        ids = {atributo(l, "tvg-id") for l in fichas}
        # Un identificador compartido por sí solo no prueba identidad de marca.
        if len(ids) != 1 or not next(iter(ids), "") or any(
            atributo(l, "epg-senal-sin-verificar") == "1" or atributo(l, "epg-provisional") == "1" for l in fichas
        ):
            continue
        claves = [k]
        # Alias de marca confirmados, solo a efectos de imagen.
        alias = {"NAVIDAD POR M+": "M+ NAVIDAD", "ONETORO TV": "ONETORO", "LA 1 TVE": "LA 1"}
        pais, sep, base = k.rpartition("|")
        if base in alias:
            claves.append((pais + sep) + alias[base])
        if "|" not in k:
            cid = next(iter(ids))
            m = re.search(r"[.]([a-z]{2})$", cid, re.I)
            if m:
                pais = m[1].upper()
                if pais == "GB":
                    pais = "UK"
                claves.extend(pais + "|" + c for c in list(claves))
            elif all("TDT ESPAÑA" in atributo(l, "group-title").upper() for l in fichas):
                claves.extend("ES|" + c for c in list(claves))
        # El catálogo dobleM no declara el país en todos sus archivos: no
        # eliminar un país explícito del nombre para forzar una coincidencia.
        por_repo = {}
        for clave in claves:
            for repo, opciones in indice.get(clave, {}).items():
                por_repo.setdefault(repo, set()).update(opciones)
        salida[k] = {repo: list(next(iter(opciones))) for repo, opciones in por_repo.items() if len(opciones) == 1}
    return salida


def renovar_logos_catalogo(grupos, estado, clave_canal, cache, *, forzar=False):
    """Detecta cambios de contenido por SHA; una fecha o resolución no basta.
    Primer ciclo registra una referencia; las novedades posteriores se validan.
    Si el catálogo es ambiguo o falla, no se sustituye una imagen sana.
    """
    datos = estado.get("renovacion_logos_v1", {})
    anteriores = datos.get("observados", {})
    pendientes = dict(datos.get("pendientes", {}))
    aplicados = dict(datos.get("aplicados", {}))
    vistos = candidatos_catalogo_logos(grupos, clave_canal)
    observados = {k: dict(v) for k, v in anteriores.items() if k in grupos}
    for k, repos in vistos.items():
        previo = anteriores.get(k, {})
        novedades = [(repo, v) for repo, v in repos.items()
                     if (repo in previo and v[1] != previo[repo][1])
                     or (k in anteriores and repo not in previo and repo in datos.get("catalogos_vistos", ())) ]
        # No seleccionar arbitrariamente entre dos catálogos que cambiaron.
        if len(novedades) == 1:
            repo, v = novedades[0]
            pendientes[k] = [repo, *v]
        elif len(novedades) > 1:
            pendientes.pop(k, None)
        observados.setdefault(k, {}).update(repos)
    elegidos = {}
    # Máximo 12 imágenes nuevas por ciclo; los fallos se reintentan con la caché existente.
    a_validar = []
    for k, v in list(pendientes.items()):
        if k not in grupos:
            pendientes.pop(k, None)
            continue
        if k not in vistos:
            continue
        repo, ruta, sha, rev = v
        actual = vistos.get(k, {}).get(repo)
        if actual is None:
            continue
        if actual[:2] != [ruta, sha]:
            pendientes.pop(k, None)
            continue
        u = url_logo_catalogado(repo, rev, ruta)
        if len(a_validar) < 12 and (forzar or time.time() - cache.get(u, {}).get("fecha", 0) >= 86400 or cache.get(u, {}).get("estado") == "ok"):
            a_validar.append((k, u, v))
    valorar_logos({u for _, u, _ in a_validar}, cache, forzar=forzar)
    for k, u, v in a_validar:
        if cache.get(u, {}).get("estado") == "ok" and suficiente(cache[u].get("medida")):
            previo = aplicados.get(k, {})
            anteriores_validos = set(previo.get("anteriores", ())) | {atributo(l, "tvg-logo") for l in grupos[k]}
            if previo.get("url"):
                anteriores_validos.add(previo["url"])
            aplicados[k] = {"fuente": v, "url": u, "anteriores": sorted(anteriores_validos)}
            pendientes.pop(k, None)
    for k, item in list(aplicados.items()):
        if k not in grupos:
            aplicados.pop(k, None)
            continue
        u = item["url"]
        presentes = {atributo(l, "tvg-logo") for l in grupos[k]}
        # No deshacer una selección manual posterior ni una actualización existente.
        if not presentes.issubset(set(item.get("anteriores", ())) | {u}):
            repo, ruta, _, _ = item["fuente"]
            def misma_ruta(url):
                partes = urllib.parse.urlsplit(url)
                piezas = urllib.parse.unquote(partes.path).lstrip("/").split("/", 3)
                return (partes.scheme == "https" and partes.netloc == "raw.githubusercontent.com"
                        and len(piezas) == 4 and "/".join(piezas[:2]) == repo and piezas[3] == ruta)
            if not all(x in set(item.get("anteriores", ())) | {u} or misma_ruta(x) for x in presentes):
                aplicados.pop(k, None)
                continue
        repo, ruta, sha, rev = item["fuente"]
        actual = vistos.get(k, {}).get(repo)
        registrado = estado.get("logos_publicos", {}).get(f"{repo}/{ruta}", {})
        if actual and registrado.get("sha") == actual[1] and registrado.get("sha") != sha and registrado.get("fijado"):
            # El mantenimiento ordinario ya ha validado una revision posterior de la misma ruta.
            nueva_url = url_logo_catalogado(repo, registrado["commit"], ruta)
            if nueva_url in presentes:
                item = {"fuente": [repo, ruta, registrado["sha"], registrado["commit"]],
                        "url": nueva_url, "anteriores": sorted(set(item.get("anteriores", ())) | {u})}
                aplicados[k] = item
                u = nueva_url
                sha, rev = registrado["sha"], registrado["commit"]
        # Si una fuente no responde, conservar la última imagen validada.
        # Mantener la ultima imagen validada incluso si hay otra pendiente,
        # una descarga falla o el catalogo retira la ruta.
        elegidos[k] = u
        estado.setdefault("logos_publicos", {})[f"{repo}/{ruta}"] = {
            "sha": sha, "commit": rev, "fijado": True
        }
    catalogos_vistos = set(datos.get("catalogos_vistos", ())) | {repo for repo, cat in _CATALOGOS_LOGOS_CICLO.items() if cat.get("vigente")}
    estado["renovacion_logos_v1"] = {"observados": observados, "pendientes": pendientes, "aplicados": aplicados, "catalogos_vistos": sorted(catalogos_vistos)}
    return elegidos



LOGOS_SENALES_VERIFICADAS = {
    "SKY SPORT GOLF IT": ("Sky.Sport.Golf.it", "italy/sky-sport-golf-it.png"),
    "SKY SPORTS GOLF": ("SkySp.Golf.HD.uk", "united-kingdom/sky-sports-golf-uk.png"),
    "SPORT TV4": ("SPORT.TV4.HD.pt", "portugal/sport-tv-4-pt.png"),
}


EPG_SIN_FEED_CONFIRMADO = {
    "GOL TV", "TNT SPORTS 1", "DISNEY JR", "DIRECT SPORT", "DIRECT SPORT 1", "DIRECT SPORT 2",
}

EVENTOS_DINAMICOS = {"LOS OTROS EVENTOS": "otros", "PREMIER LEAGUE": "premier"}


def clave_evento_dinamico(linea):
    if not linea.startswith("#EXTINF:"):
        return None
    nombre = linea.rsplit(",",1)[-1].strip().upper()
    # La identidad dinámica no depende de la carpeta, origen, resolución ni estrellas.
    nombre = " ".join(re.sub(r"(?<!\S)(?:\[(?:SHICKAT)\]|4K|F?HD|UHD|\d{3,4}P)(?=\s|$)", " ",
                              re.sub(r"[*⭐★\ufe0f]"," ",nombre)).split())
    return EVENTOS_DINAMICOS.get(nombre) or ("dinamico" if atributo(linea,"epg-evento")=="1" else None)


def ocultar_guia_evento(linea, vetadas):
    # La base personal queda recuperable. No se publica como guía actual.
    clave = clave_evento_dinamico(linea)
    actual = atributo(linea, "tvg-id")
    if not clave or not actual or actual not in vetadas:
        return linea
    if clave!="otros" and not atributo(linea,"epg-evento-dinamico"):
        linea=poner(linea,"epg-evento-base",actual)
    return re.sub(r'\s+(?:tvg-id|epg-evento-dinamico|epg-evento-provisional)="[^"]*"', "", linea, flags=re.I)


def es_evento_dinamico(linea):
    return clave_evento_dinamico(linea) is not None


def retirar_epg_evento(linea):
    clave = clave_evento_dinamico(linea)
    marca = atributo(linea, "epg-evento-dinamico")
    if clave == "otros":
        # El ciclo conserva el último ID confirmado y lo distingue de una
        # identificación de la emisión actual, también en el relevo a GitHub.
        limpia = re.sub(r'\s+(?:epg-evento-dinamico|epg-evento-base)="[^"]*"', "", linea, flags=re.I)
        return poner(limpia, "epg-evento-provisional", "1") if atributo(limpia, "tvg-id") else limpia
    if not marca:
        return linea
    anterior = atributo(linea, "epg-evento-base") if clave != "otros" else ""
    limpia = re.sub(r'\s+(?:tvg-id|epg-evento-dinamico|epg-evento-base)="[^"]*"', "", linea, flags=re.I)
    return poner(limpia, "tvg-id", anterior) if anterior else limpia


def poner_epg_evento(linea, cid):
    actual = atributo(linea, "tvg-id")
    clave = clave_evento_dinamico(linea)
    if clave == "otros":
        if not cid or any(c in cid for c in '"\r\n'):
            return linea
        linea = re.sub(r'\s+epg-evento-provisional="[^"]*"', "", linea, flags=re.I)
        return poner(poner(linea, "epg-evento-dinamico", "1"), "tvg-id", cid)
    if not clave or actual == cid:
        return linea
    if actual and not atributo(linea,"epg-evento-dinamico"):
        linea = poner(linea, "epg-evento-base", actual)
    linea = poner(linea, "epg-evento-dinamico", "1")
    return poner(linea, "tvg-id", cid)


def guia_evento_dinamico(cache, servicio, ahora):
    # La metadata debe identificar una sola señal de una guía reciente.
    def clave(valor):
        return re.sub(r"\s+", " ", valor.strip()).casefold()

    nombre = clave(servicio)
    if not nombre:
        return None
    coincidencias = {}
    for url, registro in cache.get("por_fuente", {}).items():
        fecha = registro.get("fecha", 0)
        if (registro.get("fallo") or registro.get("intento", fecha) > fecha
                or not 0 <= ahora - fecha < registro.get("frescura_maxima", 8 * 3600)):
            continue
        for cid, alias in registro.get("canales", {}).items():
            if (registro.get("vigencia", {}).get(cid, 0) > ahora
                    and nombre in {clave(valor) for valor in (cid, *alias)}):
                coincidencias.setdefault(cid, url)
    return next(iter(coincidencias.items())) if len(coincidencias) == 1 else None


LOGOS_OPERADOR = {
    "DIRECT SPORT": "https://dsports-widgets.tbxnet.com/assets/images/channels/1610.png",
    "DIRECT SPORT 1": "https://dsports-widgets.tbxnet.com/assets/images/channels/1610.png",
    "DIRECT SPORT 2": "https://dsports-widgets.tbxnet.com/assets/images/channels/1612.png",
    # Imagen corporativa sin país ni variante; la guía regional se resuelve aparte.
    "GOL TV": "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/united-states/gol-tv-us.png",
}

def logo_de_otra_variante(nombre, url, clave_canal):
    """Solo compara numeraciones del mismo nombre en el catálogo conocido."""
    ref = referencia_logo(url, {})
    if not ref or ref[0] != "tv-logo/tv-logos":
        return False
    archivo = Path(ref[1]).stem
    marca = re.fullmatch(r"(.+)-([a-z]{2})", archivo, re.I)
    if not marca:
        return False
    clave_nombre = clave_canal(nombre)
    pais, _, nombre_base = clave_nombre.rpartition("|")
    clave_logo = clave_canal(marca[1].replace("-", " "))
    numero_nombre = re.fullmatch(r"(.+) (\d+)", nombre_base)
    numero_logo = re.fullmatch(r"(.+) (\d+)", clave_logo)
    return bool(numero_nombre and numero_logo and numero_nombre[1] == numero_logo[1]
                and (numero_nombre[2] != numero_logo[2]
                     or pais and pais != marca[2].upper() and {pais, marca[2].upper()} != {"GB", "UK"}))


LOGOS_PERMANENTES_VERIFICADOS = {
    "TNT SPORTS 1": "argentina/tnt-sports-ar.png",
    "TYC SPORTS": "argentina/tyc-sports-ar.png",
}
EPG_PERMANENTES_VERIFICADAS = {
    "LA OTRA": ("La Otra", "La.Otra.es"),
    "TYC SPORTS": ("TyC Sports",),
}


def completar_permanente(linea, nombre, vigentes, *, personal=False):
    if personal:
        return linea
    identidad = identidad_orden_elcano(nombre)
    guias = EPG_PERMANENTES_VERIFICADAS.get(identidad, ())
    actual = atributo(linea, "tvg-id")
    if (identidad == "GOL TV" and actual.upper() in {"GOL", "GOL.TV.US2", "GOL.PLAY.ES", "GOL.TV"}
            or identidad == "DISNEY JR" and (re.search(r"\.(?:US\d*|PT|NL|ES)$", actual, re.I)
                                            or "DISNEY CHANNEL" in actual.upper())):
        linea = re.sub(r'\s+tvg-id="[^"]*"', "", linea, count=1, flags=re.I)
        actual = ""
    logo_actual = atributo(linea, "tvg-logo")
    operador = LOGOS_OPERADOR.get(identidad)
    incompatible = (
        identidad == "GOL TV" and urllib.parse.urlsplit(logo_actual).hostname == "statics.goltelevision.com"
        or identidad == "DIRECT SPORT 2" and logo_actual == LOGOS_OPERADOR["DIRECT SPORT 1"]
    )
    if operador and (not logo_actual or incompatible) and comprobar_logo(operador, calidad=True) == "ok":
        linea = poner(linea, "tvg-logo", operador)
    if not actual:
        confirmado = next((cid for cid in guias if cid in vigentes), "")
        linea = poner(linea, "tvg-id", confirmado)
    ruta = LOGOS_PERMANENTES_VERIFICADOS.get(identidad)
    if ruta and not atributo(linea, "tvg-logo"):
        logo = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/" + ruta
        if comprobar_logo(logo, calidad=True) == "ok":
            linea = poner(linea, "tvg-logo", logo)
    return linea


def completar_senales_verificadas(texto, vigentes, *, personal=False):
    """Completa señales verificadas respetando las imágenes elegidas por el usuario."""
    catalogo = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/"
    lineas = []
    for linea in texto.splitlines(keepends=True):
        nombre = ficha_logo(linea)
        cid = atributo(linea, "tvg-id")
        if nombre:
            linea = completar_permanente(linea, nombre, vigentes, personal=personal)
            nombre = re.sub(r"\b(?:2160P|1080P|720P|4K|FHD|UHD|HD|SD)\b|[*⭐️]",
                            " ", nombre.upper())
            nombre = " ".join(nombre.split())
            nombre = re.sub(r"^PT\s*\|\s*|\s*[([]PT[)\]]$", "", nombre)
            nombre = re.sub(r"^SPORT\.?(?:\s*)TV\s*4$", "SPORT TV4", nombre)
            if nombre in {"SKY SPORTS GOLF UK", "SKY SPORTS GOLF GB"}:
                nombre = "SKY SPORTS GOLF"
            if nombre == "SKY SPORT GOLF" and cid == "Sky.Sport.Golf.it":
                nombre = "SKY SPORT GOLF IT"
            if nombre in {"IT | SKY SPORT GOLF", "SKY SPORT GOLF (IT)", "SKY SPORT GOLF ITALIA"}:
                nombre = "SKY SPORT GOLF IT"
        if nombre in LOGOS_SENALES_VERIFICADAS:
            esperado, ruta = LOGOS_SENALES_VERIFICADAS[nombre]
            if esperado in vigentes and (not cid or not personal):
                linea = poner(linea, "tvg-id", esperado)
            logo = atributo(linea, "tvg-logo")
            recurso = urllib.parse.unquote(urllib.parse.urlsplit(logo).path).rsplit("/", 1)[-1]
            equivocado = nombre == "SPORT TV4" and bool(re.fullmatch(
                r"sport[ ._-]*tv[ ._-]*3(?:[ ._-]*(?:hz|hd|pt))*\.(?:png|jpe?g)", recurso, re.I
            ))
            if (not logo or equivocado and not personal) and comprobar_logo(catalogo + ruta, calidad=True) == "ok":
                linea = poner(linea, "tvg-logo", catalogo + ruta)
        lineas.append(linea)
    return "".join(lineas)


# Equivalencias revisadas por imagen, sin alterar el nombre, la guía o la ordenación.
ALIAS_LOGO_ELCANO = {
    "M+ LALIGA BAR": "LALIGA TV BAR", "M+ LALIGA TV BAR": "LALIGA TV BAR",
    "ES|M+ LALIGA BAR": "LALIGA TV BAR", "ES|LALIGA TV BAR": "LALIGA TV BAR",
    "ES|M+ LALIGA TV BAR": "LALIGA TV BAR",
    "M+ PLUS": "MOVISTAR PLUS", "M+ 0": "MOVISTAR PLUS",
    "LA 1 TVE": "LA 1", "NAVIDAD POR M+": "M+ NAVIDAD",
    "ONETORO TV": "ONETORO", "ONE TORO": "ONETORO", "ONE TORO TV": "ONETORO",
    "DISNEY JUNIOR": "DISNEY JR",
    "POPULAR TV MURCIA": "POPULAR TV REGION DE MURCIA",
    "ES|POPULAR TV REGION DE MURCIA": "POPULAR TV REGION DE MURCIA",
    "ES|POPULAR TV MURCIA": "POPULAR TV REGION DE MURCIA",

    "SKY SPORTS MAIN EVENT": "UK|SKY SPORTS MAIN EVENT",
    "UK SKY SKY DARTS": "UK|SKY SPORTS DARTS", "UK|SKY SKY DARTS": "UK|SKY SPORTS DARTS",
    "SKY SPORTS DARTS": "UK|SKY SPORTS DARTS",
}
LOGOS_PUBLICADOS_COTEJADOS = {
    "UK|SKY SPORTS MAIN EVENT": (
        "https://spng.pngfind.com/pngs/s/104-1042921_detroit-lions-vs-new-york-jets-sky-sports.png",
        "29149d87ee81f6c2ac3c4d2046b4d2a8ef1b7bff4392c0c5597a3ab892008502",
    ),
}


def clave_logo_elcano(nombre, clave_canal):
    base = re.sub(r"\s*\[SHICKAT\]\s*$", "", nombre, flags=re.I)
    identidad = identidad_logo(base, clave_canal)
    return ALIAS_LOGO_ELCANO.get(identidad, identidad)


def indice_logos_exactos(catalogos, clave_canal):
    indice = {}
    for repo, (rama, prefijo) in CATALOGOS_LOGOS.items():
        catalogo = catalogos.get(repo, {})
        if not re.fullmatch(r"[a-f0-9]{40}", catalogo.get("commit", "")):
            continue
        # Si una consulta falla, el último árbol verificado sigue dando identidad a sus rutas.
        for ruta, sha in catalogo.get("archivos", {}).items():
            if not ruta.startswith(prefijo) or not re.fullmatch(r"[a-f0-9]{40}", sha):
                continue
            base = Path(ruta).stem
            if repo == "tv-logo/tv-logos":
                # Excluir moscas, iconos y estilos alternativos del índice de logos de canal.
                if len(ruta.split("/")) != 3:
                    continue
                mo = re.fullmatch(r"(.+)-([a-z]{2})", base)
                if not mo or re.search(r"-(?:hz|icon|bug|alt)$", mo[1]):
                    continue
                pais = "UK" if mo[2] == "gb" else mo[2].upper()
                base = f"{pais}|{mo[1].replace('-', ' ')}"
            nombre = clave_logo_elcano(base, clave_canal)
            indice.setdefault(nombre, {}).setdefault(repo, {})[(repo, ruta)] = sha
            if repo == "tv-logo/tv-logos" and "|" in nombre:
                # Sin país explícito solo se elige si los catálogos no discrepan.
                base = nombre.split("|", 1)[1]
                indice.setdefault(base, {}).setdefault(repo, {})[(repo, ruta)] = sha
    return indice


def conservar_logo_cotejado(nombre, anteriores, estado, ahora):
    anterior = LOGOS_PUBLICADOS_COTEJADOS.get(nombre)
    if not anterior or anterior[0] not in anteriores:
        return ""
    url, huella = anterior
    cache = estado.setdefault("logos_cotejados", {})
    comprobado = cache.get(url, {})
    if comprobado.get("huella") != huella or not 0 <= ahora - comprobado.get("fecha", 0) < 86400:
        try:
            peticion = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(peticion, timeout=7) as respuesta:
                bytes_ = respuesta.read(65536)
            coincide = hashlib.sha256(bytes_).hexdigest() == huella
        except urllib.error.HTTPError as error:
            if error.code not in (404, 410):
                return url if comprobado.get("huella") == huella and comprobado.get("coincide") else ""
            coincide = False
        except (OSError, ValueError):
            return url if comprobado.get("huella") == huella and comprobado.get("coincide") else ""
        comprobado = cache[url] = {"huella": huella, "fecha": ahora, "coincide": coincide}
    return url if comprobado.get("coincide") else ""


def referencias_canonicas(opciones):
    calidad = r"(?:^|[ ._-])(?:4K|2160P|UHD|FHD|1080P|720P|HD|SD)(?:-[a-z]{2})?\Z"
    bases = {ref: sha for ref, sha in opciones.items() if not re.search(calidad, Path(ref[1]).stem, re.I)}
    candidatas = bases or opciones
    return candidatas if len(set(candidatas.values())) == 1 else {}


def asegurar_logos_elcano(texto, publicado, clave_canal, catalogos, estado, *, registros=None, forzar=False):
    """Solo acepta marcas de canal acreditadas, con independencia del vídeo y la guía."""
    catalogo_tv = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/"
    directos = {
        **LOGOS_OPERADOR,
        **{n: catalogo_tv + ruta for n, ruta in LOGOS_PERMANENTES_VERIFICADOS.items()},
        **{n: catalogo_tv + ruta for n, (_, ruta) in LOGOS_SENALES_VERIFICADAS.items()},
        "POPULAR TV REGION DE MURCIA": url_logo_catalogado("davidmuma/picons_dobleM", "master", "icon/Popular TV Región de Murcia.png"),
        "TR|BEIN SPORTS 3": url_logo_catalogado("davidmuma/picons_dobleM", "master", "icon/beIN SPORTS 3.png"),
        "LALIGA TV BAR": url_logo_catalogado("davidmuma/picons_dobleM", "master", "icon/LaLiga TV BAR.png"),
        "UK|SKY SPORTS DARTS": catalogo_tv + "united-kingdom/sky-sports-darts-uk.png",
        "UK|SKY SPORTS MAIN EVENT": catalogo_tv + "united-kingdom/sky-sports-main-event-uk.png",
    }
    dedicados = {clave_logo_elcano(n, clave_canal): u for n, u in directos.items()}
    indice = indice_logos_exactos(catalogos, clave_canal)
    ids = {atributo(linea, "tvg-id") for linea in texto.splitlines() if ficha_logo(linea)}
    conocidos = indice.keys() | dedicados.keys()
    identidad_guia = {cid: set() for cid in ids if cid}
    ahora = time.time()
    for guia in (registros or {}).values():
        fecha = guia.get("fecha", 0)
        if (guia.get("fallo") or guia.get("intento", fecha) > fecha
                or not 0 <= ahora - fecha < guia.get("frescura_maxima", 28800)):
            continue
        canales = guia.get("canales", {})
        for cid, nombres in identidad_guia.items():
            if cid in canales:
                nombres.update(clave_logo_elcano(n, clave_canal) for n in (cid, *canales[cid]))
    guias_compartidas = {"UK|SKY SPORTS DARTS": "SkySp.F1.HD.uk"}
    anteriores = {}
    for linea in publicado.splitlines():
        nombre = ficha_logo(linea)
        if nombre and atributo(linea, "elcano-gestion") == "auto-v1":
            llave = clave_logo_elcano(nombre, clave_canal)
            anteriores.setdefault(llave, set()).add(atributo(linea, "tvg-logo"))
    # El icono del XMLTV de SkySports16.mx muestra LaLiga. El picon numérico es otra imagen.
    sky_mx = "https://images.open-epg.com/20632696.png"
    datos = estado.setdefault("logos_directos", {})
    cache = datos.setdefault("cache", {})
    verificados = estado.get("logos_publicos", {})
    observados = estado.setdefault("informe_logos_ciclo", {})
    destino = {}
    def vinculadas(bloque):
        lineas = bloque.splitlines()
        for j, cabecera in enumerate(lineas[:-1]):
            if not cabecera.startswith("#EXTINF:"):
                continue
            id_ace = re.fullmatch(r"(?:acestream://|https?://[^\s]+?[?&]id=)([0-9a-f]{40})(?:[?&#]\S*)?", lineas[j+1].strip(), re.I)
            if id_ace:
                yield cabecera, id_ace[1].lower()
    previas_id = {i: cab for cab, i in vinculadas(publicado) if atributo(cab, "elcano-gestion") == "auto-v1"}
    actuales_id = dict(vinculadas(texto))
    for linea in texto.splitlines():
        nombre = ficha_logo(linea)
        if not nombre or epg_sin_identidad(nombre):
            continue
        llave = clave_logo_elcano(nombre, clave_canal)
        cid = atributo(linea, "tvg-id")
        # La identidad regional del XMLTV no invalida el picon del mismo canal ya publicado.
        # Solo admitir la URL exacta anterior, aún sujeta al catálogo y al control de roturas.
        region = re.fullmatch(r"[A-Z]{2}\s*\|\s*(.+)", nombre)
        if region and llave not in conocidos and llave in identidad_guia.get(cid, set()):
            base = clave_logo_elcano(region[1], clave_canal)
            anterior = previas_id.get(actuales_id.get(linea), "")
            if (base in conocidos and anterior and atributo(anterior, "tvg-logo")
                    and clave_logo_elcano(ficha_logo(anterior), clave_canal) == base
                    and atributo(anterior, "tvg-id") in ("", cid)):
                llave = base
            # Una guía regional confirmada puede llevar prefijo de país y la marca no.
            # Exigir ficha del mismo ID, nombre original idéntico y un único picon de dobleM.
            elif (base in conocidos and anterior and clave_logo_elcano(ficha_logo(anterior), clave_canal) == base
                  and atributo(anterior, "tvg-id") == cid and not atributo(anterior, "tvg-logo")
                  and clave_logo_elcano(atributo(linea, "tvg-name"), clave_canal) == base
                  and len(indice.get(base, {}).get("davidmuma/picons_dobleM", {})) == 1
                  and not any(k.endswith("|" + base) and k != llave for k in conocidos)):
                llave = base
        if llave == "SKY SPORTS LALIGA" and cid == "SkySports16.mx":
            anteriores_sky = anteriores.get(llave,set())
            copia = sky_mx if sky_mx in anteriores_sky and observados.get(sky_mx) != "roto" else ""
            guia_mx = (registros or {}).get("https://www.open-epg.com/files/mexico.xml.gz", {})
            if "Sky Sports 16.mx" in guia_mx.get("canales",{}).get(cid,()) and not guia_mx.get("fallo"):
                if cache.get(sky_mx,{}).get("huella_tv") == "7a45ece86a24920929f52a6e1f053c8d205be4c8c76d2994eddfab27af79533d" and 0 <= ahora-cache[sky_mx].get("fecha",0)<86400 and observados.get(sky_mx) != "roto":
                    copia = sky_mx
                else:
                    try:
                        with urllib.request.urlopen(sky_mx,timeout=5) as respuesta:
                            imagen = respuesta.read(131072)
                        correcto = (hashlib.sha256(imagen).hexdigest() ==
                                    "7a45ece86a24920929f52a6e1f053c8d205be4c8c76d2994eddfab27af79533d")
                        if correcto and dimensiones_logo(imagen):
                            cache[sky_mx] = {"estado":"ok","medida":dimensiones_logo(imagen),"fecha":ahora,"huella_tv":hashlib.sha256(imagen).hexdigest()}
                            copia = sky_mx
                        else:
                            copia = ""
                    except (OSError,ValueError):
                        pass
            destino[linea] = "", copia
            continue
        otras = identidad_guia.get(cid, set()) & conocidos
        if llave == "TR|BEIN SPORTS 3" and cid in ("Beinsports.3.tr", "beIN.SPORTS.3.tr"):
            otras = otras - {"BEIN SPORTS 3", "BEINSPORTS 3"}
        # La guía puede revelar una contradicción. Nunca concede por sí sola una identidad.
        if otras and llave not in otras and guias_compartidas.get(llave) != cid:
            destino[linea] = "", ""
            continue
        previo = anteriores.get(llave, set())
        actual = atributo(linea, "tvg-logo")
        cotejado = conservar_logo_cotejado(llave, previo, estado, ahora)
        if cotejado and observados.get(cotejado) != "roto":
            destino[linea] = "", cotejado
            continue
        directo = dedicados.get(llave)
        por_repo = [referencias_canonicas(opciones) for opciones in indice.get(llave, {}).values()]
        canonico = next((refs for refs in por_repo if refs), {})
        referencia = referencia_logo(directo, {}) if directo else min(canonico, default=None)
        opciones = {k: v for refs in por_repo for k, v in refs.items()}
        elegido = directo or (url_logo_catalogado(referencia[0], CATALOGOS_LOGOS[referencia[0]][0],
                                                 referencia[1]) if referencia else "")
        # Solo se conserva una alternativa anterior si la ruta sigue acreditando esta identidad.
        previos_validos = {u for u in previo if u and observados.get(u) != "roto"
                          and (u == directo or referencia_logo(u, verificados) in opciones)}
        observado = observados.get(actual)
        permite_actual = actual == directo or referencia_logo(actual, verificados) in opciones
        acreditados = previos_validos | ({actual} if actual and permite_actual and observado == "ok" else set())
        misma_imagen = {u for u in acreditados if u == elegido or referencia and referencia_logo(u, verificados) == referencia}
        if misma_imagen:
            elegido = actual if actual in misma_imagen and observado == "ok" else min(misma_imagen)
        reserva = min(previos_validos, default="")
        huella = opciones.get(referencia)
        verificado = verificados.get("/".join(referencia), {}) if referencia else {}
        if elegido and (elegido in acreditados or huella and huella == verificado.get("sha")) and observados.get(elegido) != "roto":
            destino[linea] = "", elegido
        else:
            destino[linea] = elegido if observados.get(elegido) != "roto" else "", reserva
    nuevos = {u for u, _ in destino.values() if u}
    for u in nuevos:
        dato = cache.get(u, {})
        if dato.get("estado") != "ok" and ahora - dato.get("fecha", 0) >= 3600:
            cache.pop(u, None)
    valorar_logos(nuevos, cache, forzar=forzar)
    salida = []
    for linea in texto.splitlines(keepends=True):
        original = linea.rstrip("\r\n")
        if original in destino:
            u, reserva = destino[original]
            dato = cache.get(u, {})
            # La identidad se decidió arriba. No penalizar la anchura de un picon exacto.
            medidas = dato.get("medida")
            valido = dato.get("estado") == "ok" and medidas and min(medidas) >= 42
            elegido = u if u and valido else reserva
            if elegido:
                # Una reserva conservada ante un fallo temporal no equivale a una descarga nueva.
                if elegido == u or observados.get(elegido) is None and elegido not in anteriores.get(
                        clave_logo_elcano(ficha_logo(original), clave_canal), ()):
                    observados[elegido] = "ok"
                linea = poner(original, "tvg-logo", elegido) + linea[len(original):]
            else:
                linea = re.sub(r'\s+\btvg-logo="[^"]*"', "", linea, count=1)
        salida.append(linea)
    return "".join(salida)


def unificar_la1(textos, cambio, *, proteger_personal=False):
    """La variante LA 1 reutiliza el logo unico y valido de LA 1 TVE."""
    def es_tve(linea):
        return (atributo(linea, 'tvg-id') == 'La 1 HD' and
                bool(re.fullmatch(r'LA 1 TVE(?:\s+(?:1080P|720P|2160P|4K|FHD|HD|SD|UHD|\*{1,2}))*',
                                  ficha_logo(linea), re.I)))

    def es_destino(linea):
        return (ficha_logo(linea).upper() == 'LA 1' and
                atributo(linea, 'tvg-id') == 'La 1 HD')

    candidatos = {atributo(l, 'tvg-logo') for t in textos for l in t.splitlines()
                  if es_tve(l)}
    if len(candidatos) != 1:
        return textos
    logo = next(iter(candidatos))
    if not logo_directo(logo) or not any(es_destino(l) and atributo(l, 'tvg-logo') != logo
                                      for t in textos for l in t.splitlines()):
        return textos
    if comprobar_logo(logo) != 'ok':
        return textos
    salida = []
    for i, t in enumerate(textos):
        lineas = []
        for l in t.splitlines(keepends=True):
            personal = proteger_personal and i == 1 and atributo(l, 'tvg-logo')
            if not personal and es_destino(l) and atributo(l, 'tvg-logo') != logo:
                cambio.add(f'{atributo(l, "group-title")} / LA 1: logo reparado')
                l = poner(l, 'tvg-logo', logo)
            lineas.append(l)
        salida.append(''.join(lineas))
    return tuple(salida)


def unificar_logos_directos(textos, estado, clave_canal, *, forzar=False):
    grupos = {}
    fichas = {}
    ahora = time.time()
    datos = estado.get("logos_directos", {})
    cache = {u:v for u,v in datos.get("cache", {}).items() if 0 <= ahora - v.get("fecha", 0) < 2 * 86400}
    previos = datos.get("elegidos", {})
    for texto in textos:
        for linea in texto.splitlines():
            if (n := ficha_logo(linea)) and not epg_sin_identidad(n):
                k = identidad_logo(n, clave_canal)
                grupos.setdefault(k, set()).add(atributo(linea, "tvg-logo"))
                fichas.setdefault(k, []).append(linea)
    por_verificar = {}
    for k, actuales in grupos.items():
        validos = {u for u in actuales if logo_directo(u)}
        # Una elección antigua no puede reintroducir una imagen que el canal ya renovó.
        if len(actuales) > 1 and validos:
            por_verificar[k] = validos
    valorar_logos({u for urls in por_verificar.values() for u in urls}, cache, forzar=forzar)
    elegidos = {}
    for k, urls in por_verificar.items():
        previo = previos.get(k, "")
        u = escoger_logo(urls, cache, previo)
        if not u and previo in urls:
            # Una elección antigua sana, aunque modesta, no es una imagen nueva.
            if cache.get(previo, {}).get("estado") == "ok":
                u = previo
        if u:
            elegidos[k] = u
    renovados = renovar_logos_catalogo(fichas, estado, clave_canal, cache, forzar=forzar)
    elegidos.update(renovados)
    # Migraciones documentadas de diseños antiguos. No fijar una preferencia
    # permanente: las renovaciones posteriores del catálogo tienen prioridad.
    # Eurosport: imágenes de las fichas oficiales de Movistar Plus (ESP/ESP2).
    migraciones = {
        "EUROSPORT 1": ("Eurosport 1 HD", "https://www.movistarplus.es/recorte/m-DP/canal/ESP.png", {
            "https://lo1.in/sp/EUROSPORT%201.png",
        }),
        "EUROSPORT 2": ("Eurosport 2", "https://www.movistarplus.es/recorte/m-DP/canal/ESP2.png", {
            "https://upload.wikimedia.org/wikipedia/commons/thumb/a/a3/Eurosport_2_Logo_%282011-2015%29.svg/330px-Eurosport_2_Logo_%282011-2015%29.svg.png",
        }),
    }
    migraciones["EUROSPORT 2 (SPORT TV)"] = migraciones["EUROSPORT 2"]
    for k, (cid, url, antiguos) in migraciones.items():
        if k not in fichas or k in renovados:
            continue
        if not all(atributo(l, "tvg-id") == cid for l in fichas[k]):
            continue
        presentes = grupos[k]
        if not presentes.issubset(antiguos | {url}):
            continue  # una selección nueva o manual no se pisa
        if not presentes.intersection(antiguos):
            continue
        valorar_logos({url}, cache, forzar=forzar)
        if cache.get(url, {}).get("estado") == "ok" and suficiente(cache[url].get("medida")):
            elegidos[k] = url
        else:
            # Si no se puede validar, conservar exactamente las imágenes presentes.
            elegidos.pop(k, None)
    cambio = set()
    def aplicar(texto, *, personal=False):
        salida=[]
        for linea in texto.splitlines(keepends=True):
            if (not (personal and atributo(linea, "tvg-logo")) and
                    (nombre := ficha_logo(linea)) and (u := elegidos.get(identidad_logo(nombre, clave_canal)))):
                if u != atributo(linea,"tvg-logo"):
                    cambio.add(f'{atributo(linea, "group-title")} / {nombre}: logo reparado')
                    linea=poner(linea,"tvg-logo",u)
            salida.append(linea)
        return "".join(salida)
    nuevos=unificar_la1(
        tuple(aplicar(t, personal=i == 1) for i, t in enumerate(textos)), cambio,
        proteger_personal=True,
    )
    estado["logos_directos"]={"cache":cache,"elegidos":{**{k:u for k,u in previos.items() if u in grupos.get(k, ())}, **elegidos}}
    if cambio:
        estado["cambios"]=sorted(set(estado.get("cambios",()))|cambio)
        estado.update(fecha=ahora,version=2)
    return nuevos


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
        if comprobar_logo(candidata, calidad=True) == "ok":
            fijado = previo is not None
            return candidata if fijado else url, "ok", clave, {
                "sha": sha, "commit": catalogo["commit"], "fijado": fijado
            }
    if previo:
        conservada = url_logo_catalogado(repo, previo["commit"], ruta)
        return conservada, "ok", clave, {**previo, "fijado": True}
    return url, comprobar_logo(url), clave, None


def conservar_logos_publicados(automatico, publicado, clave_canal, estado, *, forzar=False):
    anteriores = {}
    def identidad(linea):
        n = ficha_logo(linea)
        cid = atributo(linea, "tvg-id")
        if not n or not cid or epg_sin_identidad(n):
            return None
        k = identidad_logo(n, clave_canal)
        return (k, cid) if k else None
    for linea in publicado.splitlines():
        k = identidad(linea)
        u = atributo(linea, "tvg-logo") if k else ""
        if k and logo_directo(u):
            anteriores.setdefault(k, set()).add(u)
    candidatos = {}
    for linea in automatico.splitlines():
        k = identidad(linea)
        opciones = anteriores.get(k, set())
        if len(opciones) == 1:
            u = next(iter(opciones))
            if u != atributo(linea, "tvg-logo"):
                candidatos[k] = u
    if not candidatos:
        return automatico
    datos = estado.setdefault("logos_directos", {})
    cache = datos.setdefault("cache", {})
    valorar_logos(set(candidatos.values()), cache, forzar=forzar)
    salida = []
    for linea in automatico.splitlines(keepends=True):
        original = linea.rstrip("\r\n")
        u = candidatos.get(identidad(original), "")
        destino = LOGOS_OPERADOR.get(identidad_orden_elcano(ficha_logo(original)))
        if destino and atributo(original, "tvg-logo") == destino:
            u = ""
        if u and cache.get(u, {}).get("estado") != "roto":
            # Un fallo temporal de red no debe revertir un logo publicado.
            linea = poner(original, "tvg-logo", u) + linea[len(original):]
        salida.append(linea)
    return "".join(salida)


def revisar(
    automatico, personal, registros, fuentes, vigentes, carpeta, logo_buscar, *,
    forzar=False, catalogos_buscar=None, publicado="", clave_canal=None,
):
    estado = leer_json(carpeta / "mantenimiento.json")
    if publicado and clave_canal is not None:
        automatico = conservar_logos_publicados(automatico, publicado, clave_canal, estado, forzar=forzar)
    ahora = time.time()
    fecha_diaria = float(estado.get("fecha_diaria", estado.get("fecha", 0)))
    diario = (
        forzar or estado.get("version") != 2 or ahora - fecha_diaria >= 86400
        or (catalogos_buscar is not None and "logos_publicos" not in estado)
    )
    logos_previos = estado.get("logos_publicos", {})
    logos_publicos = logos_previos
    catalogos = catalogos_buscar() if catalogos_buscar is not None else {}
    global _CATALOGOS_LOGOS_CICLO
    _CATALOGOS_LOGOS_CICLO = catalogos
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
    incidencias_previas = {d.rsplit(": logo ", 1)[0] for d in estado.get("incidencias_logos", [])
                           if d.endswith(": logo ausente o no encontrado")}
    estado["informe_logos_ciclo"] = {}
    pendientes_auto = {
        l for l, es_personal in entradas if not es_personal
        and not re.search(r"\b(?:VS|EVENTOS?)\b|\d{1,2}:\d{2}", ficha_logo(l), re.I) and (
            not atributo(l, "tvg-logo") or f'{atributo(l, "group-title")} / {ficha_logo(l)}' in incidencias_previas)
    }
    if diario or revisar_catalogos or pendientes_auto:
        urls = {atributo(l, "tvg-logo") for l, _ in entradas} - {""}
        if not diario:
            urls = ({url for url in urls if (ref := referencia_logo(url, logos_previos))
                     and ref[0] in revisar_catalogos} | {atributo(l, "tvg-logo") for l in pendientes_auto}) - {""}
        urls = sorted(urls)
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            resultado = dict(zip(urls, pool.map(
                lambda url: revisar_logo_publico(url, catalogos, logos_previos), urls
            )))
        logos_publicos = {
            **logos_publicos,
            **{clave_logo: datos for _, _, clave_logo, datos in resultado.values() if clave_logo and datos},
        }
        estado["informe_logos_ciclo"] = {url: valor[1] for url, valor in resultado.items()}
        comprobaciones_extra = {logo: estado for logo, estado, _, _ in resultado.values()}
        incidencias, cambios, revisadas = set(), set(), set()
        for l, es_personal in entradas:
            if not diario and l not in pendientes_auto and atributo(l, "tvg-logo") not in resultado:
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
                    and identidad_orden_elcano(nombre) not in EPG_SIN_FEED_CONFIRMADO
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
            if es_personal and logo:
                if estado_logo != "ok":
                    incidencias.add(f"{etiqueta}: logo no verificable (se conserva)")
            elif logo_revisado and logo_revisado != logo and estado_logo != "roto":
                nuevo = poner(nuevo, "tvg-logo", logo_revisado)
                previo = logos_previos.get(referencia, {})
                anterior_fijado = ""
                if previo.get("fijado"):
                    repo, ruta = referencia_logo(logo, logos_previos)
                    anterior_fijado = url_logo_catalogado(repo, previo["commit"], ruta)
                if logo_revisado != anterior_fijado:
                    cambios.add(f"{etiqueta}: logo reparado")
            elif not logo or estado_logo == "roto":
                candidato = None
                if es_personal:
                    try:
                        candidato = logo_buscar(nombre, descartar=logo)
                    except Exception:
                        pass
                if candidato and candidato != logo and candidato not in comprobaciones_extra:
                    comprobaciones_extra[candidato] = comprobar_logo(candidato, calidad=True)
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
        if diario:
            estado["canales_diarios"] = len(entradas)
        estado.update(version=2, fecha_diaria=ahora if diario else fecha_diaria,
                      reparaciones=reparaciones, logos_publicos=logos_publicos,
                      incidencias_logos=sorted(incidencias), canales=len(entradas))
    estado["catalogos_aplicados"] = {**aplicados, **revisiones}
    estado["catalogos_pendientes"] = sorted(repo for repo, cat in catalogos.items() if not cat.get("vigente"))
    def aplicar(t, *, personal=False):
        lineas = []
        for linea in t.splitlines(keepends=True):
            if not linea.startswith("#EXTINF:"):
                lineas.append(linea)
                continue
            original = linea.rstrip("\r\n")
            nueva = reparaciones.get(original, original)
            logo_personal = atributo(original, "tvg-logo") if personal else ""
            if logo_personal:
                nueva = poner(nueva, "tvg-logo", logo_personal)
            ref = referencia_logo(atributo(nueva, "tvg-logo"), logos_publicos)
            if ref and not logo_personal:
                repo, ruta = ref
                datos = logos_publicos.get(f"{repo}/{ruta}", {})
                if datos.get("fijado"):
                    nueva = poner(nueva, "tvg-logo", url_logo_catalogado(repo, datos["commit"], ruta))
            lineas.append(nueva + linea[len(original):])
        return "".join(lineas)
    auto_revisado, personal_revisado = aplicar(automatico), aplicar(personal, personal=True)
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


def aclarar_clasificacion_dardos(reporte, fichas, guia, *, id_dardos, es_dardos, ahora):
    """Distingue la regla de carpeta de una asociación XMLTV corroborada."""
    fecha = guia.get("fecha", 0)
    if (guia.get("fallo") or guia.get("intento", fecha) > fecha
            or id_dardos not in guia.get("canales", {})
            or not 0 <= ahora - fecha < guia.get("frescura_maxima", 28800)
            or not any(inicio <= ahora < fin for inicio, fin in guia.get("dardos", ()))):
        return reporte
    equivalencias = {
        f"- {nombre} -> {grupo} (identidad sin confirmar; carpeta provisional)": (
            f"- {nombre} -> {grupo} (carpeta asignada por la regla provisional, "
            f"con EPG de dardos confirmada en UK1 en este ciclo como `{id_dardos}`)."
        )
        for _, _, ficha, _, nombre, grupo in fichas
        if es_dardos(nombre) and atributo(ficha, "tvg-id") == id_dardos
    }
    return [equivalencias.get(linea, linea) for linea in reporte]


def reparaciones_visibles(fichas, anteriores, clave_enlace, logos):
    def clave(ficha, enlace):
        return atributo(ficha, "elcano-gestion"), clave_enlace(enlace)

    por_enlace = {clave(ficha, enlace): ficha for _, _, ficha, enlace, _, _ in anteriores}
    cambios = []
    for _, _, ficha, enlace, nombre, grupo in fichas:
        anterior = por_enlace.get(clave(ficha, enlace))
        if anterior is None:
            continue
        logo = atributo(ficha, "tvg-logo")
        if logo and logo != atributo(anterior, "tvg-logo") and logos.get(logo) == "ok":
            cambios.append(f"{grupo} / {nombre}: logo acreditado")
    return sorted(cambios)


def cobertura_tv(cid, registros, fuentes, ahora):
    if not cid:
        return "sin identificador"
    guias = [registros[u] for u in fuentes if u in registros and cid in registros[u].get("canales",{})]
    if not guias:
        return "sin correspondencia XMLTV"
    recientes = [r for r in guias if not r.get("fallo") and r.get("intento",0)<=r.get("fecha",0)
                 and 0<=ahora-r.get("fecha",0)<r.get("frescura_maxima",28800)]
    if not recientes:
        return "fuente sin actualizar"
    tramos = [v for r in recientes for v in r.get("franjas_v1",{}).get(cid,())]
    en_curso = [tipo for inicio,fin,tipo in tramos if inicio<=ahora<fin]
    if any(en_curso):
        return "título en curso"
    if en_curso:
        return "franja sin título específico"
    if not any(r.get("vigencia",{}).get(cid,0)>ahora for r in recientes):
        return "sin programación confirmada"
    if any("franjas_v1" not in r for r in recientes):
        return "sin detalle horario"
    return "programación futura sin franja actual"


def control_vista_tv(fuentes, vistas, clave, registros, urls, meta, estado, ahora):
    """Solo motivos y tiempos en el estado privado. Los enlaces nunca salen al informe."""
    def mapa(fichas):
        return {clave(url)[1]: (atributo(h, "tvg-id"), atributo(h, "tvg-logo"))
                for _, _, h, url, _, _ in fichas if clave(url)[0] == "ace"}
    fuente = mapa(fuentes)
    mapas = [mapa(f) for f in vistas]
    diferencias = {}
    retenidas = meta.get("reservas_tv_v1", {})
    motivos = meta.get("pendientes_herencia_tv_v1", {})
    for i, (cid, logo) in mapas[0].items():
        previo = fuente.get(i)
        causas = []
        if previo and previo != (cid,logo):
            causas.append("cambio entre origen y vista")
        if not logo:
            causas.append("logo pendiente")
        elif estado.get("informe_logos_ciclo",{}).get(logo)=="roto":
            causas.append("logo roto")
        if not cid:
            causas.append("identidad EPG pendiente")
        elif cobertura_tv(cid,registros,urls,ahora) in ("fuente sin actualizar","sin correspondencia XMLTV","sin programación confirmada"):
            causas.append(cobertura_tv(cid,registros,urls,ahora))
        investigacion = meta.get("identidades_tv_v1",{}).get(i,{})
        if investigacion.get("conflicto"):
            causas.append("identidad contradictoria")
        if i in retenidas:
            causas.append("metadatos conservados")
        if i in motivos and (not logo or not cid or "incompatible" in motivos[i] or "contradictoria" in motivos[i]):
            causas.append(motivos[i])
        if causas:
            diferencias[i] = causas
    for i in set(fuente) | set().union(*(set(x) for x in mapas)):
        if i not in mapas[0] or any(m.get(i)!=mapas[0][i] for m in mapas[1:]):
            diferencias.setdefault(i,[]).append("discrepancia de variantes")
    estado["control_tv_v1"] = {"fecha":int(ahora),"total":len(mapas[0]),"motivos":diferencias}
    return diferencias


def informe_vista_publicada(fichas, estado, registros, fuentes, *, proteccion_dardos, ahora=None,
                           fichas_anteriores=(), clave_enlace=None):
    ahora = time.time() if ahora is None else ahora
    errores, temporal, comprobacion, protecciones, historico = (set() for _ in range(5))
    ids, vigentes = set(), set()
    for url in fuentes:
        guia = registros.get(url, {})
        fecha = guia.get("fecha", 0)
        if guia.get("fallo") or guia.get("intento", fecha) > fecha:
            errores.add(f"Falló la última descarga XMLTV: {url}")
        elif not 0 <= ahora - fecha < guia.get("frescura_maxima", 28800):
            comprobacion.add(f"XMLTV sin comprobación reciente: {url}")
        else:
            ids.update(guia.get("canales", {}))
            vigentes.update(cid for cid, fin in guia.get("vigencia", {}).items() if fin > ahora)
    anteriores = estado.get("incidencias_logos", [])
    pendientes_logo = {x.rsplit(": logo ", 1)[0].split(" / ", 1)[-1] for x in anteriores}
    logos = estado.get("informe_logos_ciclo", {})
    for _, _, ficha, _, nombre, grupo in fichas:
        etiqueta = f"{grupo} / {nombre}"
        cid = atributo(ficha, "tvg-id")
        if not cid and proteccion_dardos(nombre):
            protecciones.add(f"{etiqueta}: guía fuera de la franja de dardos acreditada; ID en blanco.")
        elif atributo(ficha, "epg-evento-provisional") == "1":
            detalle = "guía anterior sin ID publicado"
            if cid in vigentes:
                detalle = f"se conserva la guía anterior con programación verificada (`{cid}`)"
            elif cid in ids:
                detalle = f"se conserva el ID anterior (`{cid}`), sin programación vigente confirmada"
            elif cid:
                detalle = f"se conserva el ID anterior (`{cid}`), sin comprobación reciente de su guía"
            protecciones.add(f"{etiqueta}: {detalle}. Identidad de la señal pendiente de reconfirmación.")
        elif any(atributo(ficha, a) == "1" for a in ("epg-provisional", "epg-senal-sin-verificar")):
            protecciones.add(f"{etiqueta}: asignación provisional o señal pendiente de confirmar.")
        elif not epg_sin_identidad(nombre) and cid not in vigentes:
            if cid in ids:
                temporal.add(f"{etiqueta}: sin programación vigente confirmada ({cid}).")
            else:
                comprobacion.add(f"{etiqueta}: ID XMLTV sin confirmar ({cid or 'vacío'}).")
        logo = atributo(ficha, "tvg-logo")
        observado = logos.get(logo)
        if observado == "roto":
            errores.add(f"{etiqueta}: la última comprobación del logo devolvió un error definitivo.")
        elif observado and observado != "ok":
            comprobacion.add(f"{etiqueta}: el logo no pudo validarse en este ciclo; se conserva.")
        elif not logo and not epg_sin_identidad(nombre):
            comprobacion.add(f"{etiqueta}: logo ausente tras la validación final.")
        elif not observado and nombre in pendientes_logo:
            historico.add(f"{etiqueta}: aviso de logo de una revisión anterior, sin comprobación nueva.")
    salida = ["", "## Vista publicada", f"- Fichas actuales: {len(fichas)}"]
    grupos_tv = {}
    for _, _, ficha, _, nombre, grupo in fichas:
        tipo = cobertura_tv(atributo(ficha, "tvg-id"), registros, fuentes, ahora)
        grupos_tv.setdefault(tipo, []).append(nombre)
    for tipo, nombres in sorted(grupos_tv.items()):
        detalle = "" if tipo in ("título en curso","sin detalle horario") else " · " + ", ".join(sorted(set(nombres)))
        salida.append(f"- XMLTV · {tipo} · {len(nombres)}{detalle}")
    fecha = estado.get("fecha_diaria", 0)
    if fecha:
        marca = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(fecha))
        total = estado.get("canales_diarios")
        dato = (f"{total} fichas examinadas" if total is not None else
                f'{estado.get("canales", 0)} fichas en el contador anterior, sin distinguir revisión completa y parcial')
        salida += ["", "## Último mantenimiento diario", f"- {marca}: {dato}."]
    reparaciones = reparaciones_visibles(fichas, fichas_anteriores, clave_enlace, logos) if clave_enlace else []
    if reparaciones:
        salida += ["", f"### Reparaciones verificadas en la vista final ({len(reparaciones)})",
                   *("- " + detalle for detalle in reparaciones)]
        estado["ultima_reparacion_publicada"] = {"fecha": ahora, "detalles": reparaciones}
    elif anterior := estado.get("ultima_reparacion_publicada"):
        fecha_anterior = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(anterior["fecha"]))
        salida += ["", "### Reparaciones verificadas en una publicación anterior", f"- {fecha_anterior}",
                   *("- " + detalle for detalle in anterior["detalles"])]
    for titulo, detalles in (
        ("Errores comprobados", errores), ("Programación temporalmente sin confirmar", temporal),
        ("Comprobaciones no concluyentes", comprobacion), ("Protecciones aplicadas", protecciones),
        ("Avisos históricos", historico),
    ):
        if detalles:
            salida += ["", f"### {titulo}", *("- " + d for d in sorted(detalles))]
    if not any((errores, temporal, comprobacion, protecciones, historico)):
        salida += ["- Sin incidencias detectadas en el ciclo."]
    return salida


def categorias_informe(origen, vista, clave_enlace, anteriores=None):
    """Relaciona las etiquetas de origen con el grupo de la ficha publicada."""
    visibles = {}
    for _, _, _, enlace, _, grupo in vista:
        visibles.setdefault(clave_enlace(enlace), set()).add(grupo)

    candidatas = {}
    for _, _, _, enlace, nombre, grupo in origen:
        etiqueta = f"{grupo} / {nombre}"
        candidatas.setdefault(etiqueta, set()).update(visibles.get(clave_enlace(enlace), ()))

    resultado = dict(anteriores or {})
    for etiqueta, grupos in candidatas.items():
        if len(grupos) == 1:
            resultado[etiqueta] = next(iter(grupos))
        elif grupos:
            resultado.pop(etiqueta, None)
    return resultado


def categoria_en_detalle(detalle, categorias):
    """Cambia solo el grupo del texto, sin tocar la identidad usada en el estado."""
    prefijo = "- " if detalle.startswith("- ") else ""
    texto = detalle[len(prefijo):]
    _, separador, resto = texto.partition(" / ")
    if separador:
        for fin in reversed([*(m.start() for m in re.finditer(r": ", texto)), len(texto)]):
            categoria = categorias.get(texto[:fin])
            if categoria:
                return prefijo + categoria + separador + resto
    return detalle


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
        categorias = estado.get("categorias_informe", {})
        mensaje = "\n".join(["Mantenimiento IPTV",
                             *["Reparado: " + categoria_en_detalle(x, categorias) for x in cambios],
                             *["Aviso: " + categoria_en_detalle(x, categorias) for x in novedades],
                             *["Resuelto: " + categoria_en_detalle(x, categorias) for x in resueltas]])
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


FAMILIAS_NUMERADAS_V1 = (
    'M+ LALIGA', 'DAZN LALIGA', 'LALIGA TV HYPERMOTION', 'M+ LIGA DE CAMPEONES',
    'M+ BALONCESTO', 'DAZN BALONCESTO', 'M+ DEPORTES', 'M+ VAMOS', 'M+ GOLF',
    'DAZN F1', 'DAZN MOTOGP', 'EUROSPORT', 'DAZN', 'NBA LEAGUE PASS',
)


def nombre_orden_elcano(nombre):
    nombre = unicodedata.normalize('NFKD', nombre.upper())
    nombre = ''.join(c for c in nombre if not unicodedata.combining(c))
    nombre = nombre.replace('⭐', '').replace('\ufe0f','').strip()
    calidad = r"(?:2160[PI]|1080[PI]|720[PI]|4K|FHD|UHD|HD|SD)(?: ?(?:25|30|50|60)(?:HZ|FPS)?)?"
    variante = re.compile(r"(?:\s*\*+|\s*\[SHICKAT\]|\s+(?:" + calidad
                          + r"|\(" + calidad + r"\)|\[" + calidad + r"\])|\s+OP\.\s*\d+)\s*$")
    while (nuevo := variante.sub("", nombre).strip()) != nombre:
        nombre = nuevo
    return re.sub(r'\s+', ' ', nombre)


def identidad_orden_elcano(nombre):
    nombre = nombre_orden_elcano(nombre)
    if nombre in ('M+ 0', 'M+ PLUS', 'MOVISTAR PLUS'):
        return 'MOVISTAR PLUS'
    if nombre in ('LA 1 TVE', 'LA 1'):
        return 'LA 1'
    if re.fullmatch(r'LA 2(?: (?:HD|FHD|UHD|4K|2160P|1080P|720P|SD))?(?: (?:TVE|RTVE))?|(?:TVE|RTVE) 2', nombre):
        return 'LA 2'
    if nombre in ('LA OTRA', 'LAOTRA'):
        return 'LA OTRA'
    if re.fullmatch(r'TNT SPORT(?: \d+)?', nombre):
        return nombre.replace('TNT SPORT', 'TNT SPORTS', 1)
    if nombre in ('DISNEY JUNIOR', 'DISNEY JR.'):
        return 'DISNEY JR'
    if nombre in ('ONE TORO', 'ONE TORO TV', 'ONETORO', 'ONETORO TV'):
        return 'ONETORO TV'
    return nombre


def identidad_agrupacion(nombre, identidad_original):
    nombre = re.sub(r"\s*\[SHICKAT\]\s*$", "", nombre, flags=re.IGNORECASE)
    identidad = identidad_original(nombre)
    variante = re.fullmatch(r"((?:M\+|DAZN) LALIGA(?: \d+)?) HDR(?: \(SOLO EVENTOS\))?", identidad)
    return variante[1] if variante else identidad


def agrupar_vista(texto, *, entradas, identidad_original, familias, clave_enlace,
                 origen_elcano, resultados=None, resoluciones=None):
    """Conserva las posiciones de los comentarios que separan las fichas."""
    lineas, fichas = entradas(texto)
    resultados = resultados or {}
    origen_elcano = set(origen_elcano)
    posiciones = {}

    def orden_fuente(ficha):
        id_enlace = clave_enlace(ficha[3])
        estado = resultados.get(id_enlace)
        if estado == "reproduce":
            if id_enlace in origen_elcano:
                return 0
            return 1
        if nombre_orden_elcano(ficha[4]) == "M+ LALIGA BAR":
            return 5
        return 4 if estado == "no_reproduce" else 3

    def prioridad(ficha):
        fuente = orden_fuente(ficha)
        plus = nombre_orden_elcano(ficha[4]) == "M+ PLUS"
        if resoluciones is None:
            return (plus, fuente)
        enlace = clave_enlace(ficha[3])
        if resultados.get(enlace) == "reproduce":
            # Solo cuenta la altura medida. Una señal OK sin medida precede a las pendientes.
            return (0, -resoluciones.get(enlace, 0), fuente, plus)
        return (2 if resultados.get(enlace) == "no_reproduce" else 1, fuente, plus)

    for carpeta, seccion in groupby(fichas, key=lambda ficha: ficha[5]):
        seccion = list(seccion)
        grupos = {}
        familias_presentes = {}
        for ficha in seccion:
            identidad = identidad_agrupacion(ficha[4], identidad_original)
            if identidad == "M+ LALIGA BAR":
                identidad = "M+ LALIGA"
            grupos.setdefault(identidad, []).append(ficha)
            familia = identidad
            numero = -1
            for base in familias:
                coincidencia = re.fullmatch(re.escape(base) + r"(?: (\d+))?", identidad)
                if coincidencia:
                    familia = base
                    if coincidencia[1]:
                        numero = int(coincidencia[1])
                    break
            familias_presentes.setdefault(familia, {})[identidad] = numero

        ordenadas = []
        familias_ordenadas = list(familias_presentes)
        if carpeta == "📺 TDT ESPAÑA" and {"LA 1", "LA 2"} <= familias_presentes.keys():
            familias_ordenadas.remove("LA 2")
            familias_ordenadas.insert(familias_ordenadas.index("LA 1") + 1, "LA 2")
        for familia in familias_ordenadas:
            grupo = familias_presentes[familia]
            for identidad in sorted(grupo, key=grupo.get):
                ordenadas.extend(sorted(grupos[identidad], key=prioridad))
        for hueco, ficha in zip(seccion, ordenadas, strict=True):
            posiciones[hueco[0]] = (hueco[1], lineas[ficha[0]:ficha[1]])

    salida = []
    indice = 0
    while indice < len(lineas):
        if indice in posiciones:
            indice, bloque = posiciones[indice]
            salida.extend(bloque)
        else:
            salida.append(lineas[indice])
            indice += 1
    nuevo = "".join(salida)
    otras_lineas, otras = entradas(nuevo)

    def componentes(lineas_m3u, entradas_m3u):
        bloques, fuera = [], []
        anterior = 0
        for inicio, fin, *_ in entradas_m3u:
            fuera.extend(lineas_m3u[anterior:inicio])
            bloques.append(tuple(lineas_m3u[inicio:fin]))
            anterior = fin
        fuera.extend(lineas_m3u[anterior:])
        return Counter(bloques), fuera

    if ([f[5] for f in fichas] != [f[5] for f in otras]
            or componentes(lineas, fichas) != componentes(otras_lineas, otras)):
        raise ValueError("El orden alteró una ficha, una categoría o un comentario.")
    return nuevo
