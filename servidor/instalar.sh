#!/usr/bin/env bash
# Instala (ou atualiza) o PTZ Studio versão web no servidor Debian (ita-server).
#
#   cd ptz-studio            # a pasta do repositório
#   sudo bash servidor/instalar.sh [opções]
#
# Opções:
#   --porta N                 porta da tela no navegador (padrão 8095; 8090 é do Itaflix)
#   --importar-dados PASTA    copia presets/calibrações de uma pasta "dados" do PC
#   --aceito-licenca-ndi      aceita a licença do NDI SDK sem perguntar
#   --sem-ndi                 não instala o NDI (o vídeo usa só RTSP)
#
# Pode rodar de novo a qualquer momento para atualizar: os dados em /srv/ptz-studio ficam.
set -euo pipefail

APP=ptz-studio
OPT=/opt/$APP
SRV=/srv/$APP
ETC=/etc/$APP
PORTA=8095
PORTA_INFORMADA=0
IMPORTAR=""
ACEITO_NDI=0
SEM_NDI=0
NDI_URL="https://downloads.ndi.tv/SDK/NDI_SDK_Linux/Install_NDI_SDK_v6_Linux.tar.gz"
CAMERA_IP=192.168.10.88

while [[ $# -gt 0 ]]; do
  case "$1" in
    --porta) PORTA="$2"; PORTA_INFORMADA=1; shift 2 ;;
    --importar-dados) IMPORTAR="$2"; shift 2 ;;
    --aceito-licenca-ndi) ACEITO_NDI=1; shift ;;
    --sem-ndi) SEM_NDI=1; shift ;;
    *) echo "Opção desconhecida: $1"; exit 1 ;;
  esac
done

# atualização: mantém a porta já configurada, a menos que --porta seja informada
if [[ "$PORTA_INFORMADA" -eq 0 && -f /etc/$APP/$APP.env ]]; then
  P=$(sed -n 's/^PTZ_WEB_PORT=//p' /etc/$APP/$APP.env | head -1)
  [[ -n "$P" ]] && PORTA="$P"
fi

if [[ $EUID -ne 0 ]]; then echo "Rode com sudo: sudo bash servidor/instalar.sh"; exit 1; fi
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ -f "$SRC/servidor_web.py" ]] || { echo "Não achei servidor_web.py em $SRC"; exit 1; }

passo() { echo; echo "==> $*"; }

passo "Conferindo a porta $PORTA"
if ss -ltn "( sport = :$PORTA )" | grep -q LISTEN; then
  if systemctl is-active --quiet $APP; then
    echo "A porta $PORTA é do próprio PTZ Studio (atualização)."
  else
    echo "ERRO: a porta $PORTA já está em uso por outro programa:"; ss -ltnp "( sport = :$PORTA )" || true
    LIVRES=""
    for p in 8090 8091 8092 8093 8094 8095 8096 8097 8098 8099; do
      ss -ltn "( sport = :$p )" | grep -q LISTEN || LIVRES="$LIVRES $p"
    done
    echo "Portas livres na faixa 8090-8099:${LIVRES:- nenhuma}"
    echo "Rode de novo escolhendo uma delas, por exemplo: sudo bash servidor/instalar.sh --porta${LIVRES%% *}"
    exit 1
  fi
fi
if ss -lun "( sport = :52381 )" | grep -q 52381 && ! systemctl is-active --quiet $APP; then
  echo "Aviso: outro programa usa a porta UDP 52381 (VISCA). Se a conexão com a câmera falhar, é por isso."
fi

passo "Conferindo se o servidor alcança a câmera ($CAMERA_IP)"
if ping -c 2 -W 1 $CAMERA_IP >/dev/null 2>&1; then echo "Câmera respondeu ao ping."
else echo "Aviso: a câmera não respondeu ao ping (pode estar desligada). A instalação continua."; fi

passo "Pacotes do sistema"
NEED=()
dpkg -s python3-venv >/dev/null 2>&1 || NEED+=(python3-venv)
if [[ $SEM_NDI -eq 0 ]]; then
  # só as bibliotecas do avahi (o NDI precisa delas para carregar); o avahi-daemon não é
  # instalado/ligado para não mexer na rede de áudio (Dante)
  dpkg -s libavahi-client3 >/dev/null 2>&1 || NEED+=(libavahi-client3)
  dpkg -s libavahi-common3 >/dev/null 2>&1 || NEED+=(libavahi-common3)
fi
if [[ ${#NEED[@]} -gt 0 ]]; then apt-get update -qq && apt-get install -y -qq "${NEED[@]}"; else echo "Nada a instalar."; fi

passo "Usuário e pastas"
id -u $APP >/dev/null 2>&1 || useradd --system --home $SRV --shell /usr/sbin/nologin $APP
mkdir -p $OPT $SRV $ETC
chown $APP:$APP $SRV

passo "Copiando o programa para $OPT"
for f in servidor_web.py requirements-servidor.txt LEIA-ME.md SERVIDOR.md; do
  [[ -f "$SRC/$f" ]] && install -m 644 "$SRC/$f" "$OPT/$f"
done
rm -rf "$OPT/ptz.novo" && cp -r "$SRC/ptz" "$OPT/ptz.novo"
find "$OPT/ptz.novo" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$OPT/ptz" && mv "$OPT/ptz.novo" "$OPT/ptz"
chown -R root:root "$OPT/ptz" "$OPT"/*.py

passo "Ambiente Python ($OPT/venv)"
[[ -x $OPT/venv/bin/python ]] || python3 -m venv $OPT/venv
$OPT/venv/bin/python -m pip install -q --upgrade pip
$OPT/venv/bin/python -m pip install -q -r $OPT/requirements-servidor.txt
$OPT/venv/bin/python -c "import cv2, numpy, aiohttp; print('OpenCV', cv2.__version__, '| numpy', numpy.__version__, '| aiohttp', aiohttp.__version__)"

if [[ $SEM_NDI -eq 0 && ! -e $OPT/ndi/libndi.so.6 ]]; then
  passo "NDI SDK para Linux (vídeo com metade do atraso do RTSP)"
  TMP=$(mktemp -d)
  if curl -fL --retry 3 --connect-timeout 20 -o "$TMP/ndi.tar.gz" "$NDI_URL"; then
    tar -xzf "$TMP/ndi.tar.gz" -C "$TMP"
    INST=$(find "$TMP" -maxdepth 2 -name 'Install_NDI_SDK_v*_Linux.sh' | head -1)
    if [[ -z "$INST" ]]; then
      echo "ERRO: o arquivo baixado do NDI não tem o instalador esperado:"; ls -la "$TMP"
    else
      LINHA=$(awk '/^__NDI_ARCHIVE_BEGIN__/ { print NR+1; exit 0; }' "$INST")
      tail -n+"$LINHA" "$INST" | tar -xz -C "$TMP"
      if [[ $ACEITO_NDI -eq 0 ]]; then
        echo "O NDI é da Vizrt/NDI e tem licença própria (gratuita para uso como este)."
        echo "Licença: https://ndi.video/sdk-license/"
        read -r -p "Você aceita a licença do NDI SDK? [s/N] " R </dev/tty || R=""
        [[ "$R" =~ ^[sSyY] ]] || { echo "NDI não instalado (licença não aceita). O vídeo vai usar RTSP."; SEM_NDI=1; }
      fi
      if [[ $SEM_NDI -eq 0 ]]; then
        LIBDIR=$(find "$TMP" -path '*x86_64-linux-gnu*' -name 'libndi.so*' -printf '%h\n' | head -1)
        if [[ -z "$LIBDIR" ]]; then
          echo "ERRO: não achei a libndi.so dentro do NDI SDK. Conteúdo:"; find "$TMP" -name 'libndi*'
        else
          mkdir -p $OPT/ndi
          cp -a "$LIBDIR"/libndi.so* $OPT/ndi/
          [[ -e $OPT/ndi/libndi.so.6 ]] || ln -sf "$(ls $OPT/ndi/libndi.so.6.* 2>/dev/null | head -1)" $OPT/ndi/libndi.so.6
          echo "NDI instalado em $OPT/ndi: $(ls $OPT/ndi | tr '\n' ' ')"
        fi
      fi
    fi
  else
    echo "AVISO: não consegui baixar o NDI SDK de $NDI_URL."
    echo "O vídeo vai usar RTSP (mais atraso). Rode o instalador de novo depois para tentar outra vez."
  fi
  rm -rf "$TMP"
fi
if [[ -e $OPT/ndi/libndi.so.6 ]]; then
  if NDI_LIB_PATH=$OPT/ndi/libndi.so.6 $OPT/venv/bin/python - <<'PY'
import sys; sys.path.insert(0, "/opt/ptz-studio")
from ptz.ndi import NDILib, pick_camera_source
lib = NDILib.get()
print("NDI carregou:", lib.path)
nomes = lib.find_sources(5.0, extra_ips="192.168.10.88")
print("Fontes NDI vistas:", nomes or "nenhuma")
print("Câmera no NDI:", pick_camera_source(nomes, "192.168.10.88") or "NÃO ENCONTRADA")
import os; os._exit(0)
PY
  then :; else
    echo "AVISO: o NDI não carregou. Falta alguma biblioteca? Veja: ldd $OPT/ndi/libndi.so.6 | grep 'not found'"
  fi
elif [[ $SEM_NDI -eq 0 ]]; then
  echo "AVISO: NDI não instalado; o vídeo vai usar RTSP."
fi

passo "Configuração ($ETC/$APP.env)"
cat > $ETC/$APP.env <<CFG
# PTZ Studio versão web. Depois de mudar: sudo systemctl restart $APP
PTZ_WEB_PORT=$PORTA
NDI_LIB_PATH=$OPT/ndi/libndi.so.6
CFG
chown root:$APP $ETC/$APP.env
chmod 640 $ETC/$APP.env

if [[ -n "$IMPORTAR" ]]; then
  passo "Importando dados de $IMPORTAR"
  for f in config.json calibracao.json campo_de_visao.json presets.json presets_imagem.json controle.json atraso.json; do
    if [[ -f "$IMPORTAR/$f" ]]; then
      [[ -f "$SRV/$f" ]] && cp -a "$SRV/$f" "$SRV/$f.antes-da-importacao"
      install -o $APP -g $APP -m 644 "$IMPORTAR/$f" "$SRV/$f"; echo "  $f"
    fi
  done
  if [[ -d "$IMPORTAR/modelos" ]]; then cp -r "$IMPORTAR/modelos" "$SRV/" && chown -R $APP:$APP "$SRV/modelos"; echo "  modelos/"; fi
fi

passo "Serviço systemd"
install -m 644 "$SRC/servidor/$APP.service" /etc/systemd/system/$APP.service
systemctl daemon-reload
systemctl enable $APP >/dev/null 2>&1
systemctl restart $APP
sleep 3
if systemctl is-active --quiet $APP; then
  echo
  echo "PTZ Studio rodando. Abra no navegador:"
  echo "   http://10.8.0.15:$PORTA      (pela VPN)"
  echo "   http://192.168.10.207:$PORTA (na rede da igreja)"
  echo "Registro: journalctl -u $APP -f"
else
  echo "O serviço não subiu. Veja o erro com: journalctl -u $APP -n 50"; exit 1
fi
