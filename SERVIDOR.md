# PTZ Studio no servidor (versão web)

A versão web roda no servidor da comunicação (ita-server) e a tela abre no navegador de
qualquer computador da rede ou da VPN. O programa de janela do Windows (`iniciar.bat`)
continua existindo e funcionando igual: são duas formas de usar o mesmo programa.

## Como abrir

- Pela VPN (WireGuard): **http://10.8.0.15:8095**
- Na rede da igreja: **http://192.168.10.207:8095**

Use **Chrome ou Edge**. O Firefox só deixa usar o controle de videogame em páginas HTTPS.

Várias pessoas podem abrir a tela ao mesmo tempo. Todas veem a mesma câmera, os mesmos
presets e o mesmo registro. Se duas mexerem ao mesmo tempo, vale o último comando.

## O que tem na tela

Igual ao programa do Windows, organizado em abas à direita:

- **Controle**: setas (segure com o mouse ou o dedo), zoom, velocidades, Home, foco,
  calibração de velocidades.
- **Presets**: gravar movimento, lista, reproduzir (com velocidade), ir para o início,
  renomear, atalho F1–F12, mudar a ordem, excluir.
- **Keyframes**: montar movimentos ponto a ponto (duração, curva, pausa), testar e salvar.
- **Rastreio**: seguir pessoa, mostrar pessoas, soltar alvo, enquadramento, zoom automático,
  zona morta, resposta, atraso do vídeo, calibração do campo de visão. Clique numa pessoa no
  vídeo para travar nela; clique num ponto vazio para apontar a câmera ali.
- **Imagem**: exposição, ganho, íris, obturador, balanço de branco etc., e presets de imagem.
- **Videogame**: o controle USB ligado **no computador onde a tela está aberta**. Sensibilidade
  (zona morta, curva, velocidade máxima, inverter tilt) e botões configuráveis ("Aprender").

O botão vermelho **PARAR TUDO** fica sempre no topo (atalho: **Esc**). Teclado: setas movem a
câmera, **+** e **−** dão zoom, **F1–F12** tocam presets.

### Segurança

- Se a página fechar ou a rede cair enquanto alguém segura uma seta ou o analógico, o
  servidor para a câmera sozinho em menos de 1 segundo.
- Como no programa do Windows, presets e rastreio param a câmera se ela parar de informar a
  posição.
- **Não rode calibrações durante o culto ou a transmissão**: a câmera gira.

## Instalar ou atualizar no servidor

No servidor (por SSH: `ssh ita-server@10.8.0.15`):

```bash
git clone https://github.com/ibitacuruca/ptz-studio.git    # só na 1ª vez
cd ptz-studio
git pull                                                   # para atualizar
sudo bash servidor/instalar.sh
```

O instalador:

1. confere se a porta 8095 está livre (se estiver ocupada, para e mostra as portas livres) e se o servidor alcança a câmera (192.168.10.88);
2. cria o usuário `ptz-studio` e as pastas `/opt/ptz-studio` (programa), `/srv/ptz-studio`
   (dados) e `/etc/ptz-studio` (configuração);
3. instala o Python do programa num ambiente próprio (`/opt/ptz-studio/venv`);
4. baixa o **NDI SDK para Linux** (pede para aceitar a licença do NDI). Sem o NDI, o vídeo usa
   RTSP, com um pouco mais de atraso;
5. cria o serviço `ptz-studio`, que liga sozinho com o servidor, com prioridade baixa
   (`Nice=10`) para não atrapalhar o áudio (Dante).

Opções: `--porta 8096` (outra porta, se a 8095 estiver ocupada), `--sem-ndi`, `--importar-dados PASTA` (veja abaixo).

### Levar os presets e calibrações do PC

Copie a pasta `dados` do PC para o servidor (por exemplo pelo compartilhamento Samba) e rode:

```bash
sudo bash servidor/instalar.sh --importar-dados /caminho/da/pasta/dados
```

No PC, a pasta fica em `%LOCALAPPDATA%\PTZ Studio\dados` (programa instalado) ou na pasta
`dados` ao lado do `app.py`. São copiados: presets, calibrações, campo de visão, atraso,
presets de imagem e configuração do controle.

## Dia a dia

| O quê | Comando |
|---|---|
| Ver se está rodando | `systemctl status ptz-studio` |
| Ver o registro ao vivo | `journalctl -u ptz-studio -f` |
| Reiniciar | `sudo systemctl restart ptz-studio` |
| Parar | `sudo systemctl stop ptz-studio` |

O servidor conecta sozinho na câmera quando liga, e tenta de novo a cada minuto se ela estiver
desligada. Se alguém clicar em **Desconectar** na tela, ele para de tentar até alguém clicar
em **Conectar**.

Quando ninguém está com a tela aberta (e o rastreio está desligado), o vídeo é pausado depois de
2 minutos para economizar o processador do servidor. Ele volta sozinho quando alguém abre a tela.

## Observações

- O processador do servidor (Xeon W3530, sem AVX) é bem mais fraco que o do PC da igreja. Por isso,
  no servidor o rastreio usa um **detector leve** (NanoDet), cerca de 13 vezes mais rápido que o do
  PC (YOLOX-S, que lá fazia menos de 1 quadro por segundo). Ele acha cerca de 93% das pessoas que o
  detector do PC acha; erra mais com quem está muito longe/pequeno. A escolha fica na aba Rastreio
  ("Detector de pessoas": Automático, Leve ou Preciso). Desligue "Mostrar pessoas" quando não estiver
  usando o rastreio.
- O PC e o servidor podem controlar a câmera ao mesmo tempo, mas evite: dois programas mandando
  comandos podem brigar.
- Configurações finas em `/srv/ptz-studio/config.json` (reinicie depois de mudar):
  `web_preview_fps` (padrão 25), `web_jpeg_quality` (75), `web_video_width` (640),
  `web_video_idle_s` (120; 0 = nunca pausa), `detector_threads` (3), `detector` (`"auto"`, `"leve"` ou `"preciso"`), `auto_connect` (true),
  `ndi_bandwidth` (`"lowest"` usa o fluxo leve do NDI, se a câmera oferecer).
- HTTPS (opcional, para usar o controle no Firefox): `--certificado arquivo.pem --chave chave.pem`
  no `servidor_web.py` (ou `PTZ_WEB_CERT`/`PTZ_WEB_KEY` em `/etc/ptz-studio/ptz-studio.env`).

## Testar no seu computador, sem servidor

```bash
python -m pip install aiohttp
python servidor_web.py --simulador
```

e abra http://localhost:8095. O simulador mostra uma grade que anda conforme a câmera virtual.
