import datetime
import os
import shutil
import urllib.parse
import gzip
import io
import json
import re
import sys
import time
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

if __name__ == "__main__" and os.environ.get("ELCANO_AREA_VERIFICADA") != str(Path(__file__).resolve().parent):
    import subprocess
    ejecutor = Path(os.environ["LOCALAPPDATA"]) / "Mi-lista-IPTV" / "operacion" / "elcano_seguro.py"
    if not ejecutor.is_file():
        sys.exit("No se encontró el ejecutor seguro de Elcano. Las listas se conservan.")
    sys.exit(subprocess.call([sys.executable, "-B", str(ejecutor), str(Path(__file__).resolve().parent), "--solo-listas"]))

# ==========================================================
# CONFIGURACION
# ==========================================================

CARPETA_LISTAS = Path(__file__).resolve().parent
FORZAR_METADATOS = os.environ.get("ELCANO_FORZAR_METADATOS") == "1"

IPNS_HASH = "k51qzi5uqu5dh5qej4b9wlcr5i6vhc7rcfkekhrxqek5c9lk6gdaiik820fecs"

URLS_ELCANO = [
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"http://127.0.0.1:8080/ipns/{IPNS_HASH}/hashes.json",
    f"https://ipfs.bytokyo.dpdns.org/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://ipfs2.bytokyo.dpdns.org/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://tokyo2.elcano-ipfs.workers.dev/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://ipfs.io/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://gateway.pinata.cloud/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://cloudflare-ipfs.com/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://dweb.link/ipns/{IPNS_HASH}/hashes_acestream.m3u",
    f"https://w3s.link/ipns/{IPNS_HASH}/hashes_acestream.m3u",
]

archivo_casa = CARPETA_LISTAS / "Mi lista acestream"
archivo_tailscale = CARPETA_LISTAS / "Canales m3u"
archivo_amigos = CARPETA_LISTAS / "lista-amigos"

# LOGOTIPO LIMPIO SIN ESPACIOS NI PARENTESIS (MOVISTAR PLUS Y M+ 0)
URL_LOGO_PERSONAL = "https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon/Movistar%20Plus.png"

TGV_ID_MOVISTAR_UNIFICADO = "Movistar Plus HD"

GROUP_TITLE = "⭐ ELCANO [MÁXIMA CALIDAD]"

URLS_EPG = [
    "https://raw.githubusercontent.com/davidmuma/EPG_dobleM/refs/heads/master/guiatv.xml",
    "https://epgshare01.online/epgshare01/epg_ripper_US_SPORTS1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_US2.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_NL1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_PT1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz",
    "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz",
]
CACHE_EPG = CARPETA_LISTAS / "cache_ids_epg.json"
URLS_EPG_BASE = tuple(URLS_EPG)
URL_EPG_ESPORT3 = "https://www.open-epg.com/files/spain.xml.gz"
URLS_EPG.append(URL_EPG_ESPORT3)
URL_EPG_SKY_MX = "https://www.open-epg.com/files/mexico.xml.gz"
ID_EPG_SKY_MX = "SkySports16.mx"
URLS_EPG.append(URL_EPG_SKY_MX)
BASE_EPG = "https://epgshare01.online/epgshare01/"
CARPETA_LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Mi-lista-IPTV"
CACHE_AUTO = CARPETA_LOCAL / "metadatos.json"
try:
    META_AUTO = json.loads(CACHE_AUTO.read_text(encoding="utf-8"))
except Exception:
    META_AUTO = {}
for u in META_AUTO.get("fuentes", []):
    if re.fullmatch(re.escape(BASE_EPG) + r"epg_ripper_[A-Z0-9_]+\.xml\.gz", u) and u not in URLS_EPG:
        URLS_EPG.append(u)


DOMINIOS_SUCIOS = (
    "adslzone.net",
    "movistarplus.es/recorte",
    "fandom.com",
    "wikia.nocookie.net",
    "pbs.twimg.com/profile_images",
    "yt3.googleusercontent.com",
    "hearstapps",
    "vhv.rs",
    "pngegg",
    "bluestacks",
    "arcpublishing",
    "sincroguia",
    "sportsvideo",
)

# ==========================================================
# COMPROBAR ARCHIVO PRINCIPAL
# ==========================================================

if not archivo_casa.is_file():
    sys.exit(
        f"ERROR: No se encuentra el archivo '{archivo_casa}'. "
        "No se modifica ningun archivo."
    )

try:
    contenido_casa = archivo_casa.read_bytes().decode("utf-8-sig")
except UnicodeDecodeError:
    try:
        contenido_casa = archivo_casa.read_bytes().decode("latin-1")
    except Exception as error:
        sys.exit(f"ERROR leyendo la lista principal: {error}")

salto = "\r\n" if "\r\n" in contenido_casa else "\n"

# ==========================================================
# LOCALIZAR Y PROTEGER LAS CARPETAS PERSONALES
# ==========================================================

lineas_casa = contenido_casa.splitlines(keepends=True)

marcador_personal = re.compile(
    r"^\s*#?\s*(CARPETA:|ZONA PERSONAL:|SECCI[ÓO]N:)",
    re.IGNORECASE,
)

indice_personal = None

for indice, linea in enumerate(lineas_casa):
    if marcador_personal.search(linea):
        indice_personal = indice
        break

if indice_personal is None:
    sys.exit(
        "ERROR DE SEGURIDAD: No se ha encontrado el comienzo "
        "de tus carpetas personales (CARPETA:, ZONA PERSONAL: "
        "o SECCION:). No se modifica ni sobrescribe ningun archivo."
    )

inicio_personal = indice_personal

while inicio_personal > 0:
    anterior = lineas_casa[inicio_personal - 1].strip()

    if not anterior or re.fullmatch(r"#\s*=+", anterior):
        inicio_personal -= 1
    else:
        break

cuerpo_personal = "".join(lineas_casa[inicio_personal:])

# ==========================================================
# DESCARGAR ELCANO (PROBANDO VARIAS URLS)
# ==========================================================

fuente_elcano = None
errores_descarga = []

for url_intento in URLS_ELCANO:
    try:
        peticion = urllib.request.Request(
            url_intento,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Accept": "*/*",
            },
        )

        with urllib.request.urlopen(peticion, timeout=30) as respuesta:
            texto_leido = respuesta.read().decode("utf-8-sig", errors="replace")
            if "#EXTINF:" in texto_leido or "acestream://" in texto_leido:
                fuente_elcano = texto_leido
                print(f"Fuente cargada desde: {url_intento}")
                break
            else:
                errores_descarga.append(
                    f"{url_intento} -> Respuesta sin formato M3U (#EXTINF:)"
                )
    except Exception as error:
        errores_descarga.append(f"{url_intento} -> {error}")

if not fuente_elcano:
    sys.exit(
        "ERROR descargando Elcano desde todas las URLs disponibles:\n"
        + "\n".join(errores_descarga)
        + "\nNo se modifica ningun archivo."
    )

# ==========================================================
# FUNCIONES AUXILIARES Y REFERENCIA DE CARPETAS PERSONALES
# ==========================================================


def normalizar(texto):
    texto = unicodedata.normalize("NFD", texto)
    texto = "".join(
        caracter for caracter in texto if unicodedata.category(caracter) != "Mn"
    )
    return texto.upper().strip()


def clave_canal(texto):
    n = normalizar(texto)
    n = re.sub(r"[⭐⭐️*]", "", n)
    n = re.sub(
        r"\b(1080P|720P|4K|FHD|HD|SD|SHICKAT|ELCANO|CANO|SOLO EVENTOS)\b",
        "",
        n,
    )
    n = re.sub(r"\[.*?\]|\(.*?\)", "", n)
    n = re.sub(r"\s+[0-9A-F]{3,5}\b", "", n)
    n = re.sub(r"#\d+", "", n)
    n = n.replace("MOVISTAR+", "M+")
    n = n.replace("LA LIGA", "LALIGA").replace("FORMULA 1", "F1")
    n = re.sub(r"\s+", " ", n).strip()
    return n


def extraer_mapa_personal(texto_personal):
    mapa = {}
    for linea in texto_personal.splitlines():
        if not linea.startswith("#EXTINF:") or "," not in linea:
            continue
        m_id = re.search(r'tvg-id="([^"]+)"', linea, flags=re.IGNORECASE)
        if not m_id:
            continue
        nombre_c = linea.rsplit(",", 1)[-1].strip()
        k = clave_canal(nombre_c)
        if k and k not in mapa:
            mapa[k] = m_id.group(1)
    return mapa


def clave_epg_segura(nombre):
    # Conserva numeros, paises y signos + para no confundir canales hermanos.
    n = clave_canal(nombre)
    n = re.sub(r"\s+OP\.\s*\d+$", "", n)
    return re.sub(r"[\s._-]+", "", n)


def fecha_xmltv(valor):
    try:
        return datetime.datetime.strptime(valor.strip(), "%Y%m%d%H%M%S %z").timestamp()
    except (ValueError, AttributeError):
        return 0


# Pistas de pais: no inferir un pais a partir de un nombre ambiguo.
PAISES_EPG = {
    "DE": ("DE", "GERMANY", "ALEMANIA", "DEUTSCHLAND"),
    "UK": ("UK", "GB", "UNITED KINGDOM", "REINO UNIDO"),
    "FR": ("FR", "FRANCE", "FRANCIA"),
    "EG": ("EG", "EGYPT", "EGIPTO"),
    "AR": ("AR", "ARGENTINA"), "BR": ("BR", "BRAZIL", "BRASIL"),
    "MX": ("MX", "MEXICO"), "CA": ("CA", "CANADA"),
    "AU": ("AU", "AUSTRALIA"), "BE": ("BE", "BELGIUM", "BELGICA"),
    "CH": ("CH", "SWITZERLAND", "SUIZA"), "AT": ("AT", "AUSTRIA"),
    "PL": ("PL", "POLAND", "POLONIA"), "SA": ("SA", "SAUDI ARABIA"),
    "AE": ("AE", "UAE"), "MA": ("MA", "MOROCCO", "MARRUECOS"),
    "GR": ("GR", "GREECE", "GRECIA"), "RO": ("RO", "ROMANIA", "RUMANIA"),
    "IN": ("IN", "INDIA"), "JP": ("JP", "JAPAN", "JAPON"),
    "ES": ("ES", "SPAIN", "ESPANA"), "PT": ("PT", "PORTUGAL"),
    "IT": ("IT", "ITALY", "ITALIA"), "TR": ("TR", "TURKEY", "TURQUIA"),
    "NL": ("NL", "NETHERLANDS", "HOLANDA"), "US": ("US", "USA"),
}


def pais_y_nombre(nombre):
    n = normalizar(nombre)
    n = re.sub(r"\b(1080P|720P|4K|FHD|HD|SD|UHD)\b|[*⭐️]", "", n).strip()
    n = re.sub(r"\s+OP\.\s*\d+$", "", n).strip()
    prefijo = re.match(r"^(?:\[([A-Z]{2})\]|\(([A-Z]{2})\)|([A-Z]{2})\s*[:|])\s*(.+)$", n)
    if prefijo:
        codigo = next(x for x in prefijo.groups()[:3] if x)
        return ("UK" if codigo == "GB" else codigo), prefijo[4].strip()
    for codigo, alias in PAISES_EPG.items():
        for a in sorted(alias, key=len, reverse=True):
            patron = r"(?:\s+|\s*[\[(])" + re.escape(a) + r"[\])]?\s*$"
            if re.search(patron, n):
                return codigo, re.sub(patron, "", n).strip()
    m = re.search(r"[\[(]([A-Z]{2})[\])]\s*$", n)
    if m:
        return m.group(1), n[:m.start()].strip()
    return None, nombre


def descubrir_fuentes():
    paises = set()
    for linea in fuente_elcano.splitlines():
        if linea.startswith("#EXTINF:") and "," in linea:
            pais, _ = pais_y_nombre(linea.rsplit(",", 1)[-1])
            if pais:
                paises.add(pais)
    cubiertos = {m.group(1) for u in URLS_EPG if (m := re.search(r"epg_ripper_([A-Z]{2})", u))}
    pendientes = paises - cubiertos
    if not pendientes:
        return
    try:
        req = urllib.request.Request(BASE_EPG, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as f:
            catalogo = f.read(2_000_000).decode("utf-8", errors="replace")
        archivos = set(re.findall(r"epg_ripper_[A-Z0-9_]+\.xml\.gz", catalogo))
        for pais in sorted(pendientes):
            codigos = ("UK", "GB") if pais == "UK" else (pais,)
            opciones = sorted(a for a in archivos if any(re.fullmatch(r"epg_ripper_" + c + r"\d+\.xml\.gz", a) for c in codigos))
            for archivo in opciones[:2]:
                url = BASE_EPG + archivo
                if url not in URLS_EPG:
                    URLS_EPG.append(url)
    except Exception as error:
        print(f"AVISO catalogo EPG: {error}")


descubrir_fuentes()


TITULOS_SIN_PROGRAMACION = {
    "SIN PROGRAMACION",
    "PROGRAMACION NO DISPONIBLE",
    "NO HAY PROGRAMACION",
    "DISFRUTA DE DAZN EN MOVISTAR PLUS",
}


def leer_guia_xmltv(archivo, ahora):
    canales, nombres, vigencia = {}, {}, {}
    raiz = None
    for evento, elemento in ET.iterparse(archivo, events=("start", "end")):
        if raiz is None:
            raiz = elemento
        if evento != "end":
            continue
        etiqueta = elemento.tag.rsplit("}", 1)[-1]
        if etiqueta == "channel":
            cid = (elemento.attrib.get("id") or "").strip()
            if cid:
                displays = [" ".join("".join(d.itertext()).split()) for d in elemento
                            if d.tag.rsplit("}", 1)[-1] == "display-name"]
                canales[cid] = displays
                nombres[cid] = {normalizar(texto) for texto in displays}
        elif etiqueta == "programme":
            cid = elemento.attrib.get("channel", "")
            inicio = fecha_xmltv(elemento.attrib.get("start", ""))
            fin = fecha_xmltv(elemento.attrib.get("stop", ""))
            if cid and fin > ahora and 0 < inicio < ahora + 48 * 3600 and fin > inicio:
                campos = {}
                for hijo in elemento:
                    campo = hijo.tag.rsplit("}", 1)[-1]
                    if campo in ("title", "sub-title", "desc"):
                        campos.setdefault(campo, set()).add(normalizar(" ".join("".join(hijo.itertext()).split())).strip(" ."))
                titulos = campos.get("title", set()) - TITULOS_SIN_PROGRAMACION - {""}
                etiquetas = nombres.get(cid, set())
                metadatos = (campos.get("sub-title", set()) | campos.get("desc", set())) - etiquetas - titulos - {""}
                if titulos - etiquetas or (titulos and metadatos):
                    vigencia[cid] = max(vigencia.get(cid, 0), fin)
        else:
            continue
        raiz.clear()
    if not canales:
        raise ValueError("EPG sin canales")
    return canales, {cid: fin for cid, fin in vigencia.items() if cid in canales}


def descargar_guia_xmltv(respuesta, ahora):
    with io.BufferedReader(respuesta) as datos:
        if datos.peek(2).startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=datos) as comprimido:
                return leer_guia_xmltv(comprimido, ahora)
        return leer_guia_xmltv(datos, ahora)


def cargar_ids_epg():
    """Lee IDs reales de XMLTV para completar tvg-id antes de escribir la M3U."""
    ahora = time.time()
    cache = {}
    try:
        cache = json.loads(CACHE_EPG.read_text(encoding="utf-8"))
    except Exception:
        pass
    anteriores = cache.get("por_fuente", {})
    registros = {}
    hubo_consulta = False
    for url in URLS_EPG:
        previo = anteriores.get(url, {})
        es_guia_sky = url == URL_EPG_SKY_MX
        intervalo = 86400 if es_guia_sky else 6 * 3600
        ultima_consulta = previo.get("intento", previo.get("fecha", 0))
        if ((not FORZAR_METADATOS or es_guia_sky)
                and cache.get("version") == 2 and previo.get("analisis") == 2
                and 0 <= ahora - float(ultima_consulta) < intervalo):
            registros[url] = previo
            continue
        hubo_consulta = True
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=35) as respuesta:
                canales_epg, vigencia = descargar_guia_xmltv(respuesta, ahora)
            if es_guia_sky:
                if ID_EPG_SKY_MX not in canales_epg:
                    raise ValueError("La fuente de México no devolvió el canal Sky Sports 16")
                canales_epg = {ID_EPG_SKY_MX: canales_epg[ID_EPG_SKY_MX]}
                vigencia = {ID_EPG_SKY_MX: vigencia[ID_EPG_SKY_MX]} if ID_EPG_SKY_MX in vigencia else {}
            registros[url] = {"canales": canales_epg, "vigencia": vigencia, "fecha": ahora, "analisis": 2}
        except Exception as error:
            print(f"AVISO EPG: {url}: {error}")
            if es_guia_sky:
                # Open-EPG solicita una consulta diaria. Conservar la última guía válida.
                registros[url] = {**previo, "intento": ahora, "analisis": 2}
            elif previo:
                registros[url] = previo if previo.get("analisis") == 2 else {**previo, "vigencia": {}}
        if es_guia_sky:
            registros[url]["frescura_maxima"] = intervalo
            registros[url]["complementaria"] = True
    if registros and hubo_consulta:
        try:
            CACHE_EPG.write_text(json.dumps({"version": 2, "timestamp": ahora, "fuentes": URLS_EPG, "por_fuente": registros}, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass

    ids = set()
    nombres = {}
    candidatos = {}
    vigentes = set()
    for url in URLS_EPG:
        registro = registros.get(url, {})
        for cid, displays in registro.get("canales", {}).items():
            ids.add(cid)
            if registro.get("vigencia", {}).get(cid, 0) > ahora:
                vigentes.add(cid)
            for display in displays:
                clave = clave_canal(display)
                if clave:
                    nombres.setdefault(clave, cid)
                segura = clave_epg_segura(display)
                if segura:
                    candidatos.setdefault(segura, []).append(cid)
    # Si alguna fuente falla, conserva los IDs conocidos: no borres metadatos por una caida.
    if len(registros) < len(URLS_EPG):
        ids.update(cache.get("ids", []))
        for clave, cid in cache.get("nombres", {}).items():
            nombres.setdefault(clave, cid)
    return ids, nombres, candidatos, vigentes


def buscar_id_epg(nombre):
    """Busca el ID XMLTV por nombre exacto y después por alias controlados."""
    clave = clave_canal(nombre)

    preferidos = {
        "BEIN SPORTS TR": ("Beinsports.tr", "beIN.SPORTS.1.tr"),
        "BEIN SPORTS 2 TR": ("Beinsports.2.tr", "beIN.SPORTS.2.tr"),
        "BEIN SPORTS 3 TR": ("Beinsports.3.tr", "beIN.SPORTS.3.tr"),
        "SPORT TV+": ("SPORT.TV+.HD.pt", "PT | Sport TV +"),
        "NBA LEAGUE PASS": ("NBA.League.Pass.1.us2", "NBA.League.Pass.2.us2", "NBA.League.Pass.3.us2", "NBA.League.Pass.4.us2"),
    }
    for id_candidato in preferidos.get(clave, ()):
        if id_candidato in IDS_EPG_DISPONIBLES:
            return id_candidato

    # Una coincidencia exacta normalizada con programas vigentes tiene prioridad.
    exactos = list(dict.fromkeys(CANDIDATOS_EPG.get(clave_epg_segura(nombre), [])))
    activos = [cid for cid in exactos if cid in EPG_VIGENTES]
    if len(activos) == 1:
        return activos[0]
    if len(activos) > 1:
        return epg_internacional(nombre)
    if len(exactos) == 1:
        return exactos[0]
    if exactos:
        return None
    if clave in MAPA_EPG_NOMBRE:
        return MAPA_EPG_NOMBRE[clave]

    alias = {
        "ESPORT3": (
            "ESPORT 3",
            "TV3 ESPORTS",
            "ESPORT3 HD",
        ),
        "NBA LEAGUE PASS": (
            "NBA LEAGUE PASS",
            "NBA LEAGUE PASS 1",
            "NBA LEAGUE PASS 2",
            "NBA LEAGUE PASS 3",
            "NBA LEAGUE PASS HD",
            "NBA LEAGUE PASS 1080P",
        ),
        "NBA ESPN": (
            "ESPN NBA",
            "NBA ON ESPN",
            "ESPN",
        ),
        "UFC": (
            "UFC",
            "UFC HD",
            "UFC TV",
            "UFC TV HD",
            "UFC FIGHT PASS",
            "UFC FIGHT PASS HD",
            "UFC NETWORK",
            "UFC NETWORK HD",
        ),
          "BEIN SPORTS 3 TR": (
            "BEIN SPORTS 3",
            "BEIN SPORTS 3 HD",
            "BEIN SPORTS 3 TURKEY",
        ),
        "BEIN SPORTS TR": (
            "BEIN SPORTS HABER",
            "BEIN SPORTS TR HD",
            "BEIN SPORTS TURKEY",
        ),
        "BEIN SPORTS 2 TR": (
            "BEIN SPORTS 2",
            "BEIN SPORTS 2 HD",
            "BEIN SPORTS 2 TURKEY",
        ),
        "DAZN LALIGA 3": (
            "DAZN LALIGA 3 HD",
            "DAZN LALIGA 3",
        ),
    }

    for candidato in alias.get(clave, ()):
        id_real = MAPA_EPG_NOMBRE.get(clave_canal(candidato))
        if id_real:
            return id_real

    if clave == "BEIN SPORTS 3 TR":
        for id_candidato in (
            "beIN.SPORTS.3.tr",
            "Beinsports.3.tr",
        ):
            if id_candidato in IDS_EPG_DISPONIBLES:
                return id_candidato
    if clave == "BEIN SPORTS 2 TR":
        for id_candidato in (
            "beIN.SPORTS.2.tr",
            "Beinsports.2.tr",
            "bein-sports-2-tr",
        ):
            if id_candidato in IDS_EPG_DISPONIBLES:
                return id_candidato

    if clave == "NBA LEAGUE PASS":
        candidatos_nba = sorted(
            (
                (nombre_epg, id_epg)
                for nombre_epg, id_epg in MAPA_EPG_NOMBRE.items()
                if nombre_epg.startswith("NBA LEAGUE PASS ")
                and id_epg in IDS_EPG_DISPONIBLES
            ),
            key=lambda item: item[0],
        )
        if candidatos_nba:
            return candidatos_nba[0][1]

    if clave in ("NBA LEAGUE PASS", "UFC"):
        tokens = clave.split()
        candidatos = []
        for k, v in MAPA_EPG_NOMBRE.items():
            palabras = k.split()
            if len(palabras) >= len(tokens) and palabras[: len(tokens)] == tokens:
                candidatos.append((k, v))
        candidatos.sort(key=lambda item: (len(item[0]), item[0]))
        if candidatos:
            return candidatos[0][1]

    # No adivinar por prefijo: Canal 1 y Canal 2 pueden ser distintos.

    return None


BEIN_TURQUIA = {"BEIN SPORTS TR", "BEIN SPORTS 2 TR", "BEIN SPORTS 3 TR"}


def pais_sin_regla_fija(nombre):
    pais, _ = pais_y_nombre(nombre)
    return pais and pais != "ES" and clave_canal(nombre) not in BEIN_TURQUIA


def ajustar_id_con_epg(linea, nombre):
    """Asegura que tvg-id coincida con un channel id real de XMLTV."""
    if not IDS_EPG_DISPONIBLES:
        return linea

    actual = re.search(
        r'tvg-id="([^"]*)"',
        linea,
        flags=re.IGNORECASE,
    )

    clave = clave_canal(nombre)
    if pais_sin_regla_fija(nombre):
        if not actual or actual.group(1) not in EPG_VIGENTES:
            id_regional = epg_internacional(nombre)
            if id_regional:
                linea = poner_atributo(linea, "tvg-id", id_regional)
        return poner_atributo(linea, "tvg-name", nombre)

    if clave in ("NBA LEAGUE PASS", "UFC", "BEIN SPORTS TR", "BEIN SPORTS 3 TR", "BEIN SPORTS 2 TR", "SPORT TV+"):
        id_real = buscar_id_epg(nombre)
        if id_real:
            linea = poner_atributo(linea, "tvg-id", id_real)
            return poner_atributo(linea, "tvg-name", nombre)

    if clave == "ESPORT3" and (not actual or actual.group(1) not in EPG_VIGENTES):
        registro = REGISTROS_EPG_AUTO.get(URL_EPG_ESPORT3, {})
        ahora = time.time()
        if (0 <= ahora - float(registro.get("fecha", 0)) < 8 * 3600
                and registro.get("vigencia", {}).get("Esport3.es", 0) > ahora):
            linea = poner_atributo(linea, "tvg-id", "Esport3.es")
            return poner_atributo(linea, "tvg-name", nombre)

    if actual and actual.group(1) in IDS_EPG_DISPONIBLES:
        return poner_atributo(linea, "tvg-name", nombre)

    id_real = buscar_id_epg(nombre)

    if id_real:
        linea = poner_atributo(linea, "tvg-id", id_real)
        return poner_atributo(linea, "tvg-name", nombre)

    # Mantener el ID original si no se pudo confirmar otro.
    return poner_atributo(linea, "tvg-name", nombre)


IDS_EPG_DISPONIBLES, MAPA_EPG_NOMBRE, CANDIDATOS_EPG, EPG_VIGENTES = cargar_ids_epg()
try:
    REGISTROS_EPG_AUTO = json.loads(CACHE_EPG.read_text(encoding="utf-8")).get("por_fuente", {})
except Exception:
    REGISTROS_EPG_AUTO = {}


def epg_internacional(nombre):
    pais, nombre_limpio = pais_y_nombre(nombre)
    if not pais:
        return None
    codigos = ("UK", "GB") if pais == "UK" else (pais,)
    clave = clave_epg_segura(nombre_limpio)
    encontrados = set()
    ahora = time.time()
    for url, registro in REGISTROS_EPG_AUTO.items():
        if url not in URLS_EPG or not any(re.search(r"epg_ripper_" + c + r"\d+\.xml\.gz$", url) for c in codigos):
            continue
        if not ahora - 8 * 3600 <= float(registro.get("fecha", 0)) <= ahora:
            continue
        vigencia = registro.get("vigencia", {})
        for cid, displays in registro.get("canales", {}).items():
            if float(vigencia.get(cid, 0)) > ahora and any(clave_epg_segura(d) == clave for d in displays):
                encontrados.add(cid)
    return next(iter(encontrados)) if len(encontrados) == 1 else None

MAPA_PERSONAL_ID = extraer_mapa_personal(cuerpo_personal)
MAPA_LOGOS_PERSONAL = {}
for linea_p in cuerpo_personal.splitlines():
    if linea_p.startswith("#EXTINF:"):
        m = re.search(r'tvg-logo="([^"]+)"', linea_p)
        if m:
            MAPA_LOGOS_PERSONAL.setdefault(clave_epg_segura(linea_p.rsplit(",", 1)[-1]), set()).add(m.group(1))
CATALOGO_LOGOS = None
CATALOGOS_LOGOS_ACTUALES = None
LOGOS_MEMORIA = META_AUTO.get("logos", {})
EPG_MEMORIA = META_AUTO.get("epg", {})


def catalogos_para_logos():
    global CATALOGOS_LOGOS_ACTUALES
    if CATALOGOS_LOGOS_ACTUALES is None:
        from mantenimiento_iptv import actualizar_catalogos_logos
        CATALOGOS_LOGOS_ACTUALES = actualizar_catalogos_logos(
            META_AUTO.get("catalogos_logos", {}), forzar=FORZAR_METADATOS
        )
        META_AUTO["catalogos_logos"] = CATALOGOS_LOGOS_ACTUALES
    return CATALOGOS_LOGOS_ACTUALES


def logo_automatico(nombre, *, descartar=""):
    global CATALOGO_LOGOS
    clave = clave_epg_segura(nombre)
    personales = MAPA_LOGOS_PERSONAL.get(clave, set()) - {descartar}
    if personales:
        return next(iter(personales)) if len(personales) == 1 else None
    if clave in LOGOS_MEMORIA and LOGOS_MEMORIA[clave] != descartar:
        return LOGOS_MEMORIA[clave]
    if CATALOGO_LOGOS is None:
        CATALOGO_LOGOS = {}
        try:
            from mantenimiento_iptv import CATALOGOS_LOGOS, url_logo_catalogado
            catalogos = catalogos_para_logos()
        except ImportError:
            catalogos = {}
        for repo, catalogo in catalogos.items():
            rama, _ = CATALOGOS_LOGOS[repo]
            for ruta in catalogo.get("archivos", {}):
                base = Path(ruta).stem
                if repo.startswith("tv-logo"):
                    base = re.sub(r"-[a-z]{2}$", "", base).replace("-", " ")
                k = clave_epg_segura(base)
                CATALOGO_LOGOS.setdefault(k, []).append(url_logo_catalogado(repo, rama, ruta))
    pais, limpio = pais_y_nombre(nombre)
    opciones = list(dict.fromkeys(CATALOGO_LOGOS.get(clave, [])))
    if pais:
        # El sufijo ISO del archivo identifica el pais, tambi?n en cat?logos
        # con subcarpetas HD o pa?ses que no estaban en el mapa fijo.
        codigos = {"uk", "gb"} if pais in ("UK", "GB") else {pais.lower()}
        opciones = list(dict.fromkeys(
            u for u in (*opciones, *CATALOGO_LOGOS.get(clave_epg_segura(limpio), []))
            if (m := re.search(r"-([a-z]{2})\.png$", urllib.parse.unquote(u), re.I))
            and "/tv-logo/tv-logos/" in u and m[1].lower() in codigos
        ))
    opciones = [url for url in opciones if url != descartar]
    if len(opciones) != 1:
        return None
    enlace = opciones[0]
    try:
        req = urllib.request.Request(enlace, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as f:
            if f.read(8) == b"\x89PNG\r\n\x1a\n":
                LOGOS_MEMORIA[clave] = enlace
                return enlace
    except Exception:
        pass
    return None


# Reutilizar el EPG NBA personal si coincide exactamente el ID AceStream.
MAPA_NBA_PERSONAL_HASH = {}
lineas_personales_nba = cuerpo_personal.splitlines()
for pos, linea_nba in enumerate(lineas_personales_nba[:-1]):
    if linea_nba.startswith("#EXTINF:") and "NBA LEAGUE PASS" in normalizar(linea_nba.rsplit(",", 1)[-1]):
        id_nba = re.search(r'tvg-id="(NBA\.League\.Pass\.\d+\.us2)"', linea_nba, flags=re.IGNORECASE)
        hash_nba = re.search(r"([0-9a-fA-F]{40})", lineas_personales_nba[pos + 1])
        if id_nba and hash_nba:
            MAPA_NBA_PERSONAL_HASH[hash_nba.group(1).lower()] = id_nba.group(1)



def poner_atributo(linea, atributo, valor):
    patron = rf'{re.escape(atributo)}="[^"]*"'

    if re.search(patron, linea, flags=re.IGNORECASE):
        return re.sub(
            patron,
            f'{atributo}="{valor}"',
            linea,
            count=1,
            flags=re.IGNORECASE,
        )

    return linea.replace("#EXTINF:-1", f'#EXTINF:-1 {atributo}="{valor}"', 1)


def quitar_atributo(linea, atributo):
    linea = re.sub(rf'\s*{re.escape(atributo)}="[^"]*"', "", linea, flags=re.IGNORECASE)
    linea = re.sub(r"\s+", " ", linea)
    return linea.replace("#EXTINF:-1 ", "#EXTINF:-1 ")


def limpiar_y_forzar_movistar(linea):
    linea = quitar_atributo(linea, "tvg-id")
    linea = quitar_atributo(linea, "tvg-logo")
    nuevo_sufijo = (
        f'tvg-id="{TGV_ID_MOVISTAR_UNIFICADO}" tvg-logo="{URL_LOGO_PERSONAL}"'
    )
    return linea.replace("#EXTINF:-1", f"#EXTINF:-1 {nuevo_sufijo}", 1)


def limpiar_logo_si_es_sucio(linea):
    coincidencia = re.search(r'tvg-logo="([^"]*)"', linea, flags=re.IGNORECASE)
    if not coincidencia:
        return linea
    logo_actual = coincidencia.group(1).lower()
    if any(sucio in logo_actual for sucio in DOMINIOS_SUCIOS):
        return quitar_atributo(linea, "tvg-logo")
    return linea


def numero_canal(nombre):
    coincidencia = re.search(r"\b([1-9])\b", nombre)
    if coincidencia:
        return int(coincidencia.group(1))
    return 0


def calidad_canal(nombre):
    if "4K" in nombre:
        return 0
    if "1080" in nombre:
        return 1
    if "720" in nombre:
        return 2
    return 3


# ==========================================================
# ORDEN ESTRICTO DE CANALES
# ==========================================================


def prioridad_canal(canal):
    nombre_original = canal["nombre"]
    nombre = normalizar(nombre_original)

    numero = numero_canal(nombre)
    calidad = calidad_canal(nombre)

    if nombre.startswith("MOVISTAR PLUS") or nombre.startswith("MOVISTAR+"):
        return (0, 0, calidad, canal["indice"])

    if re.search(r"\bM\+\s*0\b", nombre):
        return (1, 0, calidad, canal["indice"])

    if (
        "LALIGA" in nombre or "LA LIGA" in nombre or "DAZN LALIGA" in nombre
    ) and "HYPERMOTION" not in nombre:
        if nombre.startswith("M+"):
            suborden = 0
        elif "DAZN" in nombre:
            suborden = 1
        else:
            suborden = 2
        return (2, suborden, numero, calidad, canal["indice"])

    if "CAMPEONES" in nombre or "CHAMPIONS" in nombre:
        return (3, numero, calidad, canal["indice"])

    if "DEPORTES" in nombre and "BALONCESTO" not in nombre:
        return (4, numero, calidad, canal["indice"])

    if re.search(r"\bF1\b", nombre) or "FORMULA 1" in nombre:
        return (5, 0, calidad, canal["indice"])

    if "MOTOGP" in nombre:
        return (5, 1, calidad, canal["indice"])

    if "DAZN" in nombre and not any(
        palabra in nombre
        for palabra in ("F1", "FORMULA", "MOTOGP", "LALIGA", "BALONCESTO")
    ):
        return (6, numero, calidad, canal["indice"])

    if "VAMOS" in nombre:
        return (7, 0, numero, calidad, canal["indice"])

    if "HYPERMOTION" in nombre:
        return (8, 0, numero, calidad, canal["indice"])

    if "RFEF" in nombre or "PRIMERA FEDERACION" in nombre:
        return (9, 0, nombre, calidad, canal["indice"])

    if "GOLF" in nombre:
        return (10, 0, numero, calidad, canal["indice"])

    if "EUROSPORT" in nombre:
        return (10, 1, numero, calidad, canal["indice"])

    if "TENIS" in nombre or "TENNIS" in nombre:
        return (10, 2, numero, calidad, canal["indice"])

    if "SPORT TV" in nombre:
        return (10, 3, numero, calidad, canal["indice"])

    if (
        "BALONCESTO" not in nombre
        and not nombre.startswith("NBA")
        and not es_tdt_abierto(nombre)
    ):
        return (11, 0, nombre, calidad, canal["indice"])

    if "BALONCESTO" in nombre or nombre.startswith("NBA"):
        return (12, numero, calidad, canal["indice"])

    if es_tdt_abierto(nombre):
        return (13, 0, nombre, calidad, canal["indice"])

    return (11, 0, nombre, calidad, canal["indice"])


def es_tdt_abierto(nombre):
    canales_abiertos = (
        "CUATRO",
        "TELECINCO",
        "TELEDEPORTE",
        "ESPORT3",
        "A PUNT",
        "APUNT",
        "LA 1",
        "LA 2",
        "LA 3",
        "TVE",
        "ANTENA 3",
        "ANTENA3",
        "LA SEXTA",
        "LASEXTA",
        "REAL MADRID TV",
        "ONETORO",
        "ONE TORO",
    )
    return any(canal in nombre for canal in canales_abiertos)


PICONS_BASE = "https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon"
TV_LOGOS_ES = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/spain"
TV_LOGOS_US = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/united-states"
TV_LOGOS_IT = "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/italy/hd"
TV_LOGOS_TR = "https://raw.githubusercontent.com/tv-logo/tv-logos/refs/heads/main/countries/turkey"


def resolver_tvg_id(nombre_norm, nombre_original, id_por_defecto):
    clave = clave_canal(nombre_original or nombre_norm)
    if clave and clave in MAPA_PERSONAL_ID:
        return MAPA_PERSONAL_ID[clave]
    return id_por_defecto


def aplicar_logo_y_epg(linea, nombre_norm, nombre_original=""):
    linea = limpiar_logo_si_es_sucio(linea)
    nombre = nombre_original or nombre_norm
    if pais_sin_regla_fija(nombre):
        return linea
    pais, sin_pais = pais_y_nombre(nombre)
    base_canal = re.sub(r"\s+OP\.\s*\d+$", "", clave_canal(sin_pais if pais == "ES" else nombre))

    if re.search(r"\bM\+\s*0\b", nombre_norm) or (
        nombre_norm.startswith("MOVISTAR PLUS") or nombre_norm.startswith("MOVISTAR+")
    ):
        return limpiar_y_forzar_movistar(linea)

    if re.fullmatch(r"(?:M\+\s*)?LIGA DE CAMPEONES(?: [2-9])?|M\+\s*CHAMPIONS(?: [2-9])?", base_canal):
        for num in range(9, 1, -1):
            if base_canal.endswith(f" {num}"):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Liga de Campeones {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Liga%20de%20Campeones%20{num}.png",
                )
        tvg_id = resolver_tvg_id(
            nombre_norm, nombre_original, "M+ Liga de Campeones HD"
        )
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20Liga%20de%20Campeones.png",
        )

    if "HYPERMOTION" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"LaLiga TV Hypermotion {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/LaLiga%20TV%20Hypermotion%20{num}.png",
                )
        tvg_id = resolver_tvg_id(
            nombre_norm, nombre_original, "LaLiga TV Hypermotion HD"
        )
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/LaLiga%20TV%20Hypermotion.png",
        )

    if "DAZN LALIGA" in nombre_norm or "DAZN LA LIGA" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"DAZN LaLiga {num} HD" if num == 2 else f"DAZN LaLiga {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/DAZN%20LaLiga%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN LaLiga HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/DAZN%20LaLiga.png",
        )

    if (
        ("LALIGA" in nombre_norm or "LA LIGA" in nombre_norm)
        and "HYPERMOTION" not in nombre_norm
        and "DAZN" not in nombre_norm
        and "SKY" not in nombre_norm
    ):
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"M+ LaLiga {num} HD" if num == 2 else f"M+ LaLiga {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20LaLiga%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ LaLiga HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20LaLiga.png",
        )

    if "VAMOS" in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Vamos {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Vamos%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Vamos HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/M%2B%20Vamos.png",
        )

    dazn = re.fullmatch(r"DAZN ([1-9]|10)", base_canal)
    if dazn:
        num = dazn[1]
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, f"DAZN {num} HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20{num}.png")

    if "EUROSPORT" in nombre_norm:
        for num in range(10, 0, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                defecto = f"Eurosport {num} HD" if num == 1 else f"Eurosport {num}"
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/Eurosport%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Eurosport")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            f"{PICONS_BASE}/Eurosport.png",
        )

    if re.fullmatch(r"M\+\s*DEPORTES [1-8]", base_canal):
        for num in range(8, 0, -1):
            if base_canal.endswith(f" {num}"):
                defecto = (
                    f"M+ Deportes {num} HD" if num == 2 else f"M+ Deportes {num}"
                )
                tvg_id = resolver_tvg_id(nombre_norm, nombre_original, defecto)
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Deportes%20{num}.png",
                )

    if re.fullmatch(r"(?:M\+\s*)?GOLF\s*2", base_canal):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Golf 2 HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Golf%202.png"
        )
    if re.fullmatch(r"(?:M\+\s*)?GOLF", base_canal):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Golf HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Golf.png")

    if "DAZN BALONCESTO 3" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto 3")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto%203.png"
        )
    if "DAZN BALONCESTO 2" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto 2")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto%202.png"
        )
    if "DAZN BALONCESTO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN Baloncesto")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20Baloncesto.png"
        )
    if "BALONCESTO" in nombre_norm and "DAZN" not in nombre_norm:
        for num in range(10, 1, -1):
            if re.search(rf"\b{num}\b", nombre_norm):
                tvg_id = resolver_tvg_id(
                    nombre_norm, nombre_original, f"M+ Baloncesto {num}"
                )
                linea = poner_atributo(linea, "tvg-id", tvg_id)
                return poner_atributo(
                    linea,
                    "tvg-logo",
                    f"{PICONS_BASE}/M%2B%20Baloncesto%20{num}.png",
                )
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "M+ Baloncesto")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/M%2B%20Baloncesto.png"
        )

    if "UFC" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "UFC")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_US}/ufc-us.png")
    if "SKY SPORT MOTOGP" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sky Sport MotoGP")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_IT}/sky-sport-motogp-hd-it.png"
        )
    if "SKY SPORT TENNIS" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sky Sport Tennis")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_IT}/sky-sport-tennis-hd-it.png"
        )
    if "NBA LEAGUE PASS" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "NBA League Pass")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_US}/nba-league-pass-hz-us.png"
        )
    if "NBA ESPN" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "NBA ESPN")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_US}/espn-us.png")
    if "ONETORO" in nombre_norm or "ONE TORO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Onetoro")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/Onetoro.png")
    if "RFEF" in nombre_norm or "PRIMERA FEDERACION" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Primera Federación")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/Primera%20Federaci%C3%B3n.png"
        )
    if base_canal == "DAZN F1":
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN F1 HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20F1.png")
    if base_canal == "DAZN MOTOGP":
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "DAZN MotoGP")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/DAZN%20MotoGP.png")
    if "BEIN SPORTS 3 TR" in nombre_norm or (
        "BEIN SPORTS 3" in nombre_norm and "TR" in nombre_norm
    ):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports 3 TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", "https://i.ibb.co/GkX99sd/Bein3.png"
        )

    if "BEIN SPORTS TR" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", "https://i.ibb.co/3fPVPLL/Bein1.png"
        )
    if "BEIN SPORTS 2 TR" in nombre_norm or (
        "BEIN SPORTS 2" in nombre_norm and "TR" in nombre_norm
    ):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Bein Sports 2 TR")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea,
            "tvg-logo",
            "https://cdn.bein.com/mena/wp-content/uploads/sites/3/2020/06/HD2-1.png",
        )
    if "TENNIS CHANNEL" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Tennis Channel")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{PICONS_BASE}/Tennis%20Channel.png"
        )
    if "SKY SPORTS LALIGA" in nombre_norm or "SKY SPORTS LA LIGA" in nombre_norm:
        if re.fullmatch(r"SKY SPORTS LA\s*LIGA 1080P \*", nombre_norm) and ID_EPG_SKY_MX in IDS_EPG_DISPONIBLES:
            return poner_atributo(linea, "tvg-id", ID_EPG_SKY_MX)
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "SKY Sports LaLiga")
        return poner_atributo(linea, "tvg-id", tvg_id)
    if "SPORT TV" in nombre_norm:
        if "3" in nombre_norm:
            tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV 3")
            return poner_atributo(linea, "tvg-id", tvg_id)
        if "+" in nombre_norm or "PLUS" in nombre_norm:
            tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV+")
            linea = poner_atributo(linea, "tvg-id", tvg_id)
            return poner_atributo(linea, "tvg-logo", "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/portugal/sport-tv-mais-pt.png")
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Sport TV")
        return poner_atributo(linea, "tvg-id", tvg_id)

    if "TELEDEPORTE" in nombre_norm or re.search(r"\bTDP\b", nombre_norm):
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Teledeporte")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{PICONS_BASE}/Teledeporte.png")
    if "CUATRO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Cuatro HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/cuatro-es.png")
    if "TELECINCO" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Telecinco HD")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/telecinco-es.png")
    if "REAL MADRID TV" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Real Madrid TV")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(
            linea, "tvg-logo", f"{TV_LOGOS_ES}/real-madrid-tv-es.png"
        )
    if "ESPORT3" in nombre_norm or "ESPORT 3" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "Esport3")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/esport-3-es.png")
    if "A PUNT" in nombre_norm or "APUNT" in nombre_norm:
        tvg_id = resolver_tvg_id(nombre_norm, nombre_original, "À Punt")
        linea = poner_atributo(linea, "tvg-id", tvg_id)
        return poner_atributo(linea, "tvg-logo", f"{TV_LOGOS_ES}/a-punt-es.png")

    k = clave_canal(nombre_original or nombre_norm)
    if k in MAPA_PERSONAL_ID:
        return poner_atributo(linea, "tvg-id", MAPA_PERSONAL_ID[k])

    return linea


def normalizar_linea_personal(linea):
    if not linea.startswith("#EXTINF:") or "," not in linea:
        return linea

    logo_puesto = re.search(r'tvg-logo="([^"]+)"', linea, flags=re.IGNORECASE)
    id_puesto = re.search(r'tvg-id="([^"]+)"', linea, flags=re.IGNORECASE)

    if logo_puesto and id_puesto:
        return linea

    nombre = linea.rsplit(",", 1)[-1].strip()
    nombre_norm = normalizar(nombre)
    sin_sucio = limpiar_logo_si_es_sucio(linea)
    aplicada = aplicar_logo_y_epg(sin_sucio, nombre_norm, nombre)

    if logo_puesto:
        aplicada = poner_atributo(aplicada, "tvg-logo", logo_puesto.group(1))
    if id_puesto:
        aplicada = poner_atributo(aplicada, "tvg-id", id_puesto.group(1))
    return aplicada


# ==========================================================
# LEER Y PROCESAR LOS CANALES DE ELCANO
# ==========================================================

lineas_elcano = fuente_elcano.splitlines()
canales = []

indice = 0

while indice < len(lineas_elcano):
    linea = lineas_elcano[indice].strip()

    if not linea.startswith("#EXTINF:"):
        indice += 1
        continue

    url = None
    siguiente = indice + 1

    while siguiente < len(lineas_elcano):
        candidata = lineas_elcano[siguiente].strip()

        if candidata and not candidata.startswith("#"):
            url = candidata
            break

        siguiente += 1

    if not url:
        indice += 1
        continue


    nombre = linea.rsplit(",", 1)[-1].strip()
    # Excluir exclusivamente estos dos nombres de la fuente automatica.
    if re.fullmatch(r"LUZ\s+\*{1,2}", nombre, flags=re.IGNORECASE):
        indice = siguiente + 1
        continue
    nombre = re.sub(r"\s*\b720p?\b\s*", " ", nombre, flags=re.IGNORECASE)
    nombre = re.sub(r"\s{2,}", " ", nombre).strip()
    nombre = nombre.upper()


    if "," in linea:
        prefijo_extinf, _ = linea.rsplit(",", 1)
        linea = f"{prefijo_extinf},{nombre}"
        if re.search(r'tvg-name="[^"]*"', linea, flags=re.IGNORECASE):
            linea = poner_atributo(linea, "tvg-name", nombre)

    nombre_normalizado = normalizar(nombre)

    extinf_mod = aplicar_logo_y_epg(linea, nombre_normalizado, nombre)
    extinf_mod = ajustar_id_con_epg(extinf_mod, nombre)
    clave_auto = clave_epg_segura(nombre)
    id_actual = re.search(r'tvg-id="([^"]+)"', extinf_mod)
    if not id_actual or id_actual.group(1) not in EPG_VIGENTES:
        candidato = epg_internacional(nombre)
        if candidato:
            extinf_mod = poner_atributo(extinf_mod, "tvg-id", candidato)
            EPG_MEMORIA[clave_auto] = candidato
    if not re.search(r'tvg-logo="[^"]+"', extinf_mod):
        logo = logo_automatico(nombre)
        if logo:
            extinf_mod = poner_atributo(extinf_mod, "tvg-logo", logo)
    extinf_mod = poner_atributo(extinf_mod, "group-title", GROUP_TITLE)

    coincidencia_hash = re.search(r"([0-9a-fA-F]{40})", url)

    if coincidencia_hash:
        hash_id = coincidencia_hash.group(1)
        url_final = "http://127.0.0.1:6878/ace/getstream?id=" + hash_id
    else:
        url_final = url

    if clave_canal(nombre) == "NBA LEAGUE PASS" and coincidencia_hash:
        epg_personal = MAPA_NBA_PERSONAL_HASH.get(coincidencia_hash.group(1).lower())
        if epg_personal:
            extinf_mod = poner_atributo(extinf_mod, "tvg-id", epg_personal)

    # Alinear el nombre XMLTV con el identificador NBA realmente asignado.
    # No repartir numeros por orden: no demuestra que sean emisiones distintas.
    if clave_canal(nombre) == "NBA LEAGUE PASS":
        id_nba_final = re.search(r'tvg-id="NBA\.League\.Pass\.(\d+)(?:\.HD)?\.us2"', extinf_mod)
        if id_nba_final:
            extinf_mod = poner_atributo(extinf_mod, "tvg-name", f"NBA League Pass {id_nba_final.group(1)}")

    canales.append(
        {
            "nombre": nombre,
            "extinf": extinf_mod,
            "url": url_final,
            "indice": len(canales),
        }
    )

    indice = siguiente + 1

if not canales:
    sys.exit(
        "ERROR: Elcano no ha proporcionado canales validos. "
        "No se modifica ningun archivo."
    )

# ==========================================================
# ORDEN SIN ELIMINAR CANALES NI DUPLICADOS
# ==========================================================

canales_ordenados = sorted(canales, key=prioridad_canal)

# ==========================================================
# CONSTRUIR LA ZONA AUTOMATICA
# ==========================================================

bloque_automatico = [
    "# ==========================================",
    "# ZONA AUTOMATICA: ⭐ ELCANO [MÁXIMA CALIDAD]",
    "# ==========================================",
]

for canal in canales_ordenados:
    bloque_automatico.append(canal["extinf"])
    bloque_automatico.append(canal["url"])

texto_nuevo_elcano = salto.join(bloque_automatico)

# ==========================================================
# COMPARAR CANALES PARA EL INFORME
# ==========================================================


def extraer_nombres(texto):
    nombres = set()

    for linea in texto.splitlines():
        if linea.startswith("#EXTINF:") and "," in linea:
            nombres.add(linea.rsplit(",", 1)[-1].strip().upper())

    return nombres


zona_anterior = "".join(lineas_casa[:inicio_personal])

canales_viejos = extraer_nombres(zona_anterior)
canales_new = extraer_nombres(texto_nuevo_elcano)

agregados = sorted(canales_new - canales_viejos)
eliminados = sorted(canales_viejos - canales_new)

timestamp_actual = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

reporte = [
    f"# Resumen de cambios ELCANO - {timestamp_actual}",
    "",
    f"## Canales nuevos ({len(agregados)})",
]

if agregados:
    reporte.extend(f"- {canal}" for canal in agregados)
else:
    reporte.append("- Ninguno.")

reporte.extend(["", f"## Canales eliminados ({len(eliminados)})"])

if eliminados:
    reporte.extend(f"- {canal}" for canal in eliminados)
else:
    reporte.append("- Ninguno.")

# Diagnostico de EPG sin alterar canales personales ni inventar programas.
reporte.extend(["", "## Revision de EPG"])
for canal in canales_ordenados:
    m = re.search(r'tvg-id="([^"]+)"', canal["extinf"])
    if not m:
        reporte.append(f"- {canal['nombre']}: sin identificador")
    elif m.group(1) not in EPG_VIGENTES:
        reporte.append(f"- {canal['nombre']}: sin programas vigentes confirmados ({m.group(1)})")
reporte.append(f"- IDs EPG con programas vigentes: {len(EPG_VIGENTES)}")

# Mantenimiento diario independiente: si falla, la actualizacion normal continua.
estado_mantenimiento = None
try:
    import mantenimiento_iptv
    auto_revisado, personal_revisado, estado_mantenimiento, informe_mantenimiento = mantenimiento_iptv.revisar(
        texto_nuevo_elcano, cuerpo_personal, REGISTROS_EPG_AUTO, URLS_EPG,
        EPG_VIGENTES, CARPETA_LOCAL, logo_automatico, forzar=FORZAR_METADATOS,
        catalogos_buscar=catalogos_para_logos,
    )
    texto_nuevo_elcano, cuerpo_personal = auto_revisado, personal_revisado
    reporte.extend(informe_mantenimiento)
except Exception as error:
    print(f"AVISO mantenimiento: {error}")
    reporte.extend(["", "## Mantenimiento diario", "- Revision no completada; se conserva el funcionamiento normal."])

# Mantener el orden personal solicitado: DAZN, F1, MotoGP, HYPERMOTION.
def restaurar_orden_personal(texto):
    lineas = texto.splitlines(keepends=True)
    cortes = [i for i, linea in enumerate(lineas) if marcador_personal.search(linea)]
    if not cortes:
        return texto
    for j in range(len(cortes)):
        while cortes[j] > 0 and (not lineas[cortes[j]-1].strip() or re.fullmatch(r"#\s*=+", lineas[cortes[j]-1].strip())):
            cortes[j] -= 1
    bloques = [lineas[a:b] for a,b in zip(cortes, cortes[1:] + [len(lineas)])]
    def grupo(bloque):
        grupos = {normalizar(m.group(1)) for linea in bloque if linea.startswith("#EXTINF:") for m in re.finditer(r'group-title="([^"]+)"', linea)}
        if len(grupos) != 1:
            return ""
        return re.sub(r"[^A-Z0-9]", "", next(iter(grupos)))
    nombres = [grupo(b) for b in bloques]
    if all(nombres.count(n) == 1 for n in ("DAZN", "F1", "MOTOGP", "HYPERMOTION")):
        d,f,m,h = (nombres.index(n) for n in ("DAZN", "F1", "MOTOGP", "HYPERMOTION"))
        if d < h < f < m and m < len(bloques)-1:
            bloque = bloques.pop(h)
            bloques.insert(m, bloque)
            print("Orden personal corregido: HYPERMOTION despues de MotoGP")
            return "".join(lineas[:cortes[0]] + [linea for b in bloques for linea in b])
    return texto

cuerpo_personal = restaurar_orden_personal(cuerpo_personal)

(CARPETA_LISTAS / "ultimos_cambios.md").write_text(
    "\n".join(reporte), encoding="utf-8"
)

# ==========================================================
# CABECERA M3U
# ==========================================================
# Conservar las ocho fuentes originales y solo las adicionales utilizadas.
ids_usados = set(re.findall(r'tvg-id="([^"]+)"', texto_nuevo_elcano + cuerpo_personal))
URLS_EPG[:] = [u for u in URLS_EPG if u in URLS_EPG_BASE or ids_usados.intersection(REGISTROS_EPG_AUTO.get(u, {}).get("canales", {}))]
META_AUTO["fuentes"] = list(URLS_EPG)
META_AUTO["logos"] = LOGOS_MEMORIA
META_AUTO["epg"] = EPG_MEMORIA
try:
    CARPETA_LOCAL.mkdir(parents=True, exist_ok=True)
    CACHE_AUTO.write_text(json.dumps(META_AUTO, ensure_ascii=False), encoding="utf-8")
except OSError as error:
    print(f"AVISO memoria local: {error}")

cabecera_m3u = (
    '#EXTM3U url-tvg="' + ",".join(URLS_EPG) + '" '
    + 'tvg-shift="0" refresh="3600"'
    + salto
    + "#EXTVLCOPT:network-caching=1000"
    + salto
    + '#EXTGRP: group-title=" ELCANO [MÁXIMA CALIDAD]" '
    'group-logo="https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon/M%2B%20LaLiga.png"'
    + salto
    + salto
)

# ==========================================================
# MONTAR ARCHIVO CASA Y TAILSCALE
# ==========================================================

cuerpo_personal_limpio = "".join(
    normalizar_linea_personal(linea)
    for linea in cuerpo_personal.splitlines(keepends=True)
    if not re.match(r"^\s*#\s*Ultima sincronizacion:", linea, flags=re.IGNORECASE)
    and not re.fullmatch(r"\s*\(Subida autom[aá]tica\)\s*", linea, flags=re.IGNORECASE)
).rstrip("\r\n")

linea_sync = f"{salto}# Ultima sincronizacion: {timestamp_actual}"
cuerpo_personal_con_fecha = cuerpo_personal_limpio + linea_sync

separador = salto + salto

texto_final = (
    cabecera_m3u + texto_nuevo_elcano + separador + cuerpo_personal_con_fecha
)

bloque_tailscale_elcano = texto_nuevo_elcano.replace(
    "127.0.0.1:6878", "100.90.204.66:6878"
)

cuerpo_tailscale_personal = cuerpo_personal_con_fecha.replace(
    "127.0.0.1:6878", "100.90.204.66:6878"
)

texto_tailscale = (
    cabecera_m3u + bloque_tailscale_elcano + separador + cuerpo_tailscale_personal
)

texto_amigos = texto_final

# ==========================================================
# COMPROBACIONES FINALES ANTES DE ESCRIBIR
# ==========================================================

if cuerpo_personal_limpio not in texto_final:
    sys.exit(
        "ERROR: La comprobacion de la zona personal ha fallado. "
        "No se guardan los archivos."
    )

if cuerpo_tailscale_personal not in texto_tailscale:
    sys.exit(
        "ERROR: La zona personal de Tailscale no coincide. "
        "No se guardan los archivos."
    )

if f'tvg-id="{TGV_ID_MOVISTAR_UNIFICADO}"' not in texto_final:
    sys.exit(
        "ERROR: No se ha aplicado el tvg-id unificado a Movistar. "
        "No se guardan los archivos."
    )

# ==========================================================
# GUARDAR ARCHIVOS
# ==========================================================

# Copias locales fuera de GitHub, sin recuperar ni conservar canales retirados.
carpeta_copia = CARPETA_LOCAL / "copias" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
try:
    carpeta_copia.mkdir(parents=True, exist_ok=False)
    for archivo in (archivo_casa, archivo_tailscale, archivo_amigos):
        if archivo.is_file():
            shutil.copy2(archivo, carpeta_copia / archivo.name)
    print(f"Copia de seguridad: {carpeta_copia}")
except OSError as error:
    sys.exit(f"ERROR creando copia de seguridad: {error}. No se modifican las listas.")

archivo_casa.write_bytes(texto_final.encode("utf-8"))
archivo_tailscale.write_bytes(texto_tailscale.encode("utf-8"))
archivo_amigos.write_bytes(texto_amigos.encode("utf-8"))

if estado_mantenimiento is not None:
    try:
        mantenimiento_iptv.finalizar(CARPETA_LOCAL, estado_mantenimiento)
    except Exception as error:
        print(f"AVISO guardando estado de mantenimiento: {error}")

print("==========================================")
print("SINCRONIZACION COMPLETADA CON TAILSCALE")
print("==========================================")
print(f"Canales procesados: {len(canales_ordenados)}")
print(f"Canales nuevos: {len(agregados)}")
print(f"Canales eliminados: {len(eliminados)}")
print("M+ 0 y Movistar Plus unificados con logo moderno y EPG")
print("Onetoro y Primera Federacion configurados")
print("Carpetas personales: adaptadas a Tailscale en Canales m3u")
print("Casa, Tailscale y Amigos: actualizados")
print("==========================================")