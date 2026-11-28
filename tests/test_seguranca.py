"""Segurança: se a câmera parar de informar a posição no meio de um preset, o programa
precisa PARAR a câmera (e não continuar girando às cegas)."""
import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptz.sim_camera import SimCamera
from ptz.camera import Camera
from ptz.calibration import run_calibration
from ptz.motion import Keyframe, keyframes_to_trajectory, Player

sim = SimCamera(port=52397); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", 52397); assert cam.connect()
cal = run_calibration(cam, progress=lambda f, m: None)
traj = keyframes_to_trajectory([Keyframe(-800, 0, 0), Keyframe(800, 0, 0, duration=8, easing="linear")])
pl = Player(cam, cal)
res = {}
pl.play_async(traj, on_done=lambda r: res.update(r))
time.sleep(3.0)
moving_before = abs(sim.cmd_pan) > 0
sim.mute_inquiries = True                 # a câmera "some" no meio do movimento
time.sleep(1.5)
stopped = sim.cmd_pan == 0 and sim.cmd_tilt == 0
time.sleep(4.0)                            # passa do limite: o preset deve ser interrompido
print("movendo antes da falha:", moving_before)
print("câmera parada depois da falha:", stopped)
print("resultado do preset:", res)
ok = moving_before and stopped and "erro" in res
print("OK" if ok else "FALHOU")
sim.stop(); os._exit(0 if ok else 1)
