# -*- coding: utf-8 -*-
"""로지에듀 CCTV 중계 프로그램 (2026-12-19)

학원 PC에 켜 두면, CCTV(타포 C200 등 RTSP 카메라) 영상을 관리자 화면 '📷 교실 보기'로 보낸다.

- 누군가 교실 보기 창을 열어 둔 동안에만 1초에 한 장쯤 사진을 보낸다. 서버는 마지막 한 장만 메모리에 두고 저장하지 않는다.
- 소리는 보내지 않는다.
- 확대: 고화질(1080p)로 받은 것에서 볼 자리만 잘라 보낸다.
- 방향 돌리기: 교실 보기의 ◀ ▲ ▼ ▶ 를 누르면 ONVIF로 카메라를 돌린다(타포 C200 등).
- CCTV 계정 · 비밀번호 · 카메라 주소는 이 PC의 'cctv_설정.txt'에만 둔다. 서버로 보내지 않는다.
"""
import base64
import datetime
import getpass
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONF = os.path.join(HERE, "cctv_설정.txt")
SERVER = "https://korean-ai-tutor.onrender.com"
UNWATCHED_CLOSE = 30          # 아무도 안 본 지 이만큼 지나면 카메라 연결을 끊는다(초)


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ── 설정 ──────────────────────────────────────────
KEYS = {"연결키": "key", "카메라주소": "ip", "카메라계정": "user", "카메라비밀번호": "pw",
        "영상주소": "url", "서버": "server", "방향포트": "onvif_port"}


def load_conf():
    c = {}
    if os.path.exists(CONF):
        with open(CONF, encoding="utf-8-sig") as f:
            for line in f:
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    if k.strip() in KEYS:
                        c[KEYS[k.strip()]] = v.strip()
    return c


def save_conf(c):
    rev = {v: k for k, v in KEYS.items()}
    lines = ["# 로지에듀 CCTV 중계 설정 — 이 파일은 학원 PC에만 두세요(비밀번호가 들어 있어요).",
             "# 영상주소를 적으면 카메라주소 · 계정 대신 그 주소로 영상을 받아요(다른 카메라용)."]
    for k in ("key", "ip", "user", "pw", "url", "server", "onvif_port"):
        if c.get(k):
            lines.append(f"{rev[k]}={c[k]}")
    with open(CONF, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def ask_conf(c):
    print()
    print("  처음 한 번만 설정해요. (나중에 바꾸려면 cctv_설정.txt 를 지우고 다시 켜세요)")
    print()
    while not c.get("key", "").startswith("lgcc_"):
        c["key"] = input("  1) 관리자 화면에서 만든 CCTV 연결 키 (lgcc_ 로 시작): ").strip()
    if not c.get("url"):
        while not c.get("ip"):
            c["ip"] = input("  2) 카메라 IP 주소 (타포 앱 > 카메라 설정 > 기기 정보, 예: 192.168.0.23): ").strip()
        while not c.get("user"):
            c["user"] = input("  3) 타포 앱에서 만든 '카메라 계정' 아이디: ").strip()
        while not c.get("pw"):
            c["pw"] = getpass.getpass("  4) 카메라 계정 비밀번호 (입력해도 화면에 안 보여요): ").strip()
    save_conf(c)
    print()
    print("  설정을 cctv_설정.txt 에 저장했어요.")
    print()


def rtsp_url(c):
    if c.get("url"):
        return c["url"]
    u, p = urllib.parse.quote(c["user"], safe=""), urllib.parse.quote(c["pw"], safe="")
    return f"rtsp://{u}:{p}@{c['ip']}:554/stream1"


# ── 서버 ──────────────────────────────────────────
class Server:
    def __init__(self, base, key):
        self.base, self.key = base.rstrip("/"), key

    def call(self, path, data=None):
        req = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET",
                                     headers={"x-cctv-key": self.key, "Content-Type": "image/jpeg",
                                              "User-Agent": "logyedu-cctv/1"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 401:
                log("⚠️ 연결 키가 맞지 않아요. 관리자 화면에서 새 키를 만들고 cctv_설정.txt 의 연결키를 바꿔 주세요.")
                time.sleep(30)
            else:
                log(f"서버 응답 {e.code}")
        except Exception as e:  # 인터넷 · 서버 잠깐 끊김
            log(f"서버에 연결하지 못했어요 ({type(e).__name__}). 잠시 뒤 다시 해요.")
        return None


# ── 영상 받기(가장 최근 한 장만 들고 있는다) ──────────────
class Camera:
    def __init__(self, url):
        self.url, self.frame, self.at = url, None, 0.0
        self.run = False
        self.gen = 0

    def start(self):
        if self.run:
            return
        self.run = True
        self.gen += 1
        threading.Thread(target=self._loop, args=(self.gen,), daemon=True).start()

    def stop(self):
        self.run = False
        self.frame = None

    def _on(self, gen):
        return self.run and gen == self.gen

    def _loop(self, gen):
        import cv2
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
        while self._on(gen):
            cap = cv2.VideoCapture(self.url, cv2.CAP_FFMPEG)
            if not cap.isOpened():
                log("⚠️ 카메라 영상을 열지 못했어요. IP 주소 · 카메라 계정을 확인해 주세요. 5초 뒤 다시 해요.")
                time.sleep(5)
                continue
            log("카메라 영상 받는 중")
            fails = 0
            while self._on(gen):
                ok, f = cap.read()
                if not ok:
                    fails += 1
                    if fails > 20:
                        break
                    time.sleep(0.1)
                    continue
                fails = 0
                self.frame, self.at = f, time.time()
            cap.release()
            if self._on(gen):
                log("카메라 영상이 끊겼어요. 다시 연결해요.")
                time.sleep(2)
        if gen == self.gen:
            log("아무도 안 봐서 카메라 연결을 쉬어요")


def make_jpeg(frame, ctl):
    """확대: 볼 자리만 잘라서 보낸다. 크게 볼 때는 1280, 아니면 960 폭."""
    import cv2
    h, w = frame.shape[:2]
    z = min(6.0, max(1.0, float(ctl.get("zoom") or 1)))
    cw, ch = w / z, h / z
    cx, cy = float(ctl.get("x", .5)) * w, float(ctl.get("y", .5)) * h
    x0 = int(min(w - cw, max(0, cx - cw / 2)))
    y0 = int(min(h - ch, max(0, cy - ch / 2)))
    crop = frame[y0:y0 + int(ch), x0:x0 + int(cw)]
    ow = 1280 if ctl.get("big") else 960
    oh = int(round(crop.shape[0] * ow / crop.shape[1]))
    out = cv2.resize(crop, (ow, oh), interpolation=cv2.INTER_AREA if crop.shape[1] > ow else cv2.INTER_CUBIC)
    for q in (70, 55, 40):
        ok, buf = cv2.imencode(".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), q])
        if ok and len(buf) < 380_000:
            return buf.tobytes()
    return None


# ── 방향 돌리기(ONVIF) ─────────────────────────────
class Ptz:
    PTZ_NS = "http://www.onvif.org/ver20/ptz/wsdl"
    TT = "http://www.onvif.org/ver10/schema"

    def __init__(self, ip, port, user, pw):
        self.url = f"http://{ip}:{port}/onvif/service"
        self.user, self.pw, self.token = user, pw, ""

    def _header(self):
        nonce = os.urandom(16)
        created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + self.pw.encode()).digest()).decode()
        return ('<s:Header><Security s:mustUnderstand="1" '
                'xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
                f'<UsernameToken><Username>{self._esc(self.user)}</Username>'
                '<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">'
                f'{digest}</Password>'
                '<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">'
                f'{base64.b64encode(nonce).decode()}</Nonce>'
                '<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">'
                f'{created}</Created></UsernameToken></Security></s:Header>')

    @staticmethod
    def _esc(v):
        return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    def call(self, body):
        env = ('<?xml version="1.0" encoding="UTF-8"?>'
               '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
               f'{self._header()}<s:Body>{body}</s:Body></s:Envelope>')
        req = urllib.request.Request(self.url, data=env.encode("utf-8"),
                                     headers={"Content-Type": "application/soap+xml; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return "FAULT " + e.read().decode("utf-8", "replace")[:300]
        except Exception as e:
            return f"FAULT {type(e).__name__}"

    def setup(self):
        r = self.call('<GetProfiles xmlns="http://www.onvif.org/ver10/media/wsdl"/>')
        m = re.search(r'<[^>]*Profiles[^>]*\btoken="([^"]+)"', r)
        self.token = m.group(1) if m and not r.startswith("FAULT") else ""
        return bool(self.token)

    def move(self, dx, dy):
        """한 칸 돌리기 — RelativeMove 가 안 되는 카메라는 ContinuousMove 로 잠깐 돌렸다 멈춘다."""
        if not self.token:
            return False
        t = self._esc(self.token)
        r = self.call(f'<RelativeMove xmlns="{self.PTZ_NS}"><ProfileToken>{t}</ProfileToken><Translation>'
                      f'<PanTilt xmlns="{self.TT}" x="{0.1 * dx:.2f}" y="{0.1 * dy:.2f}"/></Translation></RelativeMove>')
        if not r.startswith("FAULT") and "Fault" not in r:
            return True
        r = self.call(f'<ContinuousMove xmlns="{self.PTZ_NS}"><ProfileToken>{t}</ProfileToken><Velocity>'
                      f'<PanTilt xmlns="{self.TT}" x="{0.5 * dx:.2f}" y="{0.5 * dy:.2f}"/></Velocity></ContinuousMove>')
        time.sleep(0.4)
        self.call(f'<Stop xmlns="{self.PTZ_NS}"><ProfileToken>{t}</ProfileToken><PanTilt>true</PanTilt><Zoom>false</Zoom></Stop>')
        return not r.startswith("FAULT") and "Fault" not in r


def handle_move(ctl, mv_n, ptz):
    """교실 보기에서 ◀ ▲ ▼ ▶ 를 누를 때마다(번호가 바뀌면) 한 번 돌린다."""
    mv = ctl.get("mv") or {}
    n = mv.get("n", 0)
    if mv_n is None or n == mv_n:
        return n
    if ptz:
        ok = ptz.move(int(mv.get("dx", 0)), int(mv.get("dy", 0)))
        log("카메라를 돌렸어요" if ok else "⚠️ 카메라를 돌리지 못했어요")
    return n


# ── 본체 ──────────────────────────────────────────
def main():
    c = load_conf()
    if not c.get("key") or not (c.get("url") or (c.get("ip") and c.get("user") and c.get("pw"))):
        ask_conf(c)
    try:
        import cv2  # noqa: F401
    except ImportError:
        log("영상 부품(opencv)이 없어요. 'CCTV중계_켜기.bat' 으로 켜면 저절로 설치해요.")
        return 1
    srv = Server(c.get("server") or SERVER, c["key"])
    cam = Camera(rtsp_url(c))
    ptz = Ptz(c["ip"], c.get("onvif_port") or "2020", c.get("user", ""), c.get("pw", "")) if c.get("ip") else None
    can_ptz = bool(ptz and ptz.setup())
    log("방향 돌리기 " + ("됨" if can_ptz else "안 됨(카메라가 ONVIF 를 지원하지 않거나 계정이 달라요)"))
    log("서버와 연결하는 중… 관리자 화면 '📷 교실 보기'를 열면 영상을 보내기 시작해요. (끄려면 이 창을 닫으세요)")
    last_watch, mv_n, name = 0.0, None, ""
    while True:
        r = srv.call(f"/api/cctv/ctl?ptz={1 if can_ptz else 0}")
        if not r:
            time.sleep(5)
            continue
        if r.get("name") != name:
            name = r.get("name", "")
            log(f"'{name}' 로 연결됐어요")
        ctl = r.get("cam_ctl") or {}
        watch = bool(r.get("watch"))
        mv_n = handle_move(ctl, mv_n, ptz if can_ptz else None)
        wait_from = None
        while watch:                      # 보는 동안: 1초에 한 장쯤
            last_watch = t0 = time.time()
            cam.start()
            f = cam.frame
            if f is None or t0 - cam.at > 5:
                wait_from = wait_from or t0
                if t0 - wait_from > 15:       # 영상이 안 들어오면 서버에 다시 물어본다
                    break
                time.sleep(0.3)
                continue
            wait_from = None
            jpg = make_jpeg(f, ctl)
            r = srv.call("/api/cctv/cam", jpg) if jpg else None
            if not r:
                break
            watch, ctl = bool(r.get("watch")), r.get("cam_ctl") or ctl
            mv_n = handle_move(ctl, mv_n, ptz if can_ptz else None)
            time.sleep(max(0.2, 0.7 - (time.time() - t0)))
        if cam.run and time.time() - last_watch > UNWATCHED_CLOSE:
            cam.stop()
        time.sleep(2)


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except KeyboardInterrupt:
        pass
