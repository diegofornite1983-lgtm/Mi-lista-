"""Miniaturas legibles para los M3U, derivadas de la imagen verificada."""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
import ipaddress
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

from mantenimiento_iptv import atributo, nombre_ficha_logo, poner, png_verificado

RUTA = "logos/elcano/"
PUBLICA = "https://raw.githubusercontent.com/diegofornite1983-lgtm/Mi-lista-/main/" + RUTA
ID_PNG = re.compile(r"[a-f0-9]{64}\.png")
DIARIO = 86400
VERSION = 3
SVG_DORAEMON = "https://statics.3cat.cat/recursos/3cat/logos/web/pucfc3.svg"
# Alternativas verificadas para la misma señal. La clave incluye la URL
# antigua para respetar una nueva elección manual o una fuente oficial nueva.
EQUIVALENTES = {
    ("LA 2", "https://img2.rtve.es/n/2220921"):
        "https://www.movistarplus.es/recorte/m-DP/canal/LA2.png",
    ("ES|SOL MUSICA", "https://www.tvlogo.org/spain/sol-musica-es.png"):
        "https://images.amcselekt.es/EqXj3CWkTa9Ens1sPrzQkKMbBdnc6bYbHKR2qvRE/25927ad293851a6ed899de52bc4badb3_solmusica.png",
    ("HORSE TV", "https://www.tvlogo.org/spain/horse-tv-es.png"):
        "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/spain/horse-tv-es.png",
    ("NEGOCIOS TV", "https://www.tvlogo.org/spain/negocios-es.png"):
        "https://raw.githubusercontent.com/davidmuma/picons_dobleM/master/icon/Negocios%20TV.png",
    ("3 CAT DORAEMON", "https://elmon.cat/app/uploads/sites/15/2026/06/doraemon-torna-al-super3.jpeg"):
        SVG_DORAEMON,
    ("LA REVUELTA (RTVE)", "https://img.rtve.es/im/16236164/?w=900"):
        "https://img.rtve.es/im/16236164/?w=400",
    ("TVG", "https://www.tvlogo.org/spain/galicia-es.png"):
        "https://www.movistarplus.es/recorte/m-DPBLAN/guiamovil/TVGAL.png",
    ("TVG 2", "https://www.tvlogo.org/spain/galicia-2-es.png"):
        "https://www.movistarplus.es/recorte/m-DPBLAN/guiamovil/TVG2.png",
}
CONSULTA_VERIFICADA = frozenset(EQUIVALENTES.values())
LIMITE = 800_000


@lru_cache(maxsize=256)
def direccion_publica(host):
    try:
        destinos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        return bool(destinos) and all(ipaddress.ip_address(f[4][0].split("%")[0]).is_global for f in destinos)
    except (OSError, ValueError):
        return False


def origen_publico(url):
    try:
        u = urllib.parse.urlsplit(url)
        return (u.scheme == "https" and not u.username and not u.password and not u.fragment
                and u.port in (None, 443) and u.hostname and "." in u.hostname
                and (not u.query or re.fullmatch(r"v=[a-f0-9]{16}", u.query) or url in CONSULTA_VERIFICADA)
                and not url.startswith(PUBLICA) and direccion_publica(u.hostname))
    except ValueError:
        return False


class RedireccionLogo(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not origen_publico(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def tipo_raster(data):
    return (data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a"))
            or data[:4] == b"RIFF" and data[8:12] == b"WEBP")


def descargar(url, previo, ahora, forzar, existente):
    espera = (DIARIO if not previo.get("fallo") else 3600)
    if existente and previo.get("version") == VERSION and not forzar and 0 <= ahora - previo.get("intento", 0) < espera:
        return None, previo
    if previo.get("fallo") and not forzar and 0 <= ahora - previo.get("intento", 0) < espera:
        return None, previo
    cab = {"User-Agent": "Mozilla/5.0", "Accept": "image/png,image/jpeg,image/gif,*/*;q=0.1"}
    if existente and previo.get("version") == VERSION:
        for clave, nombre in (("etag", "If-None-Match"),("last_modified", "If-Modified-Since")):
            if previo.get(clave):
                cab[nombre] = previo[clave]
    if origen_publico(url):
        try:
            opener = urllib.request.build_opener(RedireccionLogo())
            with opener.open(urllib.request.Request(url, headers=cab), timeout=6) as f:
                data = f.read(LIMITE + 1)
                vector = url == SVG_DORAEMON and len(data) < 32_000 and data.lstrip().startswith(b"<svg ")
                if len(data) <= LIMITE and (tipo_raster(data) or vector):
                    return data, {"etag":f.headers.get("ETag",""),
                                  "last_modified":f.headers.get("Last-Modified",""),"intento":ahora}
        except urllib.error.HTTPError as error:
            if error.code == 304 and existente:
                return None, {**previo, "intento":ahora, "fallo":False}
        except (OSError, ValueError):
            pass
    return None, {**previo, "intento":ahora, "fallo":True}


def deshacer(textos, estado, identidad):
    fuentes = estado.get("miniaturas", {}).get("fuentes", {})
    def una(texto):
        salida=[]
        for linea in texto.splitlines(keepends=True):
            if nombre := nombre_ficha_logo(linea):
                actual=atributo(linea,"tvg-logo")
                if actual.startswith(PUBLICA):
                    k=identidad(nombre)+"/"+actual.removeprefix(PUBLICA)
                    if fuentes.get(k):
                        linea=poner(linea,"tvg-logo",fuentes[k])
            salida.append(linea)
        return "".join(salida)
    return tuple(map(una,textos))


def generar(textos, estado, identidad, staging, repo, *, forzar=False, solo_existentes=False):
    """Genera a lo sumo una imagen por URL y conserva la última miniatura válida."""
    ahora=time.time()
    src_estado=estado.get("miniaturas",{})
    previas=src_estado.get("origenes",{})
    acumuladas=dict(src_estado.get("fuentes",{}))
    def recurso(linea,nombre):
        original=atributo(linea,"tvg-logo")
        return EQUIVALENTES.get((identidad(nombre),original),original)
    urls={recurso(l,n) for t in textos for l in t.splitlines() if (n:=nombre_ficha_logo(l))}
    urls=sorted(u for u in urls if u and not u.startswith(PUBLICA))
    arriba=staging/RUTA
    fuente_repo=repo/RUTA
    def guardada(n):
        return bool(ID_PNG.fullmatch(n)) and ((arriba/n).is_file() or (fuente_repo/n).is_file())
    def tarea(u):
        previa=previas.get(u,{})
        if solo_existentes:
            return None, previa
        return descargar(u,previa,ahora,forzar,guardada(previa.get("archivo","")))
    nueva={}
    with tempfile.TemporaryDirectory(prefix="miniaturas-",dir=staging) as tmp:
        tmp=Path(tmp)
        i,o=tmp/"entrada",tmp/"salida"
        i.mkdir()
        o.mkdir()
        validando={}
        with ThreadPoolExecutor(max_workers=4) as pool:
            for n,(url,resultado) in enumerate(zip(urls,pool.map(tarea,urls))):
                data,meta=resultado
                if data is not None:
                    sha=hashlib.sha256(data).hexdigest()
                    vieja=previas.get(url,{})
                    if sha==vieja.get("sha_fuente") and vieja.get("version")==VERSION and guardada(vieja.get("archivo","")):
                        meta={**vieja,**meta,"fallo":False}
                    else:
                        p=i/(f"{n}.vector" if url == SVG_DORAEMON else f"{n}.raster")
                        p.write_bytes(data)
                        validando[str(n)]=(url,sha,meta)
                        continue
                nueva[url]=meta
        if validando:
            powershell=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
            visual=Path(__file__).with_suffix(".ps1")
            resultado=subprocess.check_output([str(powershell),"-NoProfile","-NonInteractive","-File",str(visual),
                "-Entrada",str(i),"-Salida",str(o)],timeout=120,creationflags=subprocess.CREATE_NO_WINDOW,
                stderr=subprocess.PIPE).decode("ascii",errors="replace")
            medidas={}
            for fila in resultado.splitlines():
                n,*val=fila.split(",")
                if n in validando and len(val)==8 and all(v.isdigit() for v in val):
                    medidas[n]=list(map(int,val))
            for n,(url,sha,meta) in validando.items():
                target=o/f"{n}.png"
                if n not in medidas or not target.is_file():
                    nueva[url]={**previas.get(url,{}),"intento":ahora,"fallo":True}
                    continue
                data=target.read_bytes()
                if not png_verificado(data) or len(data)>160_000:
                    nueva[url]={**previas.get(url,{}),"intento":ahora,"fallo":True}
                    continue
                nombre=hashlib.sha256(data).hexdigest()+".png"
                if not guardada(nombre):
                    arriba.mkdir(exist_ok=True,parents=True)
                    (arriba/nombre).write_bytes(data)
                nueva[url]={**meta,"archivo":nombre,"sha_fuente":sha,"version":VERSION,
                            "medida":medidas[n],"fallo":False}

    def colocar(texto):
        salida=[]
        for linea in texto.splitlines(keepends=True):
            if nombre := nombre_ficha_logo(linea):
                antes=atributo(linea,"tvg-logo")
                n=nueva.get(recurso(linea,nombre),{}).get("archivo","")
                if guardada(n):
                    acumuladas[identidad(nombre)+"/"+n]=antes
                    linea=poner(linea,"tvg-logo",PUBLICA+n)
            salida.append(linea)
        return "".join(salida)
    finales=tuple(map(colocar,textos))
    activos={identidad(nombre)+"/"+atributo(l,"tvg-logo").removeprefix(PUBLICA)
             for t in finales for l in t.splitlines() if (nombre:=nombre_ficha_logo(l))
             and atributo(l,"tvg-logo").startswith(PUBLICA)}
    # Retener referencias de las fichas y los recursos todavía en uso.
    estado["miniaturas"]={"origenes":nueva,"fuentes":{k:v for k,v in acumuladas.items() if k in activos}}
    return finales
