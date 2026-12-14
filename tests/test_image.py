import sys, os, threading, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.image import ImageControl, BY_KEY
# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port, mode="udp"); assert cam.connect()
ic = ImageControl(cam.visca)
vals = ic.read_all()
print("suportados:", [k for k, v in ic.supported.items() if v])
print("não suportados:", [k for k, v in ic.supported.items() if not v])
print("valores:", vals)
assert not ic.enabled("shutter")
ic.set("ae_mode", 0x03); ic.set("shutter", 9); ic.set("gain", 4); ic.set("backlight", 1); ic.set("wb_mode", 5); ic.set("rgain", 200)
assert ic.enabled("shutter") and ic.enabled("rgain")
snap = ic.snapshot()
ic2 = ImageControl(cam.visca); back = ic2.read_all()
assert back["shutter"] == 9 and back["gain"] == 4 and back["backlight"] == 1 and back["rgain"] == 200, back
ic.set("ae_mode", 0); ic.set("wb_mode", 0); ic.set("rgain", 128)
done, failed = ic.apply(snap)
ic3 = ImageControl(cam.visca); back = ic3.read_all()
assert back["ae_mode"] == 3 and back["wb_mode"] == 5 and back["rgain"] == 200
# leitura de posição continua certa com o poller rodando junto (respostas do mesmo tamanho)
time.sleep(0.5); ok = 0
for i in range(30):
    if ic.read(BY_KEY["rgain"]) == 200: ok += 1
print("preset aplicado:", done, "falhas:", failed, "| leituras corretas com o poller rodando:", ok, "/ 30")
cam.close(); sim.stop()
