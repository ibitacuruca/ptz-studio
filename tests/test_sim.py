import sys, os, time, threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptz.sim_camera import SimCamera, pan_speed_ups
from ptz.camera import Camera
from ptz.calibration import run_calibration
from ptz.motion import Keyframe, keyframes_to_trajectory, Player, Recorder

# porta 0 = qualquer livre (no Windows do GitHub algumas portas fixas são reservadas)
sim = SimCamera(port=0); threading.Thread(target=sim.serve, daemon=True).start()
cam = Camera("127.0.0.1", sim.port); assert cam.connect()
t=time.time()
cal = run_calibration(cam, progress=lambda f,m: None)
print("calibração %.1fs" % (time.time()-t))
for lv in (1,4,10,24): print(" pan", lv, round(cal.pan.speed(lv),1), "real", round(pan_speed_ups(lv),1))
print(" zoom", {k: round(v) for k,v in cal.zoom.speeds.items()})

kfs=[Keyframe(-800,100,0), Keyframe(400,300,6000,duration=4), Keyframe(500,320,9000,duration=6,easing="linear"), Keyframe(-200,0,2000,duration=3)]
traj=keyframes_to_trajectory(kfs)
pl=Player(cam, cal)
print("keyframes:", {k:round(v,1) for k,v in pl.play(traj).items()})

# gravação: simula um operador usando o joystick
rec=Recorder(cam); cam.goto_and_wait(0,0,0); rec.start()
time.sleep(0.5)
for lv in (3,5,8,8,5,3): cam.drive(1,0,lv,1); time.sleep(0.3)
cam.drive(1,1,6,4); cam.zoom(1,2); time.sleep(1.0); cam.stop_all(); time.sleep(0.6)
tr=rec.stop()
print("gravado: %.2fs, %d amostras, fim=%s" % (tr.duration, len(tr.t), [round(x) for x in tr.end()]))
print("reprodução:", {k:round(v,1) for k,v in pl.play(tr).items()})
print("reprodução 0.5x:", {k:round(v,1) for k,v in pl.play(tr, speed=0.5).items()})
time.sleep(1); print("posição final", cam.get_state())
cam.close(); sim.stop()
