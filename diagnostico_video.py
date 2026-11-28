"""Descobre o endereço RTSP da câmera (ONVIF + testes RTSP). Resultado em diagnostico_video.txt"""
import re
import socket
import sys
import urllib.request

host = sys.argv[1] if len(sys.argv) > 1 else "192.168.10.88"
onvif_port = int(sys.argv[2]) if len(sys.argv) > 2 else 8000


def rtsp_describe(url):
    m = re.match(r"rtsp://([^/:]+)(?::(\d+))?", url)
    h, p = m.group(1), int(m.group(2) or 554)
    s = socket.create_connection((h, p), timeout=3)
    s.sendall(f"DESCRIBE {url} RTSP/1.0\r\nCSeq: 2\r\nAccept: application/sdp\r\nUser-Agent: ptz-studio\r\n\r\n".encode())
    s.settimeout(3)
    data = b""
    try:
        while b"\r\n\r\n" not in data:
            chunk = s.recv(4096)
            if not chunk:
                break
            data += chunk
    finally:
        s.close()
    head = data.decode(errors="replace").split("\r\n")
    return head[0] if head else "(vazio)", "\n      ".join(l for l in head[1:] if l.lower().startswith(("www-authenticate", "content-base")))


def soap(url, body):
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
           f'<s:Body>{body}</s:Body></s:Envelope>')
    req = urllib.request.Request(url, data=env.encode(), headers={"Content-Type": "application/soap+xml; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=4) as r:
            return r.status, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


print("=== ONVIF ===")
media_url = f"http://{host}:{onvif_port}/onvif/media_service"
try:
    st, txt = soap(f"http://{host}:{onvif_port}/onvif/device_service",
                   '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl"><Category>All</Category></GetCapabilities>')
    print("GetCapabilities:", st)
    m = re.search(r"<[^>]*Media>.*?<[^>]*XAddr>([^<]+)<", txt, re.S)
    if m:
        media_url = m.group(1)
        print("  media service:", media_url)
    st, txt = soap(media_url, '<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>')
    print("GetProfiles:", st)
    tokens = re.findall(r'Profiles[^>]*token="([^"]+)"', txt)
    print("  perfis:", tokens or txt[:300])
    for tk in tokens:
        st, txt = soap(media_url,
                       '<GetStreamUri xmlns="http://www.onvif.org/ver10/media/wsdl"><StreamSetup>'
                       '<Stream xmlns="http://www.onvif.org/ver10/schema">RTP-Unicast</Stream>'
                       '<Transport xmlns="http://www.onvif.org/ver10/schema"><Protocol>RTSP</Protocol></Transport>'
                       f'</StreamSetup><ProfileToken>{tk}</ProfileToken></GetStreamUri>')
        uri = re.search(r"<[^>]*Uri>([^<]+)<", txt)
        print(f"  STREAM {tk}: {uri.group(1) if uri else ('HTTP ' + str(st) + ' ' + txt[:200])}")
except Exception as e:
    print("ONVIF falhou:", e)

print("\n=== RTSP (porta 554) ===")
paths = ["/1", "/2", "/3", "/live/av0", "/live/av1", "/live", "/live/main", "/live/sub", "/stream1", "/stream2",
         "/ch1/main", "/ch1/sub", "/h264", "/h265", "/0", "/11", "/12", "/main", "/sub", "/video1", "/media/video1",
         "/cam/realmonitor", "/Streaming/Channels/101", "/onvif1", "/live/ch00_0", "/av0_0", "/"]
for p in paths:
    url = f"rtsp://{host}:554{p}"
    try:
        status, extra = rtsp_describe(url)
        print(f"{url:42s} -> {status}" + (f"\n      {extra}" if extra else ""))
    except Exception as e:
        print(f"{url:42s} -> erro: {e}")
