"""
Atualização do PTZ Studio pelo GitHub: confere a última "release", baixa o instalador e o executa.

Se o repositório for privado, a consulta não funciona sem login; nesse caso o programa abre a
página de versões no navegador para baixar à mão.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import webbrowser

from .version import __version__

UPDATE_REPO = "ibitacuruca/ptz-studio"      # repositório onde ficam os instaladores (releases)


def releases_page(repo=UPDATE_REPO):
    return f"https://github.com/{repo}/releases/latest"


def _vtuple(v):
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:3]) if nums else (0,)


def is_newer(remote, local=__version__):
    return _vtuple(remote) > _vtuple(local)


def is_installed():
    return bool(getattr(sys, "frozen", False))


def check_latest(repo=UPDATE_REPO, timeout=8):
    """Devolve {"version", "url", "size", "notes"} da última versão, ou levanta
    PermissionError (repositório privado/sem acesso) ou OSError (sem internet)."""
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/releases/latest",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "ptz-studio"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise PermissionError("versões não acessíveis sem login (repositório privado?)") from e
        raise OSError(f"GitHub respondeu {e.code}") from e
    asset = next((a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".exe")), None)
    return {"version": (data.get("tag_name") or "").lstrip("v"),
            "url": asset["browser_download_url"] if asset else None,
            "size": asset.get("size", 0) if asset else 0,
            "notes": data.get("body") or ""}


def download(url, progress=None, timeout=30):
    """Baixa o instalador para a pasta temporária e devolve o caminho."""
    dest = os.path.join(tempfile.gettempdir(), "PTZ-Studio-Instalador-novo.exe")
    tmp = dest + ".baixando"
    req = urllib.request.Request(url, headers={"User-Agent": "ptz-studio"})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            chunk = r.read(1 << 18)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    os.replace(tmp, dest)
    return dest


def run_installer(path):
    """Abre o instalador em modo automático. Ele fecha o PTZ Studio, instala por cima
    (mantendo presets e calibrações) e abre o programa de novo."""
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"],
                     close_fds=True)


def open_page(repo=UPDATE_REPO):
    webbrowser.open(releases_page(repo))
