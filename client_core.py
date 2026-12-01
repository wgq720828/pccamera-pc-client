# -*- coding: utf-8 -*-
"""PC摄像头客户端 - 服务核心

可扩展服务架构：
  - FeatureServer：HTTP 网关，各功能模块（Feature）注册路由；
  - CameraFeature：「电脑摄像头 → 手机」功能，提供 /shot /video /info；
  - 后续新增功能（如「手机麦克风 → 电脑」「手机摄像头 → 电脑」）时，
    实现新的 Feature 类并调用 register() 接入即可，GUI 自动展示。
  - /features 路由：返回已注册功能列表，供手机端做能力发现。
"""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'config.json')


def load_config():
    """读取用户配置（音频输出设备选择等），损坏时返回空字典"""
    try:
        with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    """写回用户配置"""
    try:
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        return True
    except OSError:
        return False


def lan_ip():
    """获取本机局域网 IP（用于手机端连接地址展示）"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(('8.8.8.8', 80))
        return s.getsockname()[0]
    except OSError:
        return '127.0.0.1'
    finally:
        s.close()


class IpGuard:
    """IP 访问白名单：新设备接入需弹窗确认后才授权（防局域网抢占）。

    - 本机（127.0.0.1 / ::1）始终放行，保证浏览器本地预览可用。
    - HTTP 与音频 TCP 共享同一个 guard，手机只需被授权一次。
    - 通过 set_confirm() 注入确认回调后，新设备接入时回调在 HTTP 工作线程
      被调用（应立即派发 GUI 弹窗，不阻塞），弹窗出结果后调用 resolve()。
      未注入回调时退回旧行为：自动授权首个接入者。
    - 同一时刻只确认一个新 IP；确认期间其他新 IP 直接拒绝（防弹窗风暴）。
    - 被拒 IP 计数留痕且有容量上限（防扫描源撑爆内存）。
    """

    LOCAL_IPS = ('127.0.0.1', '::1', 'localhost')
    MAX_DENIED = 1024        # 被拒 IP 记录条数上限
    CONFIRM_TIMEOUT = 30.0   # 弹窗等待秒数，超时视为拒绝

    def __init__(self, log=print):
        self._lock = threading.Lock()
        self._authorized = None
        self._denied = {}   # ip -> 拒绝次数（容量受限）
        self._log = log
        self._confirm = None        # confirm(ip)，由 GUI 注入，非阻塞
        self._pending_ip = None     # 正在等待弹窗确认的 IP
        self._pending_event = None  # 与 _pending_ip 配对的唤醒事件

    def set_confirm(self, cb):
        """注入新设备确认回调：cb(ip) 在 HTTP 工作线程被调用，应立即派发弹窗"""
        self._confirm = cb

    @property
    def authorized(self):
        with self._lock:
            return self._authorized

    @property
    def pending_ip(self):
        with self._lock:
            return self._pending_ip

    @property
    def denied(self):
        with self._lock:
            return dict(self._denied)

    def is_allowed(self, ip):
        """只查询不改写（用于 CORS 头判断）"""
        if ip in self.LOCAL_IPS:
            return True
        with self._lock:
            return self._authorized == ip

    def allow(self, ip):
        """返回 (是否放行, 是否本次新授权)"""
        if ip in self.LOCAL_IPS:
            return True, False
        with self._lock:
            if self._authorized == ip:
                return True, False
            if self._authorized is not None:
                self._remember_denied(ip)
                return False, False
            if self._pending_ip == ip:
                event = self._pending_event  # 同 IP 并发：一起等确认结果
                initiator = False
            elif self._pending_ip is None:
                event = threading.Event()
                self._pending_ip = ip
                self._pending_event = event
                initiator = True
            else:
                # 其他 IP 确认中：直接拒，避免弹窗风暴
                self._remember_denied(ip)
                return False, False
        if not initiator:
            # 同 IP 的后续请求：等首个请求的弹窗结果
            event.wait(self.CONFIRM_TIMEOUT + 5.0)
            allowed = self._authorized == ip
            return allowed, allowed
        self._log(f'新设备接入：{ip}，等待确认…')
        if self._confirm is None:
            # 未注入回调：保持旧行为，自动授权首个接入者
            with self._lock:
                if self._pending_ip == ip:
                    self._pending_ip = None
                    self._pending_event = None
                if self._authorized is None:
                    self._authorized = ip
            self._log(f'已授权设备：{ip}（首个接入者）。换设备请点"重置授权"')
            return True, True
        try:
            self._confirm(ip)
        except Exception as e:
            self._log(f'确认回调异常：{e}')
            self.resolve(ip, False)
            return False, False
        if not event.wait(self.CONFIRM_TIMEOUT):
            self._log(f'确认超时（{self.CONFIRM_TIMEOUT:.0f}s），已拒绝：{ip}')
            self.resolve(ip, False)
        allowed = self._authorized == ip
        return allowed, allowed

    def resolve(self, ip, allowed):
        """GUI 弹窗出结果后调用（线程安全）"""
        with self._lock:
            if self._pending_ip != ip:
                return
            event = self._pending_event
            self._pending_ip = None
            self._pending_event = None
            if allowed and self._authorized is None:
                self._authorized = ip
                self._log(f'已授权设备：{ip}（弹窗确认）。换设备请点"重置授权"')
            else:
                self._remember_denied(ip)
                self._log(f'已拒绝设备接入：{ip}')
        if event is not None:
            event.set()

    def _remember_denied(self, ip):
        """记录被拒 IP（调用方需已持有 self._lock）；条数超上限时淘汰最早记录"""
        if ip not in self._denied and len(self._denied) >= self.MAX_DENIED:
            self._denied.pop(next(iter(self._denied)))
        self._denied[ip] = self._denied.get(ip, 0) + 1

    def reset(self):
        with self._lock:
            old = self._authorized
            self._authorized = None
            self._denied.clear()
            event = self._pending_event
            self._pending_ip = None
            self._pending_event = None
        if event is not None:
            event.set()  # 唤醒等待线程（结果按拒绝处理）
        self._log(f'授权已重置（原：{old or "无"}），等待新设备接入')


class FeatureServer:
    """HTTP 网关：路由注册表 + 多线程 HTTP 服务（带 IP 白名单）"""

    def __init__(self, port=8800, log=print, guard=None):
        self._routes = {}      # path -> GET handler(BaseHTTPRequestHandler)
        self._post_routes = {} # path -> POST handler(BaseHTTPRequestHandler)
        self._features = {}    # path -> 功能说明
        self._port = port
        self._log = log
        self._httpd = None
        self._client_ips = set()
        self._guard = guard if guard is not None else IpGuard(log=log)

    @property
    def port(self):
        return self._port

    @property
    def running(self):
        return self._httpd is not None

    @property
    def features(self):
        return dict(self._features)

    def register(self, path, description, handler):
        """注册一个 GET 功能路由（幂等，重复注册覆盖旧的）"""
        self._routes[path] = handler
        self._features[path] = description
        self._log(f'功能已注册：{path}（{description}）')

    def register_post(self, path, description, handler):
        """注册一个 POST 功能路由（幂等，重复注册覆盖旧的）"""
        self._post_routes[path] = handler
        self._features[path] = description
        self._log(f'功能已注册：POST {path}（{description}）')

    def start(self, port=None):
        if self.running:
            raise RuntimeError('服务已在运行')
        if port is not None:
            self._port = port
        server = self

        class Handler(BaseHTTPRequestHandler):
            def _cors(self):
                # 只对已授权来源回显 CORS，不再用 '*'（杜绝任意站点跨域读取画面）
                origin = self.headers.get('Origin')
                if origin and server._guard.is_allowed(self.client_address[0]):
                    self.send_header('Access-Control-Allow-Origin', origin)

            def _reply(self, status, ctype, body):
                self.send_response(status)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self._cors()
                self.end_headers()
                self.wfile.write(body)

            def _authorized(self):
                ip = self.client_address[0]
                ok, _ = server._guard.allow(ip)
                if not ok:
                    body = '未授权设备（该服务已绑定另一台手机，请在电脑端重置授权）'.encode('utf-8')
                    self._reply(403, 'text/plain; charset=utf-8', body)
                    return False
                if ip not in server._client_ips:
                    server._client_ips.add(ip)
                return True

            def do_GET(self):
                if not self._authorized():
                    return
                # 能力发现：手机端可访问 /features 查询本客户端支持的功能
                if self.path == '/features':
                    feats = [{'path': p, 'desc': d} for p, d in server._features.items()]
                    body = json.dumps({'features': feats}, ensure_ascii=False).encode('utf-8')
                    self._reply(200, 'application/json', body)
                    return
                handler = server._routes.get(self.path)
                if handler is None:
                    self._reply(404, 'text/plain; charset=utf-8', '未找到该功能'.encode('utf-8'))
                    return
                try:
                    handler(self)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass

            def do_POST(self):
                if not self._authorized():
                    return
                handler = server._post_routes.get(self.path)
                if handler is None:
                    self._reply(404, 'text/plain; charset=utf-8', '未找到该功能'.encode('utf-8'))
                    return
                try:
                    handler(self)
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    pass

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(('0.0.0.0', self._port), Handler)
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()
        self._log(f'HTTP 服务已启动：端口 {self._port}')

    def stop(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            self._client_ips.clear()
            self._log('HTTP 服务已停止')


class CameraFeature:
    """功能：电脑摄像头 → 手机（JPEG 快照 / MJPEG 流）"""

    def __init__(self, cam_index=0, max_width=1280, quality=80, log=print):
        self._cam_index = cam_index
        self._max_width = max_width
        self._quality = quality
        self._log = log
        self._lock = threading.Lock()
        self._latest_jpeg = b''
        self._latest_frame = None
        self._cap = None
        self._running = False
        self._thread = None
        self._ok = False
        self._msg = '相机未启动'

    # ---------- 生命周期 ----------
    def start(self, cam_index=None):
        if self._running:
            raise RuntimeError('摄像头已在运行')
        if cam_index is not None:
            self._cam_index = cam_index
        self._running = True
        self._thread = threading.Thread(target=self._capture_loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                pass
            self._cap = None
        with self._lock:
            self._latest_jpeg = b''
            self._latest_frame = None
        self._ok = False
        self._msg = '相机未启动'

    def restart(self, cam_index):
        if self._running:
            self.stop()
        self.start(cam_index)

    @property
    def ok(self):
        return self._ok

    @property
    def message(self):
        return self._msg

    @property
    def cam_index(self):
        return self._cam_index

    @property
    def latest_frame(self):
        """供本地预览取原始画面帧"""
        with self._lock:
            return self._latest_frame

    # ---------- 采集线程 ----------
    def _capture_loop(self):
        self._msg = f'正在打开摄像头 {self._cam_index}...'
        self._log(f'正在打开摄像头 {self._cam_index}...')
        try:
            import cv2
        except ImportError:
            self._msg = '缺少依赖：请执行 pip install opencv-python'
            self._log(self._msg)
            self._running = False
            return
        cap = cv2.VideoCapture(self._cam_index)
        if not cap.isOpened():
            self._msg = f'无法打开摄像头 {self._cam_index}（可能被占用或不存在）'
            self._log(self._msg)
            self._running = False
            return
        self._cap = cap
        self._ok = True
        self._msg = 'ok'
        self._log(f'摄像头 {self._cam_index} 已打开，正在采集')
        import cv2  # noqa
        while self._running:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.2)
                continue
            h, w = frame.shape[:2]
            if w > self._max_width:
                scale = self._max_width / w
                frame = cv2.resize(frame, (self._max_width, max(1, int(h * scale))))
            ok, buf = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), self._quality])
            if not ok:
                continue
            with self._lock:
                self._latest_jpeg = buf.tobytes()
                self._latest_frame = frame
            time.sleep(0.03)
        try:
            cap.release()
        except Exception:
            pass
        self._cap = None
        self._ok = False

    # ---------- HTTP 路由 ----------
    def attach(self, server):
        """把本功能的路由注册到 HTTP 网关"""
        server.register('/shot', '电脑摄像头单帧快照（手机轮询）', self.handle_shot)
        server.register('/video', '电脑摄像头 MJPEG 动态流（浏览器可预览）', self.handle_video)
        server.register('/info', '摄像头状态 JSON', self.handle_info)

    @staticmethod
    def _reply(h, status, ctype, body):
        h.send_response(status)
        h.send_header('Content-Type', ctype)
        h.send_header('Content-Length', str(len(body)))
        _cors_header(h)
        h.end_headers()
        h.wfile.write(body)

    def handle_shot(self, h):
        with self._lock:
            data = self._latest_jpeg
        if not data:
            self._reply(h, 503, 'text/plain; charset=utf-8', '画面未就绪'.encode('utf-8'))
            return
        self._reply(h, 200, 'image/jpeg', data)

    def handle_video(self, h):
        h.send_response(200)
        h.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=frame')
        _cors_header(h)
        h.end_headers()
        while self._running:
            with self._lock:
                data = self._latest_jpeg
            if data:
                try:
                    h.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ')
                    h.wfile.write(str(len(data)).encode())
                    h.wfile.write(b'\r\n\r\n')
                    h.wfile.write(data)
                    h.wfile.write(b'\r\n')
                except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
                    return
            time.sleep(0.05)

    def handle_info(self, h):
        body = json.dumps({'ok': self._ok, 'msg': self._msg}, ensure_ascii=False).encode('utf-8')
        self._reply(h, 200, 'application/json', body)


class PhoneCameraFeature:
    """功能：手机摄像头 → 电脑（接收手机端 POST /push/shot 推流帧）

    兼容两种帧格式（手机端自动识别）：
      jpeg —— 头两字节 FF D8，直接 imdecode
      nv21 —— 相机预览裸数据（含行距 stride），去 stride 后 cvtColor 转 BGR
    """

    def __init__(self, log=print):
        self._lock = threading.Lock()
        self._frame = None      # 最新一帧 BGR ndarray
        self._count = 0
        self._last_fmt = ''
        self._log = log

    @property
    def count(self):
        with self._lock:
            return self._count

    @property
    def last_format(self):
        with self._lock:
            return self._last_fmt

    @property
    def latest_frame(self):
        """供本地预览取最新手机画面"""
        with self._lock:
            return self._frame

    def attach(self, server):
        """把本功能的路由注册到 HTTP 网关"""
        server.register_post('/push/shot', '接收手机摄像头推流帧（手机端 POST）', self.handle_push)
        server.register('/push/info', '手机推流状态 JSON（帧数/格式）', self.handle_info)

    def handle_info(self, h):
        body = json.dumps({'count': self.count, 'fmt': self.last_format},
                          ensure_ascii=False).encode('utf-8')
        h.send_response(200)
        h.send_header('Content-Type', 'application/json')
        h.send_header('Content-Length', str(len(body)))
        _cors_header(h)
        h.end_headers()
        h.wfile.write(body)

    def handle_push(self, h):
        try:
            length = int(h.headers.get('Content-Length', '0'))
        except ValueError:
            length = 0
        if length <= 0 or length > 20 * 1024 * 1024:
            _reply_status(h, 400)
            return
        data = h.rfile.read(length)
        fmt = (h.headers.get('X-Frame-Format') or 'jpeg').lower()
        w = _to_int(h.headers.get('X-Frame-Width'))
        hh = _to_int(h.headers.get('X-Frame-Height'))
        stride = _to_int(h.headers.get('X-Frame-Stride'))
        frame = self._decode(data, fmt, w, hh, stride)
        if frame is None:
            _reply_status(h, 400)
            return
        with self._lock:
            self._frame = frame
            self._count += 1
            self._last_fmt = fmt
        body = b'ok'
        h.send_response(200)
        h.send_header('Content-Type', 'text/plain')
        h.send_header('Content-Length', str(len(body)))
        _cors_header(h)
        h.end_headers()
        h.wfile.write(body)

    def _decode(self, data, fmt, w, h, stride):
        import cv2
        buf = np.frombuffer(data, dtype=np.uint8)
        if fmt == 'jpeg':
            if len(buf) < 4:
                return None
            return cv2.imdecode(buf, cv2.IMREAD_COLOR)
        # NV21（相机预览裸数据，可能带 stride 行距）
        if w <= 0 or h <= 0 or w % 2 != 0 or h % 2 != 0:
            return None
        if stride < w:
            stride = w
        # 与手机端真机验证过的寻址一致：Y 行距 = stride，UV 基址 = w*h，UV 行距 = stride。
        # 部分 HAL 上报 stride > w 但缓冲实际按紧凑排布（len 只够 w*h*1.5）：
        # 以缓冲长度判断用哪种寻址。
        strided_need = stride * h * 3 // 2
        if stride != w and len(buf) >= strided_need:
            # 行距有对齐填充时逐行去 stride
            y_plane = np.empty((h, w), dtype=np.uint8)
            vu_plane = np.empty((h // 2, w), dtype=np.uint8)
            uv_base = w * h
            for r in range(h):
                off = r * stride
                if off + w > len(buf):
                    return None
                y_plane[r] = buf[off:off + w]
            for r in range(h // 2):
                off = uv_base + r * stride
                if off + w > len(buf):
                    return None
                vu_plane[r] = buf[off:off + w]
        else:
            # 紧凑排布（stride 即 w，或缓冲长度只够紧凑）
            need = w * h * 3 // 2
            if len(buf) < need:
                return None
            y_plane = buf[:w * h].reshape(h, w)
            vu_plane = buf[w * h:need].reshape(h // 2, w)
        tight = np.vstack([y_plane, vu_plane])
        return cv2.cvtColor(tight, cv2.COLOR_YUV2BGR_NV21)


def _cors_header(h):
    """回显请求 Origin（不使用 '*'），避免任意站点跨域读取画面"""
    origin = h.headers.get('Origin')
    if origin:
        h.send_header('Access-Control-Allow-Origin', origin)


def _to_int(s, default=0):
    try:
        return int(s)
    except (TypeError, ValueError):
        return default


def _reply_status(h, status):
    body = str(status).encode('utf-8')
    h.send_response(status)
    h.send_header('Content-Type', 'text/plain')
    h.send_header('Content-Length', str(len(body)))
    _cors_header(h)
    h.end_headers()
    h.wfile.write(body)


class AudioReceiverFeature:
    """功能：手机麦克风 → 电脑

    TCP 监听（默认 HTTP 端口 + 1，如 8801），接收手机 AudioCapturer 推来的
    PCM 16bit 16kHz 单声道流，用 sounddevice 播放到电脑扬声器。
    sounddevice 不可用时仅接收计数，不播放。
    """

    def __init__(self, port=8801, sample_rate=16000, channels=1, log=print,
                 guard=None, device_config=None):
        self._port = port
        self._rate = sample_rate
        self._channels = channels
        self._log = log
        self._guard = guard
        self._device_config = device_config or {}
        self._lock = threading.Lock()
        self._running = False
        self._thread = None
        self._srv = None
        self._stream = None
        self._cable_stream = None
        self._connected = False
        self._bytes = 0

    @property
    def running(self):
        return self._running

    @property
    def connected(self):
        with self._lock:
            return self._connected

    @property
    def received_bytes(self):
        with self._lock:
            return self._bytes

    def start(self, port=None):
        if self._running:
            return
        if port is not None:
            self._port = port
        with self._lock:
            self._bytes = 0
        self._running = True
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._srv is not None:
            try:
                self._srv.close()
            except OSError:
                pass
            self._srv = None
        if self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if getattr(self, '_cable_stream', None) is not None:
            try:
                self._cable_stream.close()
            except Exception:
                pass
            self._cable_stream = None
        with self._lock:
            self._connected = False
        self._log('音频接收已停止')

    def _find_output(self, sd, keywords, exclude_cable=False):
        """按名字关键字查找输出设备索引（MME hostapi 优先，稳定）"""
        devices = sd.query_devices()
        for i, d in enumerate(devices):
            name = d.get('name', '')
            if d.get('hostapi', 0) != 0:  # 只要 MME，避免重复设备
                continue
            if d.get('max_output_channels', 0) <= 0:
                continue
            if exclude_cable and 'VB-Audio' in name:
                continue
            if all(k in name for k in keywords):
                return i
        return None

    def _find_by_config(self, sd, config_key):
        """按用户在 GUI 里选并保存的设备名查找（双向子串匹配，兼容 MME 名字截断）"""
        chosen = self._device_config.get(config_key, '')
        if not chosen:
            return None
        devices = sd.query_devices()
        for i, d in enumerate(devices):
            if d.get('hostapi', 0) != 0 or d.get('max_output_channels', 0) <= 0:
                continue
            name = d.get('name', '')
            # 配置名与设备名互相包含即认为匹配（应对 32 字符截断）
            if chosen in name or name in chosen:
                return i
        return None

    def _find_cable_output(self, sd):
        """查找 VB-CABLE 虚拟扬声器的输出设备索引（音频送进它 → CABLE Output 可被 Win+H 识别）
        关键：MME 下真正能写入线缆的是"扬声器 (VB-Audio Virtual Cable)"；
        "CABLE In 16 Ch" 在 VB-CABLE 4.5 驱动下是死路（写了不进 CABLE Output）。
        优先级：用户在 GUI 选的 > 自动识别"扬声器 VB-Audio" > 兜底含 VB-Audio 的设备。
        """
        idx = self._find_by_config(sd, 'cable_output')
        if idx is not None:
            self._log(f'使用已保存的 CABLE 输出设备（device={idx}）')
            return idx
        # 首选：MME 的"扬声器 (VB-Audio Virtual Cable)" —— 实测唯一能通 CABLE Output 的写端
        idx = self._find_output(sd, ['扬声器', 'VB-Audio Virtual Cable'])
        if idx is not None:
            return idx
        # 兜底：任何名字含 VB-Audio Virtual Cable 的输出设备
        return self._find_output(sd, ['VB-Audio Virtual Cable'])

    def _find_physical_output(self, sd):
        """查找物理扬声器输出（排除虚拟线缆），本地可听"""
        idx = self._find_by_config(sd, 'speaker_output')
        if idx is not None:
            self._log(f'使用已保存的扬声器设备（device={idx}）')
            return idx
        for kw in (['HiVi-Swans D300'], ['Realtek'], ['扬声器']):
            idx = self._find_output(sd, kw, exclude_cable=True)
            if idx is not None:
                return idx
        return None

    def _serve(self):
        # 播放输出流：物理扬声器(本地可听) + VB-CABLE(供系统语音输入识别)
        # 两路各自独立初始化，任一路失败不影响另一路
        import sounddevice as sd
        self._stream = None
        self._cable_stream = None

        # 路1：CABLE 虚拟线（Win+H 语音输入的关键，优先建立）
        try:
            cable_idx = self._find_cable_output(sd)
            if cable_idx is not None:
                self._cable_stream = sd.RawOutputStream(samplerate=self._rate,
                                                         channels=self._channels,
                                                         dtype='int16', device=cable_idx)
                self._cable_stream.start()
                self._log(f'音频→CABLE虚拟线已就绪（device={cable_idx}），供Win+H识别')
            else:
                self._log('未找到VB-CABLE输出设备，语音输入链路不可用')
        except Exception as e:
            self._log(f'CABLE输出流失败：{e}')
            self._cable_stream = None

        # 路2：物理扬声器（本地能听到）
        try:
            speaker_idx = self._find_physical_output(sd)
            self._stream = sd.RawOutputStream(samplerate=self._rate,
                                              channels=self._channels, dtype='int16',
                                              device=speaker_idx)
            self._stream.start()
            self._log(f'音频→扬声器已就绪（device={speaker_idx}）')
        except Exception as e:
            self._log(f'扬声器输出流失败：{e}')
            self._stream = None

        playback_ready = (self._cable_stream is not None or self._stream is not None)
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._srv.bind(('0.0.0.0', self._port))
            self._srv.listen(1)
        except OSError as e:
            self._log(f'音频端口 {self._port} 监听失败：{e}')
            self._running = False
            return
        self._log(f'音频接收已监听：TCP 端口 {self._port}（等待手机接入）')
        while self._running:
            try:
                conn, addr = self._srv.accept()
            except OSError:
                break
            # IP 白名单校验：与 HTTP 共享，未授权设备直接断开
            if self._guard is not None:
                ok, _ = self._guard.allow(addr[0])
                if not ok:
                    self._log(f'拒绝未授权音频接入：{addr[0]}')
                    try:
                        conn.close()
                    except OSError:
                        pass
                    continue
            with self._lock:
                self._connected = True
            self._log(f'手机麦克风已接入：{addr[0]}')
            try:
                while self._running:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    with self._lock:
                        self._bytes += len(chunk)
                    if playback_ready and self._stream is not None:
                        try:
                            self._stream.write(chunk)
                        except Exception:
                            pass
                    if self._cable_stream is not None:
                        try:
                            self._cable_stream.write(chunk)
                        except Exception:
                            pass
            except OSError:
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass
                with self._lock:
                    self._connected = False
                self._log('手机麦克风已断开')
        if playback_ready and self._stream is not None:
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._cable_stream is not None:
            try:
                self._cable_stream.close()
            except Exception:
                pass
            self._cable_stream = None
