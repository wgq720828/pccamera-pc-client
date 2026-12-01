# -*- coding: utf-8 -*-
"""PC摄像头客户端（Windows 图形界面）

双击「启动客户端.bat」或运行 pythonw app.pyw 打开。
功能：启动/停止服务、本机预览、连接地址一键复制、功能列表、运行日志。
架构可扩展：新增功能在 client_core.py 实现 Feature 并 register 即可。
"""
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
import numpy as np

from client_core import (AudioReceiverFeature, CameraFeature, FeatureServer,
                         IpGuard, PhoneCameraFeature, lan_ip,
                         load_config, save_config)

DEFAULT_PORT = 8800
PREVIEW_WINDOW = 'PcCameraPreview'
PHONE_PREVIEW_WINDOW = 'PhoneCameraPreview'


class ClientApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        # 日志队列必须最先创建：server/camera 构造与 attach 时就可能写日志
        self.log_queue: queue.Queue[str] = queue.Queue()
        # IP 白名单：HTTP 与音频 TCP 共享；新设备接入需弹窗确认后授权
        self.guard = IpGuard(log=self.log)
        self.guard.set_confirm(self._request_device_confirm)
        self.server = FeatureServer(DEFAULT_PORT, log=self.log, guard=self.guard)
        self.camera = CameraFeature(log=self.log)
        self.camera.attach(self.server)
        # 手机 → 电脑：画面接收（POST /push/shot）+ 麦克风音频（TCP 端口+1）
        self.phone_camera = PhoneCameraFeature(log=self.log)
        self.phone_camera.attach(self.server)
        self.config = load_config()
        self.audio_receiver = AudioReceiverFeature(DEFAULT_PORT + 1, log=self.log,
                                                   guard=self.guard,
                                                   device_config=self.config)

        self.preview_on = False
        self.preview_thread: threading.Thread | None = None
        self.phone_preview_on = False
        self.phone_preview_thread: threading.Thread | None = None
        # 虚拟摄像头（pyvirtualcam + OBS Virtual Camera 驱动，Windows 应用可调用）
        self.vcam_on = False
        self.vcam_thread: threading.Thread | None = None
        # 手机画面方向调整（旋转/镜像）
        self.phone_rotate = 0      # 0/90/180/270
        self.phone_mirror = False

        root.title('PC摄像头客户端')
        root.geometry('560x640')
        root.minsize(520, 580)

        # ---------- 顶部：运行状态 + 端口 ----------
        top = ttk.Frame(root, padding=(12, 10, 12, 4))
        top.pack(fill=tk.X)
        self.status_var = tk.StringVar(value='● 未运行')
        ttk.Label(top, textvariable=self.status_var, foreground='#B03030',
                  font=('Microsoft YaHei UI', 11, 'bold')).pack(side=tk.LEFT)
        ttk.Label(top, text='端口').pack(side=tk.RIGHT)
        self.port_var = tk.StringVar(value=str(DEFAULT_PORT))
        self.port_entry = ttk.Entry(top, textvariable=self.port_var, width=7, state=tk.DISABLED)
        self.port_entry.pack(side=tk.RIGHT, padx=(4, 4))

        # ---------- 连接地址展示 ----------
        addr = ttk.Frame(root, padding=(12, 2, 12, 6))
        addr.pack(fill=tk.X)
        self.addr_var = tk.StringVar(value='服务未启动')
        ttk.Label(addr, textvariable=self.addr_var, foreground='#1565C0',
                  font=('Microsoft YaHei UI', 13, 'bold')).pack(side=tk.LEFT)
        ttk.Button(addr, text='复制', width=6, command=self.copy_addr).pack(side=tk.RIGHT)
        ttk.Label(root, text='在手机「PC摄像头」App 地址栏填入上面的地址后点「连接」',
                  foreground='#777777').pack(anchor=tk.W, padx=12)

        # ---------- 设备授权（安全：首个接入的手机自动锁定） ----------
        auth = ttk.Frame(root, padding=(12, 2, 12, 2))
        auth.pack(fill=tk.X)
        self.auth_var = tk.StringVar(value='授权设备：等待手机接入…')
        ttk.Label(auth, textvariable=self.auth_var, foreground='#2E7D32',
                  font=('Microsoft YaHei UI', 9)).pack(side=tk.LEFT)
        ttk.Button(auth, text='重置授权', width=9,
                   command=self.reset_auth).pack(side=tk.RIGHT)

        # ---------- 控制按钮 ----------
        btns = ttk.Frame(root, padding=(12, 6, 12, 6))
        btns.pack(fill=tk.X)
        self.toggle_btn = ttk.Button(btns, text='启动服务', command=self.toggle_server)
        self.toggle_btn.pack(side=tk.LEFT)
        ttk.Label(btns, text='摄像头编号').pack(side=tk.LEFT, padx=(16, 4))
        self.cam_var = tk.StringVar(value='0')
        self.cam_entry = ttk.Entry(btns, textvariable=self.cam_var, width=4)
        self.cam_entry.pack(side=tk.LEFT)
        self.preview_btn = ttk.Button(btns, text='本机预览', command=self.toggle_preview, state=tk.DISABLED)
        self.preview_btn.pack(side=tk.RIGHT)

        # ---------- 手机 → 电脑 ----------
        phone = ttk.LabelFrame(root, text=' 手机 → 电脑（在手机 App 点「手机→电脑」进入）', padding=(12, 6))
        phone.pack(fill=tk.X, padx=12, pady=(8, 2))
        row1 = ttk.Frame(phone)
        row1.pack(fill=tk.X)
        self.phone_preview_btn = ttk.Button(row1, text='预览手机画面', command=self.toggle_phone_preview)
        self.phone_preview_btn.pack(side=tk.LEFT)
        self.audio_btn = ttk.Button(row1, text='接收手机麦克风', command=self.toggle_audio)
        self.audio_btn.pack(side=tk.LEFT, padx=(10, 0))
        self.vcam_btn = ttk.Button(row1, text='虚拟摄像头', command=self.toggle_vcam)
        self.vcam_btn.pack(side=tk.LEFT, padx=(10, 0))
        self.phone_status_var = tk.StringVar(value='未收到手机推流')
        ttk.Label(row1, textvariable=self.phone_status_var, foreground='#777777').pack(side=tk.RIGHT)
        # 方向调整：旋转 0/90/180/270 循环 + 镜像开关（预览即时生效）
        row2 = ttk.Frame(phone)
        row2.pack(fill=tk.X, pady=(6, 0))
        self.rotate_btn = ttk.Button(row2, text='旋转：0°', width=9, command=self.cycle_rotate)
        self.rotate_btn.pack(side=tk.LEFT)
        self.mirror_btn = ttk.Button(row2, text='镜像：关', width=9, command=self.toggle_mirror)
        self.mirror_btn.pack(side=tk.LEFT, padx=(10, 0))
        self.orient_var = tk.StringVar(value='画面方向：旋转 0°，镜像 关')
        ttk.Label(row2, textvariable=self.orient_var, foreground='#777777').pack(side=tk.RIGHT)
        # 音频输出设备选择（解决设备名硬编码 / CABLE 多设备歧义）
        row3 = ttk.Frame(phone)
        row3.pack(fill=tk.X, pady=(6, 0))
        ttk.Label(row3, text='扬声器：', width=6).pack(side=tk.LEFT)
        self.speaker_combo = ttk.Combobox(row3, width=26, state='readonly')
        self.speaker_combo.pack(side=tk.LEFT)
        self.speaker_combo.bind('<<ComboboxSelected>>', self._on_device_selected)
        ttk.Label(row3, text='CABLE：', width=6).pack(side=tk.LEFT, padx=(8, 0))
        self.cable_combo = ttk.Combobox(row3, width=26, state='readonly')
        self.cable_combo.pack(side=tk.LEFT)
        self.cable_combo.bind('<<ComboboxSelected>>', self._on_device_selected)
        ttk.Button(row3, text='刷新设备', width=9,
                   command=self.refresh_audio_devices).pack(side=tk.LEFT, padx=(8, 0))
        self._init_device_combos()
        ttk.Label(phone, text='手机画面经 /push/shot 推到本机；音频走 TCP 端口+1 → 选中的扬声器 + CABLE（供 Win+H）',
                  foreground='#999999').pack(anchor=tk.W, pady=(2, 0))

        # ---------- 功能列表 ----------
        ttk.Label(root, text='已注册功能（手机端可访问 /features 查询）',
                  font=('Microsoft YaHei UI', 10, 'bold')).pack(anchor=tk.W, padx=12, pady=(4, 0))
        self.feature_list = tk.Listbox(root, height=5, activestyle='none')
        self.feature_list.pack(fill=tk.X, padx=12, pady=4)
        self.refresh_features()

        # ---------- 日志 ----------
        ttk.Label(root, text='运行日志', font=('Microsoft YaHei UI', 10, 'bold')).pack(anchor=tk.W, padx=12)
        self.log_text = tk.Text(root, height=9, state=tk.DISABLED, wrap=tk.WORD,
                                font=('Consolas', 9), background='#1E1E1E', foreground='#CCCCCC')
        self.log_text.pack(fill=tk.BOTH, expand=True, padx=12, pady=(2, 10))

        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.after(100, self._drain_log)
        root.after(300, self._poll_phone_status)

    # ---------- 音频输出设备选择 ----------
    def _list_output_devices(self):
        """列出 MME 输出设备名（sounddevice 不可用时返回空）"""
        try:
            import sounddevice as sd
            names = []
            seen = set()
            for d in sd.query_devices():
                if d.get('hostapi', 0) != 0 or d.get('max_output_channels', 0) <= 0:
                    continue
                name = d.get('name', '')
                if name and name not in seen:
                    seen.add(name)
                    names.append(name)
            return names
        except Exception as e:
            self.log(f'枚举音频设备失败：{e}')
            return []

    def _init_device_combos(self):
        names = self._list_output_devices()
        self.speaker_combo['values'] = names
        self.cable_combo['values'] = names
        # 回填已保存的选择；找不到就留空，由代码自动识别兜底
        saved_spk = self.config.get('speaker_output', '')
        saved_cable = self.config.get('cable_output', '')
        spk_match = next((n for n in names if saved_spk and (saved_spk in n or n in saved_spk)), '')
        cable_match = next((n for n in names if saved_cable and (saved_cable in n or n in saved_cable)), '')
        self.speaker_combo.set(spk_match)
        self.cable_combo.set(cable_match)

    def refresh_audio_devices(self):
        self._init_device_combos()
        self.log('音频输出设备列表已刷新')

    def _on_device_selected(self, _event=None):
        self.config['speaker_output'] = self.speaker_combo.get()
        self.config['cable_output'] = self.cable_combo.get()
        # 同步到正在运行的 audio_receiver（下次启动音频接收时生效）
        self.audio_receiver._device_config = self.config
        if save_config(self.config):
            self.log(f'已保存音频设备配置：扬声器={self.config["speaker_output"][:30]} '
                     f'CABLE={self.config["cable_output"][:30]}')
        else:
            self.log('配置保存失败（磁盘不可写）')
        self.log('设备选择已保存，重启"接收手机麦克风"后生效')

    def _poll_phone_status(self):
        frames = self.phone_camera.count
        fmt = self.phone_camera.last_format
        audio_kb = self.audio_receiver.received_bytes // 1024
        if frames > 0:
            status = f'已收 {frames} 帧（{fmt}）'
        else:
            status = '未收到手机推流'
        if self.audio_receiver.running:
            status += f' | 音频{"已连接" if self.audio_receiver.connected else "监听中"} {audio_kb}KB'
        self.phone_status_var.set(status)
        # 授权状态
        authed = self.guard.authorized
        pending = self.guard.pending_ip
        if pending:
            self.auth_var.set(f'新设备 {pending} 等待确认（见弹窗）…')
        elif authed:
            denied = self.guard.denied
            extra = f'（已拦截 {sum(denied.values())} 次陌生访问）' if denied else ''
            self.auth_var.set(f'授权设备：{authed}{extra}')
        else:
            self.auth_var.set('授权设备：等待手机接入…')
        self.root.after(300, self._poll_phone_status)

    # ---------- 新设备接入确认（弹窗授权） ----------
    def _request_device_confirm(self, ip):
        """IpGuard 在 HTTP 工作线程调用：转发到 GUI 线程弹窗，立即返回不阻塞"""
        self.root.after(0, lambda: self._show_confirm_dialog(ip))

    def _show_confirm_dialog(self, ip):
        """GUI 线程执行：弹窗询问是否授权新设备（30 秒无操作自动拒绝）"""
        allowed = messagebox.askyesno(
            '新设备接入',
            f'设备 {ip} 请求连接本机。\n\n是您本人的手机吗？\n\n'
            f'「是」= 允许并记住该设备\n「否」= 拒绝（30 秒无操作也将自动拒绝）',
            icon='warning', parent=self.root)
        self.guard.resolve(ip, allowed)

    def reset_auth(self):
        """换手机/手机换 WiFi 时用：清空授权，等待新设备接入"""
        self.guard.reset()
        self.log('已重置设备授权，请用新手机访问一次以重新绑定')

    # ---------- 日志（线程安全） ----------
    def log(self, msg: str):
        self.log_queue.put(msg)

    def _drain_log(self):
        try:
            while True:
                msg = self.log_queue.get_nowait()
                stamp = time.strftime('%H:%M:%S')
                self.log_text.configure(state=tk.NORMAL)
                self.log_text.insert(tk.END, f'[{stamp}] {msg}\n')
                self.log_text.see(tk.END)
                self.log_text.configure(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_log)

    # ---------- 服务控制 ----------
    def toggle_server(self):
        if self.server.running:
            self.stop_server()
        else:
            self.start_server()

    def start_server(self):
        try:
            port = int(self.port_var.get())
            cam_index = int(self.cam_var.get())
        except ValueError:
            self.log('端口和摄像头编号必须是数字，请检查输入后重试')
            return
        if not 1 <= port <= 65535:
            self.log('端口必须在 1-65535 之间，请检查输入后重试')
            return
        try:
            self.camera.start(cam_index)
            self.server.start(port)
        except Exception as e:
            self.log(f'启动失败：{e}')
            return
        self.port_entry.configure(state=tk.DISABLED)
        self.toggle_btn.configure(text='停止服务')
        self.preview_btn.configure(state=tk.NORMAL)
        self.status_var.set('● 运行中')
        addr_text = f'{lan_ip()}:{port}'
        self.addr_var.set(addr_text)
        self.log(f'手机 App 地址：{addr_text}')
        self.log(f'浏览器预览：http://{addr_text}/video')

    def stop_server(self):
        self.stop_preview()
        self.stop_phone_preview()
        self.stop_audio()
        self.server.stop()
        self.camera.stop()
        self.port_entry.configure(state=tk.NORMAL)
        self.toggle_btn.configure(text='启动服务')
        self.preview_btn.configure(text='本机预览', state=tk.DISABLED)
        self.status_var.set('● 未运行')
        self.addr_var.set('服务未启动')

    def copy_addr(self):
        value = self.addr_var.get()
        if value and value != '服务未启动':
            self.root.clipboard_clear()
            self.root.clipboard_append(value)
            self.log(f'已复制：{value}')

    # ---------- 本机预览（OpenCV 窗口） ----------
    def toggle_preview(self):
        if self.preview_on:
            self.stop_preview()
        else:
            self.start_preview()

    def start_preview(self):
        if not self.camera.ok:
            self.log('摄像头未就绪，无法预览')
            return
        self.preview_on = True
        self.preview_btn.configure(text='关闭预览')
        self.preview_thread = threading.Thread(target=self._preview_loop, daemon=True)
        self.preview_thread.start()

    def stop_preview(self):
        self.preview_on = False
        if self.preview_thread is not None:
            self.preview_thread.join(timeout=1.5)
            self.preview_thread = None
        try:
            cv2.destroyWindow(PREVIEW_WINDOW)
        except cv2.error:
            pass
        if self.server.running:
            self.preview_btn.configure(text='本机预览')

    def _preview_loop(self):
        cv2.namedWindow(PREVIEW_WINDOW)
        while self.preview_on and self.camera.ok:
            frame = self.camera.latest_frame
            if frame is not None:
                cv2.imshow(PREVIEW_WINDOW, frame)
            if cv2.waitKey(1) & 0xFF == 27:  # ESC 关闭
                self.preview_on = False
            if cv2.getWindowProperty(PREVIEW_WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                self.preview_on = False
        try:
            cv2.destroyWindow(PREVIEW_WINDOW)
        except cv2.error:
            pass
        self.root.after(0, lambda: self.preview_btn.configure(text='本机预览')
                        if self.server.running else None)

    # ---------- 手机画面预览（OpenCV 窗口） ----------
    def toggle_phone_preview(self):
        if self.phone_preview_on:
            self.stop_phone_preview()
        else:
            self.start_phone_preview()

    def start_phone_preview(self):
        self.phone_preview_on = True
        self.phone_preview_btn.configure(text='关闭手机预览')
        self.phone_preview_thread = threading.Thread(target=self._phone_preview_loop, daemon=True)
        self.phone_preview_thread.start()

    def stop_phone_preview(self):
        self.phone_preview_on = False
        if self.phone_preview_thread is not None:
            self.phone_preview_thread.join(timeout=1.5)
            self.phone_preview_thread = None
        try:
            cv2.destroyWindow(PHONE_PREVIEW_WINDOW)
        except cv2.error:
            pass
        self.phone_preview_btn.configure(text='预览手机画面')

    def _phone_preview_loop(self):
        cv2.namedWindow(PHONE_PREVIEW_WINDOW)
        last_count = -1
        while self.phone_preview_on:
            frame = self.phone_camera.latest_frame
            if frame is not None:
                frame = self._apply_orientation(frame)
                cv2.imshow(PHONE_PREVIEW_WINDOW, frame)
                last_count = self.phone_camera.count
            else:
                # 暂无画面时显示占位提示
                canvas = np.zeros((360, 640, 3), dtype=np.uint8)
                cv2.putText(canvas, 'Waiting for phone...', (170, 185),
                            cv2.FONT_HERSHEY_SIMPLEX, 1, (120, 120, 120), 2)
                cv2.imshow(PHONE_PREVIEW_WINDOW, canvas)
            if cv2.waitKey(1) & 0xFF == 27:  # ESC 关闭
                self.phone_preview_on = False
            if cv2.getWindowProperty(PHONE_PREVIEW_WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                self.phone_preview_on = False
        try:
            cv2.destroyWindow(PHONE_PREVIEW_WINDOW)
        except cv2.error:
            pass
        self.root.after(0, lambda: self.phone_preview_btn.configure(text='预览手机画面'))

    # ---------- 手机画面方向调整 ----------
    def cycle_rotate(self):
        """旋转 0°→90°→180°→270° 循环"""
        self.phone_rotate = (self.phone_rotate + 90) % 360
        self._refresh_orientation_ui()

    def toggle_mirror(self):
        self.phone_mirror = not self.phone_mirror
        self._refresh_orientation_ui()

    def _refresh_orientation_ui(self):
        self.rotate_btn.configure(text=f'旋转：{self.phone_rotate}°')
        self.mirror_btn.configure(text=f'镜像：{"开" if self.phone_mirror else "关"}')
        self.orient_var.set(f'画面方向：旋转 {self.phone_rotate}°，'
                            f'镜像 {"开" if self.phone_mirror else "关"}')

    def _apply_orientation(self, frame):
        if self.phone_rotate == 90:
            frame = cv2.rotate(frame, cv2.ROTATE_90_CLOCKWISE)
        elif self.phone_rotate == 180:
            frame = cv2.rotate(frame, cv2.ROTATE_180)
        elif self.phone_rotate == 270:
            frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
        if self.phone_mirror:
            frame = cv2.flip(frame, 1)
        return frame

    # ---------- 虚拟摄像头（供 Windows 应用调用） ----------
    VCAM_W = 640
    VCAM_H = 480
    VCAM_FPS = 30

    def toggle_vcam(self):
        if self.vcam_on:
            self.stop_vcam()
        else:
            self.start_vcam()

    def start_vcam(self):
        try:
            import pyvirtualcam  # noqa: F401
        except ImportError:
            self.log('缺少依赖：请在命令行执行 pip install pyvirtualcam')
            return
        self.vcam_on = True
        self.vcam_btn.configure(text='停止虚拟摄像头')
        self.vcam_thread = threading.Thread(target=self._vcam_loop, daemon=True)
        self.vcam_thread.start()

    def stop_vcam(self):
        self.vcam_on = False
        if self.vcam_thread is not None:
            self.vcam_thread.join(timeout=2.0)
            self.vcam_thread = None
        self.vcam_btn.configure(text='虚拟摄像头')

    def _vcam_loop(self):
        import pyvirtualcam
        try:
            cam = pyvirtualcam.Camera(width=self.VCAM_W, height=self.VCAM_H,
                                      fps=self.VCAM_FPS,
                                      fmt=pyvirtualcam.PixelFormat.BGR)
        except Exception as e:
            self.log(f'虚拟摄像头启动失败：{e}')
            self.log('请先安装 OBS Studio（提供 OBS Virtual Camera 驱动），装完无需打开 OBS')
            self.root.after(0, lambda: self.vcam_btn.configure(text='虚拟摄像头'))
            return
        self.log(f'虚拟摄像头已启动：{self.VCAM_W}x{self.VCAM_H} @ {self.VCAM_FPS}fps'
                 f'（设备名：{cam.device}，Windows 应用里选择它即可）')
        last = np.zeros((self.VCAM_H, self.VCAM_W, 3), dtype=np.uint8)
        try:
            while self.vcam_on:
                frame = self.phone_camera.latest_frame
                if frame is not None:
                    frame = self._apply_orientation(frame)
                    last = self._letterbox(frame, self.VCAM_W, self.VCAM_H)
                cam.send(last)
                cam.sleep_until_next_frame()
        finally:
            cam.close()
            self.log('虚拟摄像头已停止')
            self.root.after(0, lambda: self.vcam_btn.configure(text='虚拟摄像头'))

    @staticmethod
    def _letterbox(frame, out_w, out_h):
        """等比缩放并居中，两侧补黑边，避免拉伸变形"""
        h, w = frame.shape[:2]
        scale = min(out_w / w, out_h / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        resized = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_AREA)
        canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
        x, y = (out_w - nw) // 2, (out_h - nh) // 2
        canvas[y:y + nh, x:x + nw] = resized
        return canvas

    # ---------- 手机麦克风接收 ----------
    def toggle_audio(self):
        if self.audio_receiver.running:
            self.stop_audio()
        else:
            self.start_audio()

    def start_audio(self):
        try:
            port = int(self.port_var.get()) + 1
        except ValueError:
            self.log('端口必须是数字，无法启动音频接收')
            return
        self.audio_receiver.start(port)
        self.audio_btn.configure(text='停止接收麦克风')

    def stop_audio(self):
        self.audio_receiver.stop()
        self.audio_btn.configure(text='接收手机麦克风')

    # ---------- 其他 ----------
    def refresh_features(self):
        self.feature_list.delete(0, tk.END)
        for path, desc in self.server.features.items():
            self.feature_list.insert(tk.END, f'  {path}    {desc}')
        self.feature_list.insert(tk.END, '  /features    能力发现（列出全部功能）')

    def on_close(self):
        try:
            self.stop_preview()
            self.stop_phone_preview()
            self.stop_vcam()
            self.stop_audio()
            self.server.stop()
            self.camera.stop()
        finally:
            self.root.destroy()


if __name__ == '__main__':
    root = tk.Tk()
    app = ClientApp(root)
    # 支持 --autostart：启动后自动开启服务（用于开机/脚本拉起客户端）
    if '--autostart' in sys.argv:
        root.after(300, app.start_server)
        root.after(500, app.start_audio)  # 音频接收也自动开启（手机麦克风→系统语音输入）
    root.mainloop()
