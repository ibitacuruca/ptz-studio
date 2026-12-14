# PTZ Studio — fase 1

Controle avançado para a **NEOiD NDI 4K PRO** (Telycam) via **VISCA over IP** (porta 52381).

> **Versão web:** o PTZ Studio também pode rodar no servidor da comunicação e ser aberto no
> navegador de qualquer computador (http://10.8.0.15:8090). Veja o [SERVIDOR.md](SERVIDOR.md).

O que já faz:
- **Presets de movimento gravados:** você move a câmera (pelo controle NEOiD ou pelos botões da tela) e o programa grava a trajetória. Depois reproduz igual, inclusive mais lento ou mais rápido (0,25× a 3×).
- **Presets por keyframes:** você posiciona a câmera em vários pontos e escolhe a duração e a curva de cada trecho (suave, acelerar, desacelerar, linear), com pausas opcionais.
- **Reprodução em malha fechada:** o programa lê a posição da câmera 25 vezes por segundo e corrige a velocidade em tempo real. Ele alterna entre degraus de velocidade vizinhos para conseguir movimentos lentos mais lisos.
- **Calibração de velocidades:** mede como a sua câmera responde a cada nível de velocidade.
- Atalhos **F1–F12** para os presets, **Esc** para parar tudo.
- **Simulador** embutido para treinar e testar sem a câmera.

## Instalação (Windows) — jeito fácil

1. Baixe o arquivo **`PTZ-Studio-Instalador-....exe`** na página *Releases* do repositório no GitHub.
2. Dê dois cliques e siga as telas (Avançar, Avançar, Instalar). Não precisa instalar o Python
   nem ser administrador do PC.
   - Se o antivírus (Avast etc.) disser "arquivo suspeito", é porque o instalador é novo e não tem
     assinatura digital paga. Espere a análise terminar; se ele bloquear, escolha "Abrir mesmo assim".
   - O Windows pode mostrar "O Windows protegeu o computador": clique em **Mais informações** e
     depois em **Executar assim mesmo**.
3. O instalador já:
   - cria o atalho **PTZ Studio** na Área de Trabalho e no menu Iniciar;
   - se instalado como administrador, libera o programa no firewall do Windows. Instalado sem
     administrador, o Windows pode perguntar sobre o firewall na primeira vez: permita em redes privadas;
   - traz as configurações, calibrações e presets da versão antiga, se ela estiver em
     `Downloads\ptz-studio\ptz-studio\dados` (só os arquivos que faltam; não sobrescreve nada);
   - avisa se falta o **NDI Tools** (gratuito, em <https://ndi.video/tools/>), necessário para o
     preview com menos atraso.

Na versão instalada, os dados (presets, calibrações, configurações) ficam em
`%LOCALAPPDATA%\PTZ Studio\dados` (há um atalho "Pasta de dados" no menu Iniciar).
Para atualizar, é só rodar o instalador novo por cima: os dados são mantidos.

## Instalação pelo código-fonte (para quem mexe no programa)

1. Instale o Python 3.11 ou mais novo em <https://www.python.org/downloads/>.
   Na primeira tela do instalador, marque **"Add python.exe to PATH"**.
2. Abra um terminal na pasta e rode `python -m pip install -r requirements.txt`.
3. Dê dois cliques em **`iniciar.bat`**. Os dados ficam na pasta `dados` ao lado do programa.
4. Se o Windows perguntar sobre o firewall, **permita o acesso em redes privadas**.

## Primeiro uso

1. O computador precisa estar na mesma rede da câmera (192.168.10.x).
2. *(Opcional)* Teste a comunicação: abra um terminal na pasta e rode
   `python teste_conexao.py 192.168.10.88`. A câmera deve mexer um pouquinho e voltar.
3. No programa, confira o IP (`192.168.10.88`) e a porta (`52381`) e clique em **Conectar**.
   A posição aparece no canto superior direito.
4. Clique em **Calibrar velocidades…** uma vez, **fora do culto/transmissão**. A câmera vai girar
   e dar zoom por 1 a 2 minutos. O resultado fica salvo em `dados\calibracao.json`.

## Criando presets de movimento

**Gravando:**
1. Posicione a câmera no ponto de partida.
2. Clique em **● Gravar movimento**.
3. Faça o movimento com o joystick do controle NEOiD.
4. Clique em **■ Parar gravação** e dê um nome ao preset.

O campo *suavização* tira os tremidos do joystick. 0,25 s é um bom começo; aumente se o movimento estiver nervoso.

**Por keyframes:**
1. Posicione a câmera no ponto inicial e clique em **+ Adicionar posição atual**.
2. Para cada ponto seguinte: ajuste **Duração** (tempo para chegar a esse ponto), **Curva** e **Pausa**, posicione a câmera e clique em adicionar.
3. Use **▶ Testar** e depois **Salvar como preset**.

Dica: a curva "suave" começa e termina com velocidade zero, então parece um operador humano. Use "linear" no meio de movimentos longos com vários pontos.

**Reproduzindo:** dê dois cliques no preset, ou selecione e clique em **▶ Reproduzir**, ou use o atalho F1–F12 (botão **Atalho…**).
Antes de começar, a câmera vai sozinha até o ponto inicial do movimento.

## Rastreio automático

Fica no painel ao lado do preview. Na primeira vez, o programa baixa o modelo de detecção de pessoas (36 MB, do repositório oficial do OpenCV).

- **▶ Seguir pessoa:** liga o rastreio. Se ninguém estiver travado, ele escolhe a pessoa maior e mais central.
- **Clique numa pessoa no preview:** trava nela. O programa guarda a posição e a cor da roupa, para não pular para quem passar na frente.
- **Clique num ponto vazio:** a câmera aponta para lá.
- **Enquadramento:** define a altura da cabeça na tela (corpo inteiro, americano, meio corpo, close).
- **Zoom automático:** mantém a pessoa no tamanho do enquadramento escolhido.
- **Zona morta:** quanto a pessoa pode se mexer sem a câmera acompanhar. Aumente se a câmera estiver "nervosa".
- **Resposta:** quão rápido a câmera corrige.
- **Atraso do vídeo:** medido automaticamente na calibração (na NEOiD da igreja deu cerca de 0,6 s).

Mexer no controle manual, tocar um preset ou apertar Esc pausa o rastreio.

**Antes de usar, rode uma vez "Calibrar campo de visão…"** com o palco vazio e parado. Ela mede quanto a imagem anda em cada nível de zoom e o atraso do vídeo. Sem isso, a câmera erra o tamanho das correções. Leva de 2 a 3 minutos.

## Ajustes de imagem

Botão **Ajustes de imagem…**, no controle manual. As mudanças valem na hora, inclusive no vídeo que vai para o OBS pelo cabo.

- **Exposição:** modo (automático, manual, prioridade de obturador, prioridade de íris, brilho), obturador, íris, ganho, brilho e contraluz. Só os ajustes que o modo escolhido usa ficam ativos. Em Manual, por exemplo: obturador, íris e ganho.
- **Balanço de branco:** automático, interno (3200 K), externo (5600 K), um toque, automático contínuo ou manual. O botão "Ajustar o branco agora" calibra com o que a câmera está vendo: aponte para algo branco antes. Em Manual, dá para ajustar o ganho de vermelho e de azul.
- **Imagem:** nitidez, saturação e redução de ruído.
- **Presets de imagem:** "Salvar ajustes atuais…" guarda tudo com um nome (por exemplo: Culto noite, Batismo, Luz do dia). Dois cliques, ou ▶ Aplicar, aplicam o preset. Os presets ficam em `dados\presets_imagem.json`.

O programa lê cada ajuste da câmera ao abrir a janela. O que a câmera não suportar aparece como "não suportado". Na NEOiD da igreja, só a compensação de exposição não existe.

## Controle de videogame USB

Conecte o controle a qualquer momento: o programa procura sozinho e mostra o nome dele no controle manual. Funciona com controles de Xbox (XInput) e com controles USB genéricos, sem instalar nada.

- **Direcional esquerdo:** pan e tilt, com velocidade proporcional. Pouco movimento deixa a câmera bem lenta e precisa.
- **Zoom:** direcional direito, gatilhos (Xbox) ou os botões configurados para Zoom + e Zoom −.
- **Botões:** seguir pessoa (liga/desliga), parar tudo, gravar movimento, foco, home e presets 1 a 4 (os quatro primeiros da lista).
- Mexer no direcional pausa o rastreio e interrompe um preset em andamento.

**Configurar controle…** abre um assistente que pede "empurre…" e "aperte o botão para…" e aprende o seu controle. Use **Pular** para manter um item como está. A configuração fica salva em `dados\controle.json`.

## Observações

- O controle NEOiD e o programa podem comandar a câmera ao mesmo tempo. Se mexer no joystick durante um preset, os dois vão brigar: aperte **Esc** antes.
- Os números de posição são as unidades internas da câmera, não graus.
- Os dados ficam na pasta `dados\` (presets, calibração, configuração). Copie essa pasta para fazer backup.
- Se um movimento pedir mais velocidade do que a câmera alcança, o registro mostra um aviso.

## Próximas fases

3. Integração com o **OBS** (disparar presets ao trocar de cena, via obs-websocket) e com os botões do **controle NEOiD**.
4. Uso do **FreeD** da câmera para ler a posição com mais frequência e menos atraso.

## Estrutura

```
app.py              interface
teste_conexao.py    teste rápido por linha de comando
ptz/visca.py        protocolo Sony VISCA over IP
ptz/camera.py       leitura contínua de posição e comandos
ptz/calibration.py  calibração e mapeamento de velocidades
ptz/motion.py       trajetórias, keyframes, gravador e player
ptz/sim_camera.py   câmera simulada
```

## Vídeo da câmera (NDI e RTSP)

- No campo **Vídeo**, use **Automático**: ele tenta o NDI (cerca de 0,3 s de atraso) e, se não
  encontrar, usa o RTSP (cerca de 0,6 s). No Automático, se o NDI aparecer depois, o programa volta
  sozinho para ele (confere a cada 30 s).
- O NDI precisa do **NDI Tools** instalado no PC.
- Na câmera, o codificador do stream principal deve ficar em **H264 Perfil Base (Baseline)**.
  Com "Alto Perfil" o preview NDI trava.
- **Buffer ms**: um pequeno atraso extra só no preview, para ele ficar liso. Com **auto** marcado
  (padrão), o programa mede os trancos do NDI e escolhe o tamanho sozinho (esta câmera entrega o
  vídeo aos trancos, com pausas de cerca de 0,3 s, então o buffer fica perto de 350 ms).
  Desmarque "auto" para escolher à mão (0 = desligado). O rastreio não usa esse buffer.
- O preview mostra até 30 quadros por segundo, para sobrar processador para o NDI e o rastreio.
- O PTZ Studio não abre duas vezes: se já estiver aberto, ele avisa.

## Segurança

- Se a câmera parar de informar a posição (rede caiu, câmera reiniciou), o preset e o rastreio
  **param a câmera** na hora. O preset espera até 3 s pela volta da posição; depois disso, é
  interrompido e o motivo aparece no registro.
