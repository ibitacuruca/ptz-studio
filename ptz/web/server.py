"""
Servidor web do PTZ Studio (aiohttp).

    GET  /              a tela (HTML/JS/CSS estáticos, sem compilação)
    GET  /video.mjpg    preview da câmera em MJPEG (funciona em qualquer navegador)
    GET  /api/estado    estado atual em JSON (diagnóstico)
    WS   /ws            comandos do navegador e estado empurrado ~10 vezes por segundo

Protocolo do WebSocket: o navegador manda {"id": n, "cmd": "nome", ...argumentos} e recebe
{"type": "reply", "id": n, "ok": true/false, "data"/"error"}. O servidor manda também
{"type": "state", ...} periodicamente, com o registro novo e, quando mudou, a lista de presets.
"""
import asyncio
import concurrent.futures
import json
import os
import time

from aiohttp import WSMsgType, web

from ..studio import FRAMINGS, HOTKEYS, Studio, StudioError
from ..motion import EASINGS
from ..version import __version__

STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STATE_PERIOD = 0.1


class WebApp:
    def __init__(self, studio: Studio):
        self.studio = studio
        # comandos de movimento numa fila só (a ordem importa: andar, parar…)
        self.move_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="mov")
        # o resto (ajustes de imagem, consultas) numa fila separada, para não atrasar o movimento
        self.misc_pool = concurrent.futures.ThreadPoolExecutor(max_workers=3, thread_name_prefix="misc")
        self.clients = set()
        s = studio
        # nome do comando -> (função, fila). As funções recebem os argumentos do JSON.
        self.commands = {
            "connect": (lambda a: s.connect(a.get("host"), a.get("port")), "misc"),
            "disconnect": (lambda a: s.disconnect(), "misc"),
            "simulator": (lambda a: s.start_simulator(), "misc"),
            "jog": (lambda a: s.jog(a.get("pan", 0), a.get("tilt", 0), a.get("speed")), "move"),
            "zoom": (lambda a: s.jog_zoom(a.get("dir", 0), a.get("speed")), "move"),
            "pad": (lambda a: s.pad(a.get("pan"), a.get("tilt"), a.get("zoom")), "move"),
            "stop": (lambda a: s.stop_all(), "stop"),
            "home": (lambda a: s.home(), "move"),
            "focus": (lambda a: s.focus_one_push(), "move"),
            "goto": (lambda a: s.goto(a["pan"], a["tilt"], a.get("zoom")), "move"),
            "click": (lambda a: s.click(a["x"], a["y"]), "move"),
            "speeds": (lambda a: s.set_speeds(a.get("jog"), a.get("zoom")), "misc"),
            "video_options": (lambda a: s.set_video_options(a.get("source"), a.get("buffer_ms"),
                                                            a.get("buffer_auto")), "misc"),
            "position": (lambda a: s.position(), "misc"),
            # presets
            "presets": (lambda a: s.presets_list(), "misc"),
            "preset_play": (lambda a: s.play_index(a["index"], a.get("name"), a.get("speed", 1.0)), "move"),
            "preset_hotkey_play": (lambda a: s.play_hotkey(a["key"], a.get("speed", 1.0)), "move"),
            "preset_stop": (lambda a: s.stop_preset(), "stop"),
            "preset_goto_start": (lambda a: s.preset_goto_start(a["index"], a.get("name")), "move"),
            "preset_rename": (lambda a: s.preset_rename(a["index"], a.get("name"), a.get("new_name")), "misc"),
            "preset_hotkey": (lambda a: s.preset_hotkey(a["index"], a.get("name"), a.get("key")), "misc"),
            "preset_delete": (lambda a: s.preset_delete(a["index"], a.get("name")), "misc"),
            "preset_move": (lambda a: s.preset_move(a["index"], a.get("name"), a.get("delta", 1)), "misc"),
            "record_start": (lambda a: s.record_start(), "move"),
            "record_stop": (lambda a: s.record_stop(a.get("name"), a.get("smoothing", 0.25), bool(a.get("discard"))), "move"),
            "kf_test": (lambda a: s.kf_test(a["keyframes"]), "move"),
            "kf_save": (lambda a: s.kf_save(a.get("name"), a["keyframes"], a.get("replace_index"),
                                            a.get("replace_name")), "misc"),
            # calibrações
            "calibrate_speeds": (lambda a: s.calibrate_speeds(), "misc"),
            "calibrate_fov": (lambda a: s.calibrate_fov(), "misc"),
            # rastreio
            "track_follow": (lambda a: s.set_following(bool(a.get("on"))), "move"),
            "track_detect": (lambda a: s.set_detection(bool(a.get("on"))), "misc"),
            "track_release": (lambda a: s.release_target(), "misc"),
            "track_settings": (lambda a: s.set_track_settings(a.get("framing"), a.get("auto_zoom"),
                                                              a.get("deadzone"), a.get("gain"),
                                                              a.get("latency"), a.get("detector")), "misc"),
            # imagem
            "image_state": (lambda a: s.image_state(bool(a.get("reread"))), "image"),
            "image_set": (lambda a: s.image_set(a["key"], a["value"]), "image"),
            "image_wb_one_push": (lambda a: s.image_wb_one_push(), "image"),
            "image_preset_save": (lambda a: s.image_preset_save(a.get("name")), "image"),
            "image_preset_apply": (lambda a: s.image_preset_apply(a.get("name")), "image"),
            "image_preset_delete": (lambda a: s.image_preset_delete(a.get("name")), "image"),
            # controle de videogame
            "pad_config": (lambda a: s.pad_config(), "misc"),
            "pad_config_save": (lambda a: s.save_pad_config(a.get("settings"), a.get("mapping")), "misc"),
            "pad_action": (lambda a: s.pad_action(a.get("action")), "move"),
        }

    # ------------------------------------------------------------------ HTTP
    async def index(self, request):
        return web.FileResponse(os.path.join(STATIC, "index.html"),
                                headers={"Cache-Control": "no-cache"})

    async def api_import(self, request):
        """Recebe os arquivos da pasta "dados" do PC (formulário com vários arquivos)."""
        files = {}
        reader = await request.multipart()
        while True:
            part = await reader.next()
            if part is None:
                break
            if part.filename:
                data = await part.read(decode=False)
                if len(data) > 20 * 1024 * 1024:
                    return web.json_response({"ok": False, "error": f"{part.filename}: arquivo grande demais"})
                files[part.filename] = bytes(data)
        loop = asyncio.get_running_loop()
        try:
            res = await loop.run_in_executor(self.misc_pool, self.studio.import_files, files)
            return web.json_response({"ok": True, "data": res})
        except StudioError as e:
            return web.json_response({"ok": False, "error": str(e)})

    async def api_state(self, request):
        return web.json_response(self.studio.snapshot())

    async def video(self, request):
        """MJPEG: cada quadro novo vai como uma parte. O navegador mostra num <img>."""
        resp = web.StreamResponse(headers={
            "Content-Type": "multipart/x-mixed-replace; boundary=quadro",
            "Cache-Control": "no-cache, no-store", "Pragma": "no-cache"})
        await resp.prepare(request)
        st = self.studio
        st.viewers += 1
        loop = asyncio.get_running_loop()
        last = 0
        try:
            while True:
                seq, data = await loop.run_in_executor(None, st.wait_jpeg, last, 1.0)
                if data is None or seq == last:
                    if st.video is None:
                        await asyncio.sleep(0.5)
                    continue
                last = seq
                await resp.write(b"--quadro\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                 + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            st.viewers -= 1
        return resp

    # ------------------------------------------------------------------ WebSocket
    async def ws(self, request):
        ws = web.WebSocketResponse(heartbeat=5.0, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(request)
        self.clients.add(ws)
        client = {"log_seq": 0, "presets_ver": -1, "moved": False}
        loop = asyncio.get_running_loop()
        st = self.studio
        await ws.send_json({"type": "hello", "version": __version__, "framings": list(FRAMINGS),
                            "easings": list(EASINGS), "hotkeys": HOTKEYS,
                            "logs": st.logs_since(0)})
        client["log_seq"] = st.log_seq
        pusher = asyncio.create_task(self._push_state(ws, client))
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    req = json.loads(msg.data)
                except ValueError:
                    continue
                asyncio.create_task(self._handle(ws, req, client, loop))
        finally:
            pusher.cancel()
            self.clients.discard(ws)
            if client["moved"]:
                # quem estava movendo a câmera fechou/perdeu a conexão: para na hora
                await loop.run_in_executor(self.move_pool, st.manual_released)
        return ws

    async def _handle(self, ws, req, client, loop):
        rid = req.get("id")
        name = req.get("cmd")
        entry = self.commands.get(name)
        if entry is None:
            reply = {"type": "reply", "id": rid, "ok": False, "error": "comando desconhecido"}
        else:
            fn, queue = entry
            if name in ("jog", "zoom", "pad"):
                client["moved"] = True
            try:
                if queue == "stop":
                    # PARAR não espera na fila de movimento
                    data = await loop.run_in_executor(None, fn, req)
                else:
                    pool = self.move_pool if queue == "move" else self.misc_pool
                    data = await loop.run_in_executor(pool, fn, req)
                reply = {"type": "reply", "id": rid, "ok": True, "data": data}
            except StudioError as e:
                reply = {"type": "reply", "id": rid, "ok": False, "error": str(e)}
            except (KeyError, ValueError, TypeError) as e:
                reply = {"type": "reply", "id": rid, "ok": False, "error": f"pedido inválido ({e})"}
            except Exception as e:  # noqa
                reply = {"type": "reply", "id": rid, "ok": False, "error": str(e)}
                self.studio.log(f"Erro ({name}): {e}")
        if rid is not None and not ws.closed:
            try:
                await ws.send_json(reply, dumps=_dumps)
            except (ConnectionResetError, RuntimeError):
                pass

    async def _push_state(self, ws, client):
        st = self.studio
        try:
            while not ws.closed:
                snap = st.snapshot()
                snap["type"] = "state"
                snap["clients"] = len(self.clients)
                if snap["log_seq"] != client["log_seq"]:
                    snap["logs"] = st.logs_since(client["log_seq"])
                    client["log_seq"] = snap["log_seq"]
                if snap["presets_ver"] != client["presets_ver"]:
                    snap["presets"] = st.presets_list()
                    client["presets_ver"] = snap["presets_ver"]
                await ws.send_json(snap, dumps=_dumps)
                await asyncio.sleep(STATE_PERIOD)
        except (ConnectionResetError, RuntimeError, asyncio.CancelledError):
            pass


def _dumps(obj):
    return json.dumps(obj, ensure_ascii=False, default=str)


def make_app(studio: Studio) -> web.Application:
    w = WebApp(studio)
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app["webapp"] = w
    app.router.add_get("/", w.index)
    app.router.add_get("/video.mjpg", w.video)
    app.router.add_get("/api/estado", w.api_state)
    app.router.add_post("/api/importar", w.api_import)
    app.router.add_get("/ws", w.ws)
    app.router.add_static("/static/", STATIC, append_version=False)

    @web.middleware
    async def no_cache(request, handler):
        resp = await handler(request)
        if request.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp
    app.middlewares.append(no_cache)

    async def on_shutdown(app):
        for ws in list(w.clients):
            await ws.close()
        studio.close()
    app.on_shutdown.append(on_shutdown)
    return app
