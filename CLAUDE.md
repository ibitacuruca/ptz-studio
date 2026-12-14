# CLAUDE.md — PTZ Studio

Contexto para o Claude Code continuar este projeto. Leia inteiro antes de mexer.

## O que é

Programa em Python/Tkinter para controlar a câmera PTZ **NEOiD NDI 4K PRO** (fabricada pela Telycam) da
igreja. É usado junto com o controle físico **NEOiD/Telycam NDI Controller**. O vídeo final é produzido
no **OBS** com outras câmeras; a PTZ chega lá por cabo/NDI. Este programa só controla a câmera e mostra
um preview para o operador. Ele não gera o vídeo da transmissão.

- Usuário: Rafael, equipe de mídia da igreja. **Fala português (Brasil)**: responda em português.
  Textos da interface, mensagens de log e documentação ficam em português. Ele não é programador:
  explique o resultado em linguagem simples, sem jargão.
- PC: Windows 11, Ryzen 7 5700G (gráficos integrados, sem GPU dedicada), rede da igreja 192.168.10.x.
- Pasta do projeto no PC: `C:\Users\PC Com 03\Downloads\ptz-studio\ptz-studio`
- Para abrir: dois cliques em `iniciar.bat` (usa `pythonw app.py`). Janela: "PTZ Studio — NEOiD".

## Funcionalidades (todas funcionando)

1. **Controle manual**: setas, zoom, foco, Home, velocidades e PARAR TUDO (Esc).
2. **Presets de movimento**: gravação da trajetória feita pelo controle e reprodução em malha fechada
   (lê a posição a 25 Hz e corrige a velocidade), com velocidade de 0,25× a 3×. Atalhos F1–F12.
3. **Presets por keyframes**: pontos, duração, curva (suave/acelerar/desacelerar/linear) e pausas.
4. **Calibração de velocidades**: mede a resposta de cada nível de velocidade.
5. **Preview da câmera**: NDI (preferido) ou RTSP.
6. **Rastreio automático** (YOLOX-S), com várias pessoas, travar alvo com clique, zoom automático,
   enquadramento (Close etc.), zona morta, resposta e atraso do vídeo.
7. **Ajustes de imagem** (exposição, ganho, íris, shutter, balanço de branco etc.) por VISCA, com
   presets salvos.
8. **Controle de videogame USB** (XInput + WinMM via ctypes), com assistente de mapeamento e janela de
   sensibilidade (zona morta, curva expo, velocidade máxima de pan/tilt/zoom, inverter tilt).
9. **Simulador** embutido (`ptz/sim_camera.py`) para testar sem a câmera.

## Câmera — fatos verificados

- IP **192.168.10.88**. A interface web tem login, mas o programa não precisa: VISCA não usa senha.
  **Não digite senhas em páginas de login**; peça ao usuário para fazer isso.
- **VISCA over IP (Sony)**, UDP **52381**. A câmera responde na porta local 52381 (modo
  `udp-52381`, detectado automaticamente em `ptz/visca.py`). Usa eco de sequência.
- Unidades: pan positivo = direita, tilt positivo = cima, zoom 0–16384 (o máximo real vem da
  calibração de campo de visão, que leva o zoom até o tele até estabilizar; `zoom_direct(0x4000)`
  NÃO serve para achar o máximo).
- Velocidade de pan: nível 1 ≈ 7,5 unidades/s, máximo ≈ 450 u/s. Campo de visão no zoom 0 ≈ 920×518
  unidades.
- **ONVIF** na porta 8000; os endereços RTSP vêm da descoberta ONVIF (`ptz/video.py`).
- **RTSP**: o substream 640x360 a 30 fps tem cerca de **0,6 s** de atraso (UDP e TCP dão o mesmo).
- **NDI HX3**: fonte `"NEOID NDI 4K PRO (HX-Stream-192.168.10.112)"`. O IP no nome é só o nome do
  canal; o NDI acha a câmera pelo nome. Lido por ctypes com o **NDI 6 Runtime**:
  `C:\Program Files\NDI\NDI 6 Tools\Runtime\Processing.NDI.Lib.x64.dll`.
  Em qualidade total (`BANDWIDTH_HIGHEST`) o atraso é de cerca de **0,27–0,32 s**.
- **Codificação da câmera (stream principal)**: H264, **Perfil Base** (Baseline), 1920x1080, 60 fps,
  CBR. Era "Alto Perfil" e o NDI travava no preview. A troca para Base resolveu. **Não volte para Alto.**
- **SRT**: a câmera é Listener na porta 1600, latência 120 ms,
  `srt://192.168.10.88:1600?streamid=r=1` (r=0 = principal). **Não funciona** no programa: o FFmpeg
  embutido no OpenCV e no PyAV 19.0.2 não tem SRT ("Protocol not found"). `ptz/srt.py` existe, mas não
  é usado. Como o NDI ficou bom, o SRT não é prioridade.
- Outros recursos da câmera ainda não usados: FreeD (posição em alta frequência), tally.

## Arquitetura

```
app.py                interface Tkinter (≈78 KB): painéis, janelas de imagem/controle/sensibilidade
ptz/visca.py          cliente VISCA over IP (detecção de transporte, comandos, consultas)
ptz/camera.py         thread de leitura de posição + histórico (state_at(t) para compensar atraso)
ptz/calibration.py    calibração de velocidades; SpeedMapper (dither entre níveis, zero_pwm)
ptz/motion.py         trajetórias, keyframes, gravador e player em malha fechada
ptz/sim_camera.py     câmera VISCA simulada (usada pelo botão "Usar simulador" e pelos testes)
ptz/video.py          VideoSource RTSP (OpenCV/FFmpeg com opções de baixo atraso) + descoberta ONVIF
ptz/ndi.py            NDILib/NDISource via ctypes; de-jitter pelo horário da câmera; buffer do preview
ptz/srt.py            SRTSource via PyAV (não funciona; ver acima)
ptz/detector.py       YOLOX-S em ONNX via OpenCV DNN (≈11 fps na CPU); modelo em dados/modelos/
ptz/tracking.py       FovModel, measure_latency, calibrate_fov, PersonTrack, Tracker, overlay
ptz/image.py          parâmetros de imagem VISCA + presets
ptz/gamepad.py        backends XInput/WinMM, mapeamento, DEFAULT_SETTINGS, shape() (zona morta/expo)
ptz/storage.py        caminhos dos arquivos em dados/
ptz/studio.py         "cérebro" sem janela (Studio) usado pela versão web: mesma lógica do app.py
ptz/web/server.py     servidor aiohttp: /, /video.mjpg (preview MJPEG), /ws (comandos + estado), /api/estado
ptz/web/static/       tela do navegador (index.html, app.js, style.css; sem build, sem bibliotecas)
servidor_web.py       entrada da versão web (--porta, --dados, --simulador)
servidor/             instalar.sh + ptz-studio.service (Debian do ita-server); ver SERVIDOR.md
tests/                testes com o simulador (rodar: python tests/test_X.py — scripts, não pytest)
diagnostico_*.py/.bat ferramentas de diagnóstico de vídeo/atraso (ver abaixo)
LEIA-ME.md            manual do usuário (em português)
```

### Dados (`dados\`, no PC; não versionar)

`config.json` (IP, porta, nome NDI, `preview_buffer_ms`...), `calibracao.json`,
`campo_de_visao.json`, `controle.json` (mapa do gamepad + sensibilidade), `presets.json`,
`presets_imagem.json`, `atraso.json` (`{"ndi":0.32,"rtsp":0.6}`), `rastreio_log.csv`, `modelos/`
(yolox_s.onnx).

### Vídeo (estado atual)

- Combobox "Vídeo": **Automático / NDI / RTSP**. Automático e NDI abrem o NDI em `BANDWIDTH_HIGHEST`
  com `max_width=640`, para o preview e para o rastreio. Se não ficar "ao vivo" em 12 s, o
  Automático cai para RTSP.
- O app mantém fontes separadas de preview e de rastreio (`self.video`, `self.track_video`,
  `_use_video`, `_use_track_video`).
- **Buffer do preview** (campo "Buffer ms", padrão 100, 0 = desligado): `NDISource.display_frame()`
  mostra cada quadro no horário ideal (horário da câmera + offset mínimo) + buffer. Absorve rajadas.
  **O rastreio NÃO usa o buffer**: usa `latest()`, sempre o quadro mais novo. O preview roda num
  laço próprio de cerca de 60 Hz (`_preview_loop`).
- O atraso usado pelo rastreio vem de `dados/atraso.json` conforme o tipo de vídeo (`_latencies()`).

### Rastreio — decisões importantes (resultado de testes reais com pessoas)

- O atraso do vídeo é crítico. Com 0,25 s assumido e 0,6 s real, a câmera disparava. Por isso: atraso
  medido, histórico de posição (`state_at`) para compensar, ganho limitado a 0,75/atraso e limites.
- Multipessoa: `PersonTrack` em coordenadas de mundo (pan/tilt), aparência por histograma HSV,
  exclusão de quem aparece junto no mesmo quadro. Isso evita a troca de ID quando as pessoas se cruzam.
- Eixo vertical: estima a cabeça pelo percentil 35 dos últimos 3 s, com persistência de 1 s, para o
  pregador gesticulando não fazer a câmera subir e descer. A regra é relaxada durante o zoom.
  Detecção de corte pelas frações f1/f3.
- Zoom automático só aproxima com a pessoa bem enquadrada e a câmera parada (velocidade 0), com
  intervalos mínimos. Zoom e tilt são coordenados para não ficar "bombeando".
- SpeedMapper com dither e `zero_pwm=False` no rastreio; velocidade mínima de arrasto perto do alvo.
  **As correções precisam ser suaves**: é exigência explícita do usuário.

## Como trabalhar neste projeto

- Dependências: Python 3.11+, `opencv-python`, `numpy`. NDI exige o NDI 6 Tools/Runtime instalado.
  Versão web: `aiohttp` e `opencv-python-headless` (`requirements-servidor.txt`).
  PyAV está instalado, mas não é necessário.
- **Rode os testes do simulador depois de mexer em tracking/camera/calibration/motion**:
  `python tests/test_sim.py`, `test_tracking.py`, `test_multi.py`, `test_pregador.py`, `test_image.py`
  (e `test_web.py` depois de mexer em `studio.py`/`web/`).
  Eles imprimem métricas (erro, inversões, tempo com a cabeça cortada). Compare antes e depois.
- Teste rápido de comunicação: `python teste_conexao.py 192.168.10.88` (a câmera mexe um pouco).
- **Não mova a câmera durante culto ou transmissão.** Calibrações (velocidade, campo de visão,
  atraso) giram a câmera: pergunte antes.
- Scripts de diagnóstico que usam NDI precisam terminar com `os._exit(0)`. Sem isso, a biblioteca NDI
  mantém o processo vivo e a janela de console fica aberta, recebendo vídeo e pesando no PC.
- Diagnósticos úteis:
  - `atraso_ndi.bat` / `diagnostico_atraso.py`: atraso relativo NDI × RTSP por correlação de
    movimento, sem mover a câmera (precisa de correlação ≥ 0,3, ou seja, movimento na cena).
  - `diagnostico_ndi.py`: fluidez (pausas, intervalo entre quadros).
  - `diagnostico_buffer.py`: simulação de buffer.
- Instalar pacote: `python -m pip install <pacote>` (o .bat `instalar_video.bat` faz isso para o OpenCV).
- Antes de reiniciar o app para testar, feche o PTZ Studio aberto. Duas instâncias brigam pela porta
  VISCA 52381.

## Pendências / ideias

- Medir de novo o atraso do NDI em qualidade total com mais movimento na cena e salvar em
  `atraso.json` (hoje está 0,32; a medição deu cerca de 0,27, mas com correlação de 0,26).
- Atualizar `LEIA-ME.md` com o vídeo NDI, o buffer e o perfil Base da câmera.
- Próximas fases já combinadas com o usuário:
  - integração com o **OBS** (obs-websocket: disparar presets ao trocar de cena);
  - usar os botões do controle NEOiD;
  - **FreeD** para ler a posição com mais frequência e menos atraso;
  - tally.
- SRT só se aparecer um FFmpeg com libsrt (opcional; o NDI já atende).
- Repositório: github.com/ibitacuruca/ptz-studio (privado). `dados/` não é versionado.

## Versão web / servidor (desde dez/2026)

- Roda no **ita-server** (Debian 13, kernel RT com áudio Dante, Xeon W3530 **sem AVX**, LAN
  192.168.10.207, VPN WireGuard 10.8.0.15). Porta **8095** (80/443/8080 são de outros apps; 8090 é do Itaflix).
  Pastas: `/opt/ptz-studio` (código + venv + `ndi/libndi.so.6`), `/srv/ptz-studio` (dados),
  `/etc/ptz-studio/ptz-studio.env`. Serviço systemd `ptz-studio` com `Nice=10`. Instalar/atualizar:
  `sudo bash servidor/instalar.sh` (ver `SERVIDOR.md`).
- **O app.py (Windows) continua sendo mantido**; a web não substitui. Lógica nova que valha para os
  dois deve ir para `ptz/` (o `Studio` repete partes do `App`: ao mudar um, confira o outro).
- NDI no Linux: `ptz/ndi.py` carrega `libndi.so.6` (NDI SDK for Linux; só exige SSSE3). Sem o
  avahi-daemon, a fonte é achada perguntando direto ao IP da câmera (`extra_ips`) e o receptor usa o
  `p_url_address`. Não instalar/ligar o avahi-daemon no servidor sem perguntar (rede do Dante).
- Segurança web: movimento manual só vale enquanto o navegador repete o comando (a cada 150 ms);
  sem notícia por 0,6 s (`MANUAL_TIMEOUT_S`) ou se o WebSocket fecha, a câmera para.
- Vídeo pausa sozinho sem ninguém com a tela aberta (`web_video_idle_s`, padrão 120 s).
- Gamepad pela Gamepad API do navegador (layout "standard"); mapeamento em `controle.json`, chave
  `"navegador"`. Firefox exige HTTPS para o gamepad; Chrome/Edge funcionam em HTTP.
- Rastreio no servidor: `NanoDetDetector` (NanoDet-Plus 416, OpenCV Zoo, 4 MB) em `ptz/detector.py`,
  escolhido no "auto" quando a CPU não tem AVX2 (`cfg["detector"]`: auto/leve/preciso). Medido com
  AVX desligado no OpenCV: YOLOX-S 640 ≈ 426 ms/quadro, NanoDet ≈ 32 ms; no ita-server o YOLOX deu
  0,9 q/s. NanoDet com conf 0,45 acha ~93% das pessoas do YOLOX quase sem falsos positivos.
- Teste: `python tests/test_web.py` (precisa de `aiohttp`; sem ele o teste é pulado).

## Instalador e segurança (desde nov/2026)

- `.github/workflows/instalador.yml` (Windows): roda os testes, empacota com PyInstaller
  (`dist/PTZ Studio/`) e gera o instalador Inno Setup (`instalador/ptz_studio.iss`) em `saida/`.
  Cada push na main publica uma *release* com o .exe. `instalador/gerar_instalador.bat` faz o mesmo no PC.
- Versão instalada (`sys.frozen`): dados em `%LOCALAPPDATA%\PTZ Studio\dados` (`storage._data_dir`;
  `PTZ_STUDIO_DADOS` sobrepõe). Pelo código-fonte continua `dados/` ao lado do app.py.
- Player e rastreio param a câmera quando a posição fica velha (`motion.STALE_S` = 0,8 s) ou em erro.
  Teste: `tests/test_seguranca.py` (usa `SimCamera.mute_inquiries`).
- Uma instância só (trava em 127.0.0.1:52399). Para sair, use `ptz.ndi.hard_exit()` (TerminateProcess): no Windows até `os._exit` pode travar dentro da DLL do NDI e deixar o processo "Não respondendo", ainda ligado à câmera (visto no PC em 28/11/2026: 4 cópias antigas penduradas).
- **NDI trava por causa da câmera, não do PC** (medido em 28/11/2026 com `diagnostico_ndi2.py`): a câmera
  filma a cada 33 ms, mas o NDI|HX chega em rajadas (pausa de ~0,3 s a cada ~0,7 s), igual com
  decodificação por CPU ou GPU, sem descarte e com CPU folgada. Ajustes da placa de rede (economia de
  energia, moderação de interrupção) não mudaram nada. Solução: buffer automático do preview
  (`NDISource.buffer_auto`, `preview_buffer_auto` no config, padrão ligado) = maior rajada dos últimos
  20 s + 40 ms (máx. 500 ms). O rastreio continua sem buffer.
- Preview limitado a `preview_fps` (padrão 30). NDI: reduz a imagem com 4 canais antes de tirar o alfa
  (≈10× mais rápido que redimensionar a fatia de 3 canais).
