"""
Diagnóstico de comunicação com a câmera (sem interface).

    python teste_conexao.py 192.168.10.88

Mostra os IPs deste PC, testa se a câmera está acessível na rede e tenta todas
as variações de VISCA over IP. Se alguma responder, faz um pequeno movimento.
"""
import socket
import sys
import time

from ptz.visca import ViscaIP, detect

host = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 52381

print("=== IPs deste computador ===")
try:
    ips = sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)})
    print("  " + ", ".join(ips))
    prefix = ".".join(host.split(".")[:3]) + "."
    if not any(ip.startswith(prefix) for ip in ips):
        print(f"  ATENÇÃO: nenhum IP deste PC começa com {prefix} — talvez não esteja na rede da câmera.")
except OSError:
    print("  (não foi possível listar)")

print(f"\n=== Acesso à página da câmera ({host}:80) ===")
try:
    socket.create_connection((host, 80), timeout=2).close()
    print("  OK, a câmera está acessível na rede.")
except OSError as e:
    print(f"  FALHOU ({e}). O PC não está alcançando a câmera.")

print("\n=== Testando variações de VISCA over IP ===")
found = detect(host, port, log=print, timeout=0.7)
if not found:
    print("\nNenhuma variação respondeu.")
    print("Próximos passos: libere o Python no firewall do Windows (redes privadas E públicas)")
    print("e confira na página da câmera se o VISCA sobre IP está ativado. Mande esta tela para o Claude.")
    sys.exit(1)

mode, p = found
print(f"\nFUNCIONOU: {ViscaIP.MODES[mode]}, porta {p}")
v = ViscaIP(host, p, timeout=0.5, mode=mode)
v.reset_sequence()
pan, tilt = v.get_pan_tilt()
print(f"Posição: pan={pan} tilt={tilt} zoom={v.get_zoom()}")
print("Movendo um pouco para a direita e voltando…")
v.pan_tilt_drive(1, 0, 3, 1)
time.sleep(0.6)
v.pan_tilt_stop()
time.sleep(0.3)
print(f"Pan foi de {pan} para {v.get_pan_tilt()[0]}.")
v.pan_tilt_absolute(pan, tilt, 6, 6)
time.sleep(1.5)
print("Posição final:", v.get_pan_tilt())
