"""Versão web: servidor + simulador, falando com ele como o navegador fala (WebSocket).

Confere: movimento manual, parada de segurança quando o navegador some, controle de
videogame, gravar/tocar/excluir preset, keyframes, clique-para-apontar e o vídeo MJPEG.

    python tests/test_web.py
"""
import asyncio
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["PTZ_STUDIO_DADOS"] = tempfile.mkdtemp(prefix="ptz_web_")

try:
    import aiohttp
    from aiohttp import web
except ImportError:
    print("aiohttp não instalado: teste da versão web pulado (python -m pip install aiohttp)")
    sys.exit(0)

from ptz.studio import Studio  # noqa: E402
from ptz.web.server import make_app  # noqa: E402

results = []


def check(name, ok, info=""):
    results.append(ok)
    print(("OK     " if ok else "FALHOU ") + name + (f"  ({info})" if info else ""), flush=True)


class Client:
    def __init__(self, ws):
        self.ws = ws
        self.n = 0
        self.replies = {}
        self.state = None
        self.task = asyncio.create_task(self._reader())

    async def _reader(self):
        async for msg in self.ws:
            m = msg.json()
            if m["type"] == "reply":
                self.replies[m["id"]] = m
            elif m["type"] == "state":
                self.state = m

    async def call(self, cmd, timeout=10, **args):
        self.n += 1
        i = self.n
        await self.ws.send_json({"id": i, "cmd": cmd, **args})
        end = time.monotonic() + timeout
        while i not in self.replies:
            if time.monotonic() > end:
                raise TimeoutError(cmd)
            await asyncio.sleep(0.01)
        r = self.replies.pop(i)
        if not r["ok"]:
            raise RuntimeError(f"{cmd}: {r['error']}")
        return r.get("data")

    async def send(self, cmd, **args):
        await self.ws.send_json({"cmd": cmd, **args})


async def hold(cl, seconds, cmd, **args):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        await cl.send(cmd, **args)
        await asyncio.sleep(0.15)


async def main():
    studio = Studio(echo=False)
    app = make_app(studio)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    studio.start_simulator()
    for _ in range(100):
        if studio.cam and studio.cam.get_state().ok:
            break
        await asyncio.sleep(0.1)
    check("conectou no simulador", studio.cam is not None)
    sim = studio.sim

    async with aiohttp.ClientSession() as http:
        r = await http.get(base + "/")
        html = await r.text()
        check("página principal", r.status == 200 and "PTZ Studio" in html)
        r = await http.get(base + "/static/app.js")
        check("arquivos da tela", r.status == 200)

        ws = await http.ws_connect(base + "/ws")
        cl = Client(ws)
        for _ in range(50):
            if cl.state:
                break
            await asyncio.sleep(0.05)
        check("estado chega pelo WebSocket", cl.state is not None and cl.state["connected"])

        # ---- setas: segurar para a direita
        p0 = studio.cam.get_state().pan
        await hold(cl, 1.0, "jog", pan=1, tilt=0, speed=12)
        p1 = studio.cam.get_state().pan
        check("seta direita move o pan", p1 > p0 + 20, f"{p0} -> {p1}")
        # para de mandar (como se a aba fechasse): o servidor tem que parar sozinho
        t0 = time.monotonic()
        while sim.cmd_pan != 0 and time.monotonic() - t0 < 3:
            await asyncio.sleep(0.02)
        dt = time.monotonic() - t0
        check("parada de segurança sem notícias do navegador", sim.cmd_pan == 0 and dt < 1.2, f"{dt:.2f} s")

        # ---- soltar o botão para na hora
        await hold(cl, 0.5, "jog", pan=-1, tilt=1, speed=10)
        await cl.call("jog", pan=0, tilt=0)
        await asyncio.sleep(0.1)
        check("soltar a seta para", sim.cmd_pan == 0 and sim.cmd_tilt == 0)

        # ---- zoom
        z0 = studio.cam.get_state().zoom
        await hold(cl, 0.8, "zoom", dir=1, speed=5)
        await cl.call("zoom", dir=0)
        await asyncio.sleep(0.2)
        z1 = studio.cam.get_state().zoom
        check("zoom +", z1 > z0 + 200, f"{z0} -> {z1}")

        # ---- controle de videogame
        p0 = studio.cam.get_state().pan
        end = time.monotonic() + 0.8
        while time.monotonic() < end:
            await cl.send("pad", pan=-0.8, tilt=0, zoom=0)
            await asyncio.sleep(0.05)
        await cl.send("pad", pan=0, tilt=0, zoom=0)
        await asyncio.sleep(0.2)
        p1 = studio.cam.get_state().pan
        check("videogame move o pan para a esquerda e para ao soltar", p1 < p0 - 20 and sim.cmd_pan == 0,
              f"{p0} -> {p1}")

        # ---- navegador fecha no meio do movimento
        ws2 = await http.ws_connect(base + "/ws")
        cl2 = Client(ws2)
        await hold(cl2, 0.4, "jog", pan=1, tilt=0, speed=10)
        moving = sim.cmd_pan != 0
        await ws2.close()
        await asyncio.sleep(0.25)
        check("fechar a página no meio do movimento para a câmera", moving and sim.cmd_pan == 0)

        # ---- PARAR TUDO
        await hold(cl, 0.3, "jog", pan=1, tilt=0, speed=10)
        await cl.call("stop")
        await asyncio.sleep(0.1)
        check("PARAR TUDO", sim.cmd_pan == 0)

        # ---- gravar e tocar preset
        await cl.call("record_start")
        await hold(cl, 1.2, "jog", pan=1, tilt=1, speed=8)
        await cl.call("jog", pan=0, tilt=0)
        await asyncio.sleep(0.4)
        name = await cl.call("record_stop", name="Teste web", smoothing=0.2)
        await asyncio.sleep(0.3)
        presets = await cl.call("presets")
        check("gravar preset", name == "Teste web" and presets and presets[-1]["name"] == "Teste web",
              f"{len(presets)} preset(s)")
        idx = len(presets) - 1
        end_pos = None
        await cl.call("preset_play", index=idx, name="Teste web", speed=1.5)
        await asyncio.sleep(0.3)
        t0 = time.monotonic()
        while studio.player.playing and time.monotonic() - t0 < 20:
            await asyncio.sleep(0.1)
        end_pos = studio.cam.get_state()
        check("tocar preset", not studio.player.playing, f"terminou em pan {end_pos.pan}, tilt {end_pos.tilt}")
        await cl.call("preset_hotkey", index=idx, name="Teste web", key="F3")
        await cl.call("preset_rename", index=idx, name="Teste web", new_name="Teste renomeado")
        presets = await cl.call("presets")
        check("renomear e atalho", presets[idx]["name"] == "Teste renomeado" and presets[idx]["hotkey"] == "F3")
        try:
            await cl.call("preset_delete", index=idx, name="Nome errado")
            stale_ok = False
        except RuntimeError:
            stale_ok = True
        check("não exclui se a lista mudou", stale_ok)
        await cl.call("preset_delete", index=idx, name="Teste renomeado")
        presets = await cl.call("presets")
        check("excluir preset", all(p["name"] != "Teste renomeado" for p in presets))

        # ---- keyframes
        kfs = [{"pan": -100, "tilt": 0, "zoom": 0, "duration": 1, "easing": "suave", "hold": 0},
               {"pan": 100, "tilt": 50, "zoom": 1000, "duration": 1.5, "easing": "linear", "hold": 0}]
        await cl.call("kf_save", name="KF web", keyframes=kfs)
        presets = await cl.call("presets")
        check("salvar keyframes", presets[-1]["name"] == "KF web" and presets[-1]["kind"] == "keyframes"
              and abs(presets[-1]["duration"] - 1.5) < 0.05)
        await cl.call("preset_play", index=len(presets) - 1, name="KF web")
        await asyncio.sleep(0.5)
        t0 = time.monotonic()
        while studio.player.playing and time.monotonic() - t0 < 20:
            await asyncio.sleep(0.1)
        await asyncio.sleep(2.0)     # correção final (goto lento) depois do movimento
        st = studio.cam.get_state()
        check("tocar keyframes chega no fim", abs(st.pan - 100) < 10 and abs(st.tilt - 50) < 10,
              f"pan {st.pan} tilt {st.tilt} zoom {st.zoom}")

        # ---- clique-para-apontar
        await cl.call("goto", pan=0, tilt=0, zoom=0)
        await asyncio.sleep(2.5)
        p0 = studio.cam.get_state().pan
        await cl.call("click", x=0.8, y=0.5)
        await asyncio.sleep(2.5)
        p1 = studio.cam.get_state().pan
        check("clique-para-apontar", p1 > p0 + 150, f"{p0} -> {p1}")

        # ---- vídeo MJPEG
        r = await http.get(base + "/video.mjpg")
        got = b""
        t0 = time.monotonic()
        while got.count(b"\xff\xd8") < 3 and time.monotonic() - t0 < 5:
            got += await r.content.read(65536)
        r.close()
        check("vídeo MJPEG", got.count(b"\xff\xd8") >= 3, f"{len(got)} bytes")

        # ---- videogame: configuração
        cfg = await cl.call("pad_config")
        cfg["settings"]["deadzone"] = 0.2
        cfg["mapping"]["buttons"] = {"0": "home"}
        cfg2 = await cl.call("pad_config_save", settings=cfg["settings"], mapping=cfg["mapping"])
        check("salvar configuração do videogame", cfg2["settings"]["deadzone"] == 0.2
              and cfg2["mapping"]["buttons"] == {"0": "home"})

        # ---- importar dados do PC
        import json as _json
        fov = {"calibrated": True, "latency": 0.6, "table": {"0": [920.0, 518.0], "16384": [40.0, 22.0]}}
        fd = aiohttp.FormData()
        fd.add_field("arquivos", _json.dumps(fov).encode(), filename="campo_de_visao.json")
        fd.add_field("arquivos", _json.dumps([]).encode(), filename="presets.json")
        fd.add_field("arquivos", b"oi", filename="outra_coisa.txt")
        r = await http.post(base + "/api/importar", data=fd)
        d = await r.json()
        check("importar dados do PC", d["ok"] and d["data"]["fov_calibrated"]
              and sorted(d["data"]["importados"]) == ["campo_de_visao.json", "presets.json"]
              and studio.fov.at(0) == (920.0, 518.0) and studio.presets == [], str(d))

        await ws.close()
    await runner.cleanup()
    ok = all(results)
    print("OK" if ok else "FALHOU", f"({sum(results)}/{len(results)})", flush=True)
    os._exit(0 if ok else 1)


asyncio.run(main())
