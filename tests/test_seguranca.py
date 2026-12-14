"""Segurança: se a câmera parar de informar a posição no meio de um preset, o programa
precisa PARAR a câmera (e não continuar girando às cegas)."""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.calibration import run_calibration
from ptz.motion import Keyframe, keyframes_to_trajectory, Player

# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port); assert cam.connect()
cal = run_calibration(cam, progress=lambda f, m: None)
traj = keyframes_to_trajectory([Keyframe(-800, 0, 0), Keyframe(800, 0, 0, duration=8, easing="linear")])
pl = Player(cam, cal)
res = {}
pl.play_async(traj, on_done=lambda r: res.update(r))
time.sleep(3.0)
moving_before = abs(sim.cmd_pan) > 0
sim.mute_inquiries = True                 # a câmera "some" no meio do movimento
t_mute = time.monotonic()
while time.monotonic() - t_mute < 3.0 and not (sim.cmd_pan == 0 and sim.cmd_tilt == 0):
    time.sleep(0.02)
stopped = sim.cmd_pan == 0 and sim.cmd_tilt == 0
print("tempo até parar: %.2f s" % (time.monotonic() - t_mute))
while time.monotonic() - t_mute < 8.0 and "erro" not in res:   # o preset deve ser interrompido
    time.sleep(0.05)
print("movendo antes da falha:", moving_before)
print("câmera parada depois da falha:", stopped)
print("resultado do preset:", res)
ok = moving_before and stopped and "erro" in res
print("OK" if ok else "FALHOU", flush=True)
sim.stop(); os._exit(0 if ok else 1)
