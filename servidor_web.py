"""
PTZ Studio, versão web: roda num servidor (ou em qualquer PC) e a tela abre no navegador.

    python servidor_web.py                      (porta 8095, dados em ./dados)
    python servidor_web.py --porta 8091 --dados /srv/ptz-studio

Depois abra  http://<ip do servidor>:8095  em qualquer computador da rede.
O app de janela (app.py / iniciar.bat) continua existindo e funcionando igual.
"""
import argparse
import os
import signal
import sys


def main():
    ap = argparse.ArgumentParser(description="PTZ Studio (versão web)")
    ap.add_argument("--endereco", default=os.environ.get("PTZ_WEB_HOST", "0.0.0.0"),
                    help="endereço onde escutar (padrão: todos)")
    ap.add_argument("--porta", type=int, default=int(os.environ.get("PTZ_WEB_PORT", "8095")))
    ap.add_argument("--dados", default=None, help="pasta dos dados (presets, calibrações, configuração)")
    ap.add_argument("--conectar", action="store_true",
                    help="conecta na câmera salva na configuração ao iniciar")
    ap.add_argument("--simulador", action="store_true", help="inicia já com a câmera simulada")
    ap.add_argument("--certificado", default=os.environ.get("PTZ_WEB_CERT"),
                    help="(opcional) arquivo .pem do certificado para HTTPS")
    ap.add_argument("--chave", default=os.environ.get("PTZ_WEB_KEY"),
                    help="(opcional) arquivo .pem da chave do certificado")
    a = ap.parse_args()
    if a.dados:
        os.environ["PTZ_STUDIO_DADOS"] = a.dados

    # importa depois de definir a pasta de dados (storage lê na importação)
    from aiohttp import web
    from ptz.studio import Studio
    from ptz.web.server import make_app

    studio = Studio()
    if a.simulador:
        studio.start_simulator()
    elif a.conectar or studio.cfg.get("auto_connect", True):
        studio.keep_connected()
    app = make_app(studio)
    ssl_ctx = None
    if a.certificado and a.chave:
        import ssl
        ssl_ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_ctx.load_cert_chain(a.certificado, a.chave)
    proto = "https" if ssl_ctx else "http"
    studio.log(f"Tela disponível em {proto}://<ip deste computador>:{a.porta}")

    def bye(*_):
        raise web.GracefulExit()
    signal.signal(signal.SIGTERM, bye)
    try:
        web.run_app(app, host=a.endereco, port=a.porta, ssl_context=ssl_ctx, print=None,
                    handle_signals=True, shutdown_timeout=3)
    finally:
        studio.close()
        # a biblioteca NDI mantém threads próprias: sem isto o processo pode não terminar
        from ptz.ndi import hard_exit
        hard_exit(0)


if __name__ == "__main__":
    sys.exit(main())
