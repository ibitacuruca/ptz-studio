; Instalador do PTZ Studio (Inno Setup 6).
; Gerado automaticamente pelo GitHub Actions (.github/workflows/instalador.yml).
; Para gerar à mão no Windows: rode instalador\gerar_instalador.bat.

#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif
#define MyAppName "PTZ Studio"
#define MyAppExe "PTZ Studio.exe"

[Setup]
AppId={{6E0E3C1B-2F7A-4C55-9F2E-5B7C1D2A9E41}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher=Equipe de mídia
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\saida
OutputBaseFilename=PTZ-Studio-Instalador-{#MyAppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; instala só para o usuário atual (não pede senha de administrador).
; Quem for administrador pode escolher "para todos os usuários" na primeira tela.
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
UninstallDisplayIcon={app}\{#MyAppExe}
CloseApplications=yes

[Languages]
Name: "pt"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "desktopicon"; Description: "Criar atalho na Área de Trabalho"; GroupDescription: "Atalhos:"

[Dirs]
Name: "{localappdata}\PTZ Studio\dados"

[Files]
Source: "..\dist\PTZ Studio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LEIA-ME.md"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"
Name: "{group}\Manual (LEIA-ME)"; Filename: "{app}\LEIA-ME.md"
Name: "{group}\Pasta de dados (presets e calibrações)"; Filename: "{localappdata}\PTZ Studio\dados"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExe}"; Tasks: desktopicon

[Run]
; (só na instalação como administrador) libera o programa no firewall (redes privadas/domínio): sem isso as respostas da câmera não chegam
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PTZ Studio"""; Flags: runhidden waituntilterminated; Check: IsAdminInstallMode
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""PTZ Studio"" dir=in action=allow program=""{app}\{#MyAppExe}"" enable=yes profile=private,domain"; Flags: runhidden waituntilterminated; Check: IsAdminInstallMode
Filename: "{app}\{#MyAppExe}"; Description: "Abrir o PTZ Studio agora"; Flags: nowait postinstall skipifsilent
; atualização pelo botão "Atualizar…" (modo automático): reabre o programa sozinho
Filename: "{app}\{#MyAppExe}"; Flags: nowait; Check: WizardSilent

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""PTZ Studio"""; Flags: runhidden; RunOnceId: "fw"; Check: IsAdminInstallMode

[Code]
function NdiInstalado(): Boolean;
var
  d: String;
begin
  d := GetEnv('NDI_RUNTIME_DIR_V6');
  Result := ((d <> '') and FileExists(AddBackslash(d) + 'Processing.NDI.Lib.x64.dll'))
    or FileExists(ExpandConstant('{commonpf64}\NDI\NDI 6 Runtime\v6\Processing.NDI.Lib.x64.dll'))
    or FileExists(ExpandConstant('{commonpf64}\NDI\NDI 6 Tools\Runtime\Processing.NDI.Lib.x64.dll'))
    or FileExists(ExpandConstant('{commonpf64}\NDI\NDI 5 Runtime\v5\Processing.NDI.Lib.x64.dll'));
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  origem, destino: String;
  rc: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    { Traz as configurações, calibrações e presets da versão antiga (pasta baixada).
      Copia só os arquivos que ainda não existem na versão instalada (não sobrescreve nada). }
    destino := ExpandConstant('{localappdata}\PTZ Studio\dados');
    origem := ExpandConstant('{%USERPROFILE}\Downloads\ptz-studio\ptz-studio\dados');
    if DirExists(origem) then
    begin
      Exec(ExpandConstant('{sys}\robocopy.exe'), '"' + origem + '" "' + destino + '" /E /XC /XN /XO /R:1 /W:1 /NJH /NJS /NP',
           '', SW_HIDE, ewWaitUntilTerminated, rc);
    end;
    if not NdiInstalado() then
      MsgBox('O NDI não foi encontrado neste computador.' + #13#10 + #13#10 +
             'O PTZ Studio funciona sem ele (usa o vídeo RTSP, com mais atraso), mas para o ' +
             'preview com menos atraso instale o "NDI Tools" (gratuito) em https://ndi.video/tools/',
             mbInformation, MB_OK);
  end;
end;
