#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
LeakScan / Network Visualizer
Metal (compute → render)
⚠️ macOS only
⚠️ outil de visualisation, PAS utilisé par l’API
"""


import os
import sys
import math
import time
import json
import struct
import threading
import urllib.request
import urllib.error
import traceback
from collections import Counter, defaultdict
from typing import Any, Dict, Optional
import urllib.parse

import objc

from AppKit import (
    NSObject, NSWindow, NSApplication, NSBackingStoreBuffered, NSMakeRect,
    NSWindowStyleMaskTitled, NSWindowStyleMaskClosable, NSWindowStyleMaskResizable,
    NSApp, NSEvent, NSImage, NSColor, NSFont, NSBitmapImageRep, NSBitmapImageFileTypePNG,
    NSFontAttributeName, NSForegroundColorAttributeName, NSParagraphStyleAttributeName,
    NSMutableParagraphStyle, NSEventTypeKeyDown, NSRectFill
)
from Foundation import NSAttributedString
import Metal as mtl
import MetalKit as mtk

VERBOSE = True


def dprint(*args, **kwargs):
    if VERBOSE:
        print(*args, **kwargs, flush=True)


try:
    sys.stdout.reconfigure(line_buffering=True)
except Exception:
    pass


def _envf(key: str, default=None):
    v = os.environ.get(key)
    if v is None:
        return default
    try:
        return float(v)
    except Exception:
        return default


def _fval(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except Exception:
        return float(default)


def _lerp(a: float, b: float, t: float) -> float:
    t = 0.0 if t is None else max(0.0, min(1.0, float(t)))
    return a + (b - a) * t


MSL_SOURCE = r"""
#include <metal_stdlib>
using namespace metal;

struct Params { 
    float ampY; 
    float freqY; 
    float zAmp; 
    float twist; 
    float hue; 
    float thickness; 
    float baseY;
    float time;
};

float3 hsv2rgb(float h, float s, float v) {
    float c = v * s;
    float x = c * (1.0 - fabs(fmod(h * 6.0, 2.0) - 1.0));
    float m = v - c;
    float3 rgb;
    if (h < 1.0/6.0) rgb = float3(c, x, 0);
    else if (h < 2.0/6.0) rgb = float3(x, c, 0);
    else if (h < 3.0/6.0) rgb = float3(0, c, x);
    else if (h < 4.0/6.0) rgb = float3(0, x, c);
    else if (h < 5.0/6.0) rgb = float3(x, 0, c);
    else rgb = float3(c, 0, x);
    return rgb + m;
}

kernel void make_ribbon(device float3 *pos2 [[buffer(0)]],
                        constant uint  &n   [[buffer(1)]],
                        constant float &t   [[buffer(2)]],
                        device float3 *col2 [[buffer(3)]],
                        constant Params &P  [[buffer(4)]],
                        uint gid [[thread_position_in_grid]])
{
    if (gid >= n) return;

    float freqY = max(P.freqY, 0.001);
    float twist = max(P.twist, 0.001);
    float zAmp  = max(P.zAmp, 0.001);
    float time = P.time;

    float u = (float(gid) / max(1.0f, (float)n - 1.0f));
    float x = -1.0 + 2.0 * u;
    float twoPi = 6.28318530718;

    // Animation plus dynamique avec multiples fréquences
    float phase1 = twoPi * (x * 0.7 + time * 0.25 * freqY);
    float phase2 = twoPi * (x * 0.3 - time * 0.15 * twist);
    float phase3 = twoPi * (x * 1.2 + time * 0.08 * freqY * 0.5);

    float y = P.ampY * (0.5 * sin(phase1) + 0.3 * cos(phase2) + 0.2 * sin(phase3));
    float z = zAmp * sin(twoPi * (u * 0.8 + 0.12 * time * twist));
    
    y += P.baseY;

    // Dérivées pour la normale
    float dxdu = 2.0;
    float dphase1 = twoPi * dxdu * 0.7;
    float dphase2 = twoPi * dxdu * 0.3;
    float dphase3 = twoPi * dxdu * 1.2;
    
    float dydu = P.ampY * (0.5 * cos(phase1) * dphase1 - 0.3 * sin(phase2) * dphase2 + 0.2 * cos(phase3) * dphase3);
    float dzdu = zAmp * cos(twoPi * (u * 0.8 + 0.12 * time * twist)) * twoPi * 0.8;

    float3 C = float3(x, y, z);
    float3 T = normalize(float3(dxdu, dydu, dzdu));
    float3 up = float3(0.0, 1.0, 0.0);
    float3 S = normalize(cross(T, up));
    if (length(S) < 1e-5) S = float3(1.0, 0.0, 0.0);

    float3 L = C - P.thickness * S;
    float3 R = C + P.thickness * S;
    uint iL = 2*gid; uint iR = 2*gid + 1;
    pos2[iL] = L;  pos2[iR] = R;

    // Couleurs plus variées et dynamiques
    float nz = 0.5 + 0.5 * sin(z * 2.0 + time * 0.5);
    float nx = 0.5 + 0.5 * sin(x * 3.0 + time * 0.3);
    float hue = fmod(P.hue + 0.2 * nz + 0.1 * nx, 1.0);
    float sat = 0.8 + 0.2 * nz;
    float val = 0.9 + 0.1 * nx;
    float3 c = hsv2rgb(hue, sat, val);
    col2[iL] = c;  col2[iR] = c;
}

struct VOut { 
    float4 position [[position]]; 
    float3 color; 
};

vertex VOut vtx_main(const device float3 *pos [[buffer(0)]],
                     constant float4x4 &mvp [[buffer(1)]],
                     const device float3 *col [[buffer(2)]],
                     uint vid [[vertex_id]])
{
    VOut o; 
    o.position = mvp * float4(pos[vid], 1.0); 
    o.color = col[vid]; 
    return o;
}

fragment float4 frag_main(VOut in [[stage_in]]) { 
    return float4(in.color, 1.0); 
}

struct HudVOut { 
    float4 position [[position]]; 
    float2 uv; 
};

vertex HudVOut hud_vtx(const device float4 *vtx [[buffer(0)]], uint vid [[vertex_id]])
{
    float4 d = vtx[vid];
    HudVOut o; 
    o.position = float4(d.x,d.y,0.0,1.0); 
    o.uv = float2(d.z,d.w); 
    return o;
}

fragment float4 hud_frag(HudVOut in [[stage_in]], 
                         texture2d<float> tex [[texture(0)]], 
                         sampler s [[sampler(0)]])
{
    float4 c = tex.sample(s, in.uv); 
    return float4(c.rgb, c.a);
}
"""


def mat4_mul(a, b):
    r = [0.0]*16
    for c in range(4):
        for ri in range(4):
            r[c*4+ri] = a[0*4+ri]*b[c*4+0] + a[1*4+ri] * \
                b[c*4+1] + a[2*4+ri]*b[c*4+2] + a[3*4+ri]*b[c*4+3]
    return r


def mat4_identity():
    m = [0.0]*16
    m[0] = m[5] = m[10] = m[15] = 1.0
    return m


def mat4_rotate_x(a):
    c, s = math.cos(a), math.sin(a)
    m = mat4_identity()
    m[5], m[9], m[6], m[10] = c, -s, s, c
    return m


def mat4_rotate_y(a):
    c, s = math.cos(a), math.sin(a)
    m = mat4_identity()
    m[0], m[8], m[2], m[10] = c, s, -s, c
    return m


def mat4_translate(tx, ty, tz):
    m = mat4_identity()
    m[12], m[13], m[14] = tx, ty, tz
    return m


def mat4_perspective_rh_zo(fovy, aspect, znear, zfar):
    f = 1.0/math.tan(0.5*fovy)
    m = [0.0]*16
    m[0] = f/max(aspect, 1e-6)
    m[5] = f
    m[10] = zfar/(znear-zfar)
    m[11] = -1.0
    m[14] = (zfar*znear)/(znear-zfar)
    return m


def _is_private_ip(ip: str) -> bool:
    if not ip or ":" in ip:
        return False
    try:
        a, b, c, d = map(int, ip.split("."))
        if a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168):
            return True
    except:
        pass
    return False


_SUSPECT_PORTS = {23, 2323, 3389, 5900, 21, 445, 135, 139, 1433, 1521}


class MetricsSampler:
    def __init__(self, base_url="http://127.0.0.1:8000", period_s=2.0):
        self.base = base_url.rstrip("/")
        self.period = _envf("NM_PERIOD", period_s) or period_s
        self.lock = threading.Lock()
        self.params_global: Dict[str, float] = dict(
            ampY=0.35, freqY=1.0, zAmp=0.25, twist=1.0, hue=0.0)
        self.stats_global = dict()
        self.by_proc = {}
        self.ports_count = Counter()
        self._stop = False
        self._last_print = 0.0
        self.overrides = dict(
            ampY=_envf("NM_AMPY"),
            freqY=_envf("NM_FREQY"),
            zAmp=_envf("NM_ZAMP"),
            twist=_envf("NM_TWIST"),
            hue=_envf("NM_HUE"),
        )

        self.sens = dict(
            ampY=_envf("NM_SENS_AMPY", 35.0),
            freqY=_envf("NM_SENS_FREQY", 30.0),
            zAmp=_envf("NM_SENS_ZAMP", 35.0),
            twist=_envf("NM_SENS_TWIST", 30.0),
            hue=_envf("NM_SENS_HUE", 25.0),
        )

        self.smooth = float(_envf("NM_SMOOTH", 0.15) or 0.15)

        dprint(f"[Metrics] Base URL: {self.base} | period={self.period}s")
        threading.Thread(target=self._loop, daemon=True).start()
        # Optional: scan progress/status
        self.scan_status = dict(active=False, last_message="", last_count=0)

    def stop(self):
        self._stop = True

    def _fetch_json(self, path):
        url = f"{self.base}{path}"
        try:
            with urllib.request.urlopen(url, timeout=1.2) as r:
                data = json.loads(r.read().decode("utf-8", "ignore"))
                return data
        except Exception as e:
            dprint(f"[HTTP] GET {url} → FAIL: {e}")
            return None

    def _post_form(self, path, form: Dict[str, str]):
        url = f"{self.base}{path}"
        try:
            body = urllib.parse.urlencode(form).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": "application/x-www-form-urlencoded;charset=utf-8"
            })
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.read()
        except Exception as e:
            dprint(f"[HTTP] POST {url} → FAIL: {e}")
            return None

    def _compute_from_payloads(self, conns, devices):
        features = (conns or {}).get("features", [])
        total = len(features)
        public_conns = 0
        susp_conns = 0
        ports_count = Counter()
        agg = defaultdict(lambda: dict(total=0, public=0, susp=0))

        def _proc_name(p):
            return (p.get("browser") or p.get("process") or p.get("app") or "Other").strip() or "Other"

        for f in features:
            p = f.get("properties", {})
            rip = p.get("remote_ip", "")
            port = p.get("port", "") or "0"
            try:
                port_i = int(port)
            except:
                port_i = 0

            proc = _proc_name(p)
            agg[proc]["total"] += 1
            if rip and not _is_private_ip(rip):
                public_conns += 1
                agg[proc]["public"] += 1
            if port_i in _SUSPECT_PORTS:
                susp_conns += 1
                agg[proc]["susp"] += 1
            if port_i > 0:
                ports_count[port_i] += 1

        dfeatures = (devices or {}).get("features", [])
        n_devices = len(dfeatures)
        risky_open = 0
        risky_by_proc = defaultdict(int)
        for d in dfeatures:
            p = d.get("properties", {})
            proc = (p.get("browser") or p.get("process")
                    or p.get("app") or "Other").strip() or "Other"
            open_ports = p.get("open_ports", "")
            ports = []
            if isinstance(open_ports, str):
                for tok in open_ports.replace(" ", "").split(","):
                    if tok.isdigit():
                        ports.append(int(tok))
            elif isinstance(open_ports, list):
                for x in open_ports:
                    sx = str(x)
                    if sx.isdigit():
                        ports.append(int(sx))
            cnt = sum(1 for x in ports if x in _SUSPECT_PORTS)
            risky_open += cnt
            risky_by_proc[proc] += cnt

        def clamp01(x):
            return max(0.0, min(1.0, x))

        def clamp(x, low, high):
            return max(low, min(high, x))

        t = time.time()

        def norm(v, ref, mx=1.0):
            try:
                return clamp(float(v) / float(ref) if ref > 0 else 0.0, 0.0, mx)
            except Exception:
                return 0.0

        met_total = norm(total, 50, 2.0)
        met_public = norm(public_conns, 40, 2.0)
        met_susp = norm(susp_conns, 3, 1.5)
        met_devices = norm(n_devices, 6, 1.5)
        met_risky = norm(risky_open, 2, 1.5)

        def osc(f, a=1.0, p=0.0):
            return a * math.sin(t * f + p)

        def osc2(f, a=1.0, p=0.0):
            return a * math.cos(t * f * 0.7 + p)

        hue = (0.3 + 0.4 * math.sin(t * 0.15) +
               0.3 * math.sin(t * 0.25 + 1.2)) % 1.0

        ampY_base = 0.2 + 1.2 * met_total + 0.15 * osc(0.8) + 0.1 * osc2(0.4)
        ampY = clamp(ampY_base, 0.15, 1.8)

        freqY_base = 0.8 + 6.0 * met_public + \
            0.2 * osc(0.6, 1.5) + 0.15 * osc2(0.3)
        freqY = clamp(freqY_base, 0.5, 8.0)

        zAmp_base = 0.05 + 1.3 * met_susp + \
            0.3 * osc(2.0, 1.2) + 0.2 * osc2(1.1)
        zAmp = clamp(zAmp_base, 0.03, 1.6)

        twist_base = 0.3 + 3.0 * met_devices + \
            0.4 * osc(1.5, 1.5) + 0.3 * osc2(0.9)
        twist = clamp(twist_base, 0.2, 4.0)

        if self.overrides.get("ampY") is not None:
            ampY = self.overrides["ampY"]
        if self.overrides.get("freqY") is not None:
            freqY = self.overrides["freqY"]
        if self.overrides.get("zAmp") is not None:
            zAmp = self.overrides["zAmp"]
        if self.overrides.get("twist") is not None:
            twist = self.overrides["twist"]
        if self.overrides.get("hue") is not None:
            hue = clamp01(self.overrides["hue"])

        ampY = _fval(ampY, 0.0) * _fval(self.sens["ampY"], 1.0) / 25.0
        zAmp = _fval(zAmp, 0.0) * _fval(self.sens["zAmp"], 1.0) / 25.0
        twist = _fval(twist, 0.0) * _fval(self.sens["twist"], 1.0) / 20.0
        freqY = 1.0 + (_fval(freqY, 1.0) - 1.0) * \
            _fval(self.sens["freqY"], 1.0) / 20.0

        ampY = max(0.1, ampY)
        zAmp = max(0.05, zAmp)
        twist = max(0.25, twist)
        freqY = max(0.3, freqY)

        risk_base = (met_susp * 0.4 + met_risky * 0.3 +
                     met_public * 0.2 + met_total * 0.1)
        risk = clamp01(risk_base + 0.2 * osc(0.3) + 0.1 * osc2(0.5))

        with self.lock:
            prev = self.params_global
            s = self.smooth

            self.params_global = dict(
                ampY=_lerp(prev.get("ampY", 0.35), ampY, s),
                freqY=_lerp(prev.get("freqY", 1.0), freqY, s),
                zAmp=_lerp(prev.get("zAmp", 0.25), zAmp, s),
                twist=_lerp(prev.get("twist", 1.0), twist, s),
                hue=_lerp(prev.get("hue", 0.0), hue, s),
            )

            self.stats_global = dict(
                total_conns=total,
                public_conns=public_conns,
                suspicious_conns=susp_conns,
                devices=n_devices,
                risky_open_ports=risky_open,
                risk=risk
            )

        by_proc = {}
        for proc, d in agg.items():
            t_ = d["total"]
            pub = d["public"]
            susp = d["susp"]
            rkp = risky_by_proc.get(proc, 0)

            p_amp = 0.15 + 0.9 * clamp01(pub / 15.0)
            p_freq = 0.8 + 4.0 * clamp01(susp / 3.0)
            p_zamp = 0.1 + 0.8 * clamp01(rkp / 5.0)
            p_twst = 0.5 + 2.5 * clamp01((t_ > 0) + (rkp > 0))
            p_risk = clamp01(0.5 * clamp01(susp/2.0) + 0.4 *
                             clamp01(rkp/4.0) + 0.1 * clamp01(pub/max(t_, 1)))

            by_proc[proc] = dict(
                total=t_, public=pub, susp=susp, risky_open=rkp,
                params=dict(ampY=p_amp, freqY=p_freq,
                            zAmp=p_zamp, twist=p_twst, hue=p_risk)
            )

        with self.lock:
            self.by_proc = by_proc
            self.ports_count = ports_count

        now = time.time()
        if now - self._last_print > 2.0:
            self._last_print = now
            pg = self.params_global
            dprint(f"[Metrics] Conn: T={total} P={public_conns} S={susp_conns} | "
                   f"Params: A={pg['ampY']:.2f} F={pg['freqY']:.2f} Z={pg['zAmp']:.2f} T={pg['twist']:.2f} H={pg['hue']:.2f}")

    def top_processes(self, k=4):
        with self.lock:
            items = sorted(self.by_proc.items(),
                           key=lambda kv: kv[1]["total"], reverse=True)
        return items[:k]

    def top_ports(self, k=6):
        with self.lock:
            return self.ports_count.most_common(k)

    def params_global_copy(self):
        with self.lock:
            return self.params_global.copy(), self.stats_global.copy()

    def _loop(self):
        self._compute_from_payloads(None, None)
        while not self._stop:
            conns = self._fetch_json("/connections.json")
            devs = self._fetch_json("/devices.json")
            if conns is not None or devs is not None:
                self._compute_from_payloads(conns, devs)
            # Update scan status hint periodically
            if self.scan_status.get("active"):
                self.scan_status["last_message"] = "Scan en cours…"
            time.sleep(self.period)


class HudTexture:
    def __init__(self, device):
        self.device = device
        self.loader = mtk.MTKTextureLoader.alloc().initWithDevice_(device)
        self.tex = None
        self.size_px = (0, 0)
        self.last_txt = ""
        self.last_build = 0.0
        self.max_w = 1024
        self.max_h = 256
        self._progress = None  # 0.0..1.0 or None

    def _build_image(self, text: str):
        W, H = self.max_w, self.max_h
        img = NSImage.alloc().initWithSize_((W, H))
        img.lockFocus()
        try:
            # Fond semi-transparent - CORRECTION: Utilisation correcte de NSRectFill
            NSColor.colorWithSRGBRed_green_blue_alpha_(
                0.0, 0.0, 0.0, 0.7).set()
            NSRectFill(NSMakeRect(0, 0, W, H))

            try:
                font = NSFont.monospacedSystemFontOfSize_weight_(12.0, 0.5)
            except Exception:
                font = NSFont.userFixedPitchFontOfSize_(12.0)

            style = NSMutableParagraphStyle.alloc().init()
            style.setLineBreakMode_(0)

            attrs = {
                NSFontAttributeName: font,
                NSForegroundColorAttributeName: NSColor.colorWithSRGBRed_green_blue_alpha_(0.9, 1.0, 0.9, 0.95),
                NSParagraphStyleAttributeName: style,
            }

            attributed = NSAttributedString.alloc().initWithString_attributes_(text, attrs)
            attributed.drawInRect_(((8.0, H-8.0-110.0), (W-16.0, 110.0)))

            # Bar de progression optionnelle (bas gauche)
            if self._progress is not None:
                prog = max(0.0, min(1.0, float(self._progress)))
                bar_w = W - 16.0
                bar_h = 10.0
                x = 8.0
                y = 12.0
                # fond
                NSColor.colorWithSRGBRed_green_blue_alpha_(
                    0.2, 0.25, 0.35, 0.6).set()
                NSRectFill(NSMakeRect(x, y, bar_w, bar_h))
                # rempli
                NSColor.colorWithSRGBRed_green_blue_alpha_(
                    0.35, 0.7, 1.0, 0.95).set()
                NSRectFill(NSMakeRect(x, y, bar_w * prog, bar_h))
        finally:
            img.unlockFocus()
        return img, (W, 120)

    def update(self, text: str, progress: Optional[float] = None):
        # Store progress (optional)
        self._progress = progress
        if text == self.last_txt and (time.time() - self.last_build) < 0.25 and (self._progress is None):
            return
        try:
            img, size = self._build_image(text)
            tiff = img.TIFFRepresentation()
            if tiff is None:
                return
            bmp = NSBitmapImageRep.imageRepWithData_(tiff)
            if bmp is None:
                return
            png = bmp.representationUsingType_properties_(
                NSBitmapImageFileTypePNG, {})
            if png is None:
                return
            opts = {mtk.MTKTextureLoaderOptionSRGB: True}
            res = self.loader.newTextureWithData_options_error_(
                png, opts, None)
            tex, err = (res if isinstance(res, tuple) else (res, None))
            if err is not None or tex is None:
                return
            self.tex = tex
            self.size_px = size
            self.last_txt = text
            self.last_build = time.time()
        except Exception as e:
            dprint(f"[HUD] Error updating texture: {e}")


class Renderer(NSObject):
    MAX_RIBBONS = 4
    MAX_BUFFERS_IN_FLIGHT = 3  # Triple buffering

    def init(self):
        self = objc.super(Renderer, self).init()
        if self is None:
            return None

        self.device = mtl.MTLCreateSystemDefaultDevice()
        self.queue = self.device.newCommandQueue()
        dprint(f"[MTL] Device: {self.device.name()}")

        # Système de synchronisation
        self._in_flight_semaphore = threading.Semaphore(
            self.MAX_BUFFERS_IN_FLIGHT)
        self._current_buffer_index = 0

        # Fenêtre
        win_frame = NSMakeRect(100.0, 100.0, 1100.0, 760.0)
        self.window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            win_frame,
            NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable,
            NSBackingStoreBuffered, False
        )
        self.window.setTitle_(
            "3D Network Ribbons — Synchronized Metal Rendering")

        # Vue Metal
        content_bounds = (
            (0.0, 0.0), (win_frame.size.width, win_frame.size.height))
        self.view = mtk.MTKView.alloc().initWithFrame_device_(content_bounds, self.device)
        self.view.setAutoresizingMask_(2 | 16)
        self.view.setColorPixelFormat_(mtl.MTLPixelFormatBGRA8Unorm_sRGB)
        self.view.setDepthStencilPixelFormat_(mtl.MTLPixelFormatDepth32Float)
        self.view.setSampleCount_(4)
        self.view.setPreferredFramesPerSecond_(60)
        self.view.setClearColor_(mtl.MTLClearColorMake(0.02, 0.02, 0.03, 1.0))
        self.view.setPaused_(False)
        self.view.setEnableSetNeedsDisplay_(False)
        self.view.setDelegate_(self)

        self.window.setContentView_(self.view)
        self.window.makeKeyAndOrderFront_(None)
        try:
            NSApp.activateIgnoringOtherApps_(True)
        except Exception:
            pass

        self.showAxes = True
        self.showHUD = True

        def handler(ev, self=self):
            try:
                if ev.type() == NSEventTypeKeyDown:
                    ch = str(ev.characters()).lower()
                    if ch == "a":
                        self.showAxes = not self.showAxes
                        dprint(f"[Key] Axes: {self.showAxes}")
                        return None
                    if ch == "h":
                        self.showHUD = not self.showHUD
                        dprint(f"[Key] HUD: {self.showHUD}")
                        return None
            except Exception:
                pass
            return ev

        self._keyMon = NSEvent.addLocalMonitorForEventsMatchingMask_handler_(
            1 << 10, handler)

        # Compilation des shaders
        lib_res = self.device.newLibraryWithSource_options_error_(
            MSL_SOURCE, None, None)
        lib, err = (lib_res if isinstance(lib_res, tuple) else (lib_res, None))
        if err is not None or lib is None:
            raise RuntimeError(f"MSL compilation failed: {err}")

        # Pipelines
        cp_res = self.device.newComputePipelineStateWithFunction_error_(
            lib.newFunctionWithName_("make_ribbon"), None)
        self.computePSO, cp_err = (cp_res if isinstance(
            cp_res, tuple) else (cp_res, None))
        if cp_err is not None or self.computePSO is None:
            raise RuntimeError(f"Compute pipeline failed: {cp_err}")

        rpd = mtl.MTLRenderPipelineDescriptor.alloc().init()
        rpd.setVertexFunction_(lib.newFunctionWithName_("vtx_main"))
        rpd.setFragmentFunction_(lib.newFunctionWithName_("frag_main"))
        rpd.colorAttachments().objectAtIndexedSubscript_(
            0).setPixelFormat_(self.view.colorPixelFormat())
        rpd.setDepthAttachmentPixelFormat_(self.view.depthStencilPixelFormat())
        rpd.setSampleCount_(self.view.sampleCount())
        rp_res = self.device.newRenderPipelineStateWithDescriptor_error_(
            rpd, None)
        self.ribbonsPSO, rp_err = (rp_res if isinstance(
            rp_res, tuple) else (rp_res, None))
        if rp_err is not None or self.ribbonsPSO is None:
            raise RuntimeError(f"Ribbons pipeline failed: {rp_err}")

        # États de depth
        dsd = mtl.MTLDepthStencilDescriptor.alloc().init()
        dsd.setDepthCompareFunction_(mtl.MTLCompareFunctionLess)
        dsd.setDepthWriteEnabled_(True)
        self.depthState = self.device.newDepthStencilStateWithDescriptor_(dsd)

        dsdHUD = mtl.MTLDepthStencilDescriptor.alloc().init()
        dsdHUD.setDepthCompareFunction_(mtl.MTLCompareFunctionAlways)
        dsdHUD.setDepthWriteEnabled_(False)
        self.depthStateHUD = self.device.newDepthStencilStateWithDescriptor_(
            dsdHUD)

        # Pipeline HUD
        hudpd = mtl.MTLRenderPipelineDescriptor.alloc().init()
        hudpd.setVertexFunction_(lib.newFunctionWithName_("hud_vtx"))
        hudpd.setFragmentFunction_(lib.newFunctionWithName_("hud_frag"))
        hudpd.setSampleCount_(self.view.sampleCount())
        hudpd.setDepthAttachmentPixelFormat_(
            self.view.depthStencilPixelFormat())
        ca = hudpd.colorAttachments().objectAtIndexedSubscript_(0)
        ca.setPixelFormat_(self.view.colorPixelFormat())
        ca.setBlendingEnabled_(True)
        ca.setSourceRGBBlendFactor_(mtl.MTLBlendFactorSourceAlpha)
        ca.setDestinationRGBBlendFactor_(mtl.MTLBlendFactorOneMinusSourceAlpha)
        ca.setSourceAlphaBlendFactor_(mtl.MTLBlendFactorSourceAlpha)
        ca.setDestinationAlphaBlendFactor_(
            mtl.MTLBlendFactorOneMinusSourceAlpha)
        hud_res = self.device.newRenderPipelineStateWithDescriptor_error_(
            hudpd, None)
        self.hudPSO, hud_err = (hud_res if isinstance(
            hud_res, tuple) else (hud_res, None))
        if hud_err is not None or self.hudPSO is None:
            raise RuntimeError(f"HUD pipeline failed: {hud_err}")

        # Sampler HUD
        ss = mtl.MTLSamplerDescriptor.alloc().init()
        ss.setMinFilter_(mtl.MTLSamplerMinMagFilterLinear)
        ss.setMagFilter_(mtl.MTLSamplerMinMagFilterLinear)
        ss.setSAddressMode_(mtl.MTLSamplerAddressModeClampToEdge)
        ss.setTAddressMode_(mtl.MTLSamplerAddressModeClampToEdge)
        self.hudSampler = self.device.newSamplerStateWithDescriptor_(ss)

        # Buffers de géométrie avec triple buffering
        self.N = 1024
        self.N2 = self.N * 2

        # Initialisation des buffers multiples
        self.ribbonPos = []
        self.ribbonCol = []
        for buffer_index in range(self.MAX_BUFFERS_IN_FLIGHT):
            pos_buffers = []
            col_buffers = []
            for _ in range(self.MAX_RIBBONS):
                pos_buffers.append(self.device.newBufferWithLength_options_(
                    self.N2*3*4, mtl.MTLResourceStorageModeShared))
                col_buffers.append(self.device.newBufferWithLength_options_(
                    self.N2*3*4, mtl.MTLResourceStorageModeShared))
            self.ribbonPos.append(pos_buffers)
            self.ribbonCol.append(col_buffers)

        # Axes
        axes = [-1.4, 0, 0, 1.4, 0, 0,   0, -1.2,
                0, 0, 1.2, 0,   0, 0, -1.2, 0, 0, 1.2]
        colors = [1, 0, 0, 1, 0, 0,       0, 1,
                  0, 0, 1, 0,       0, 0, 1, 0, 0, 1]
        self.axisPos = self.device.newBufferWithBytes_length_options_(
            struct.pack(f"{len(axes)}f", *axes), len(axes)*4, mtl.MTLResourceStorageModeShared)
        self.axisCol = self.device.newBufferWithBytes_length_options_(
            struct.pack(f"{len(colors)}f", *colors), len(colors)*4, mtl.MTLResourceStorageModeShared)

        # Initialisation
        self.t0 = time.time()
        self.cam_theta = 0.9
        self.cam_phi = 0.7
        self.cam_dist = 3.2
        self.cam_auto_rotate = True

        base_url = os.environ.get("NM_BASE_URL", "http://127.0.0.1:8000")
        dprint(f"[Metrics] Using base URL: {base_url}")
        self.metrics = MetricsSampler(base_url=base_url, period_s=0.1)
        self.hudtex = HudTexture(self.device)

        self.hudVB = self.device.newBufferWithLength_options_(
            16*4, mtl.MTLResourceStorageModeShared)
        return self

    def mtkView_drawableSizeWillChange_(self, view, size):
        dprint(f"[View] Resized to {size.width}x{size.height}")

    def _hud_text(self, stats, top_ports, top_procs):
        def fmt_ports(pp):
            return ", ".join(f"{p}:{c}" for p, c in pp) if pp else "—"

        def fmt_procs(tp):
            return " | ".join(f"{name}(T={d['total']},S={d['susp']})" for name, d in tp[:2]) if tp else "—"

        Pg, _ = self.metrics.params_global_copy() if hasattr(self, 'metrics') else ({}, {})
        msg = self.metrics.scan_status.get('last_message') if hasattr(
            self.metrics, 'scan_status') else ''
        line0 = f"Conns: {stats.get('total_conns', '?')}  Public: {stats.get('public_conns', '?')}  " \
            f"Susp: {stats.get('suspicious_conns', '?')}  Risk: {stats.get('risk', 0):.2f}"
        line1 = f"Params: A={Pg.get('ampY', '?'):.2f} F={Pg.get('freqY', '?'):.2f} Z={Pg.get('zAmp', '?'):.2f} T={Pg.get('twist', '?'):.2f}"
        line2 = f"Ports: {fmt_ports(top_ports)}"
        line3 = f"Processes: {fmt_procs(top_procs)}"
        line4 = (f"Scan: {msg}" if msg else "")
        return "\n".join([line0, line1, line2, line3, line4])

    def _update_hud_texture_and_quad(self, text):
        self.hudtex.update(text)
        if not self.hudtex.tex or not self.showHUD:
            return False

        vw = float(self.view.drawableSize().width)
        vh = float(self.view.drawableSize().height)
        ox, oy = 12.0, 12.0
        tw, th = float(self.hudtex.size_px[0]), float(self.hudtex.size_px[1])

        x0 = -1.0 + 2.0 * (ox / max(vw, 1.0))
        y0 = 1.0 - 2.0 * (oy / max(vh, 1.0))
        x1 = -1.0 + 2.0 * ((ox + tw) / max(vw, 1.0))
        y1 = 1.0 - 2.0 * ((oy + th) / max(vh, 1.0))

        vMax = th / float(self.hudtex.max_h)
        verts = [
            x0, y0, 0.0, vMax,
            x1, y0, 1.0, vMax,
            x0, y1, 0.0, 0.0,
            x1, y1, 1.0, 0.0,
        ]
        data = struct.pack("16f", *verts)
        self.hudVB = self.device.newBufferWithBytes_length_options_(
            data, len(data), mtl.MTLResourceStorageModeShared)
        return True

    def drawInMTKView_(self, view):
        # Attendre qu'un buffer soit disponible
        self._in_flight_semaphore.acquire()

        try:
            t = float(time.time() - self.t0)
            Pg, Sg = self.metrics.params_global_copy()
            top_procs = self.metrics.top_processes(self.MAX_RIBBONS)
            top_ports = self.metrics.top_ports(6)

            # Rotation automatique de la caméra
            if self.cam_auto_rotate:
                self.cam_theta += 0.002
                self.cam_phi = 0.7 + 0.1 * math.sin(t * 0.1)

            # Progress proxy: map 'risk' to a UI progress for demo
            risk = float(Sg.get('risk', 0.0)) if isinstance(Sg, dict) else 0.0
            hud_txt = self._hud_text(Sg, top_ports, top_procs)
            self.hudtex.update(hud_txt, progress=risk)
            self._update_hud_texture_and_quad(hud_txt)

            cmd = self.queue.commandBuffer()

            # Gestion du triple buffering
            self._current_buffer_index = (
                self._current_buffer_index + 1) % self.MAX_BUFFERS_IN_FLIGHT
            current_pos_buffers = self.ribbonPos[self._current_buffer_index]
            current_col_buffers = self.ribbonCol[self._current_buffer_index]

            n_buf = self.device.newBufferWithBytes_length_options_(
                struct.pack("I", self.N), 4, mtl.MTLResourceStorageModeShared)
            t_buf = self.device.newBufferWithBytes_length_options_(
                struct.pack("f", t), 4, mtl.MTLResourceStorageModeShared)

            bases = [-0.6, -0.2, 0.2, 0.6]
            base_thick = 0.025
            used = max(1, min(self.MAX_RIBBONS, len(top_procs)))

            # Compute passes pour chaque ruban
            for i in range(used):
                if top_procs:
                    _, d = top_procs[i]
                    Pp = d.get("params", {})
                    ampY = _fval(Pp.get("ampY"), 0.35)
                    freqY = _fval(Pp.get("freqY"), 1.0)
                    zAmp = _fval(Pp.get("zAmp"), 0.25)
                    twist = _fval(Pp.get("twist"), 1.0)
                    hue = _fval(Pp.get("hue"), 0.0)
                else:
                    ampY = _fval(Pg.get("ampY"), 0.35)
                    freqY = _fval(Pg.get("freqY"), 1.0)
                    zAmp = _fval(Pg.get("zAmp"), 0.25)
                    twist = _fval(Pg.get("twist"), 1.0)
                    hue = _fval(Pg.get("hue"), 0.0)

                hue = max(0.0, min(1.0, hue))
                thickness = max(0.01, base_thick * (0.7 + 0.8 * hue))

                params_buf = self.device.newBufferWithBytes_length_options_(
                    struct.pack("8f", ampY, freqY, zAmp, twist,
                                hue, thickness, bases[i], t),
                    8*4, mtl.MTLResourceStorageModeShared)

                ce = cmd.computeCommandEncoder()
                ce.setComputePipelineState_(self.computePSO)
                ce.setBuffer_offset_atIndex_(current_pos_buffers[i], 0, 0)
                ce.setBuffer_offset_atIndex_(n_buf, 0, 1)
                ce.setBuffer_offset_atIndex_(t_buf, 0, 2)
                ce.setBuffer_offset_atIndex_(current_col_buffers[i], 0, 3)
                ce.setBuffer_offset_atIndex_(params_buf, 0, 4)
                tg = 128
                groups = (self.N + tg - 1) // tg
                ce.dispatchThreadgroups_threadsPerThreadgroup_(
                    (groups, 1, 1), (tg, 1, 1))
                ce.endEncoding()

            rpd = view.currentRenderPassDescriptor()
            if rpd is None:
                cmd.commit()
                return

            enc = cmd.renderCommandEncoderWithDescriptor_(rpd)

            # Matrices de vue et projection
            w = float(view.drawableSize().width)
            h = float(view.drawableSize().height)
            aspect = w / max(h, 1.0)

            def mat4_perspective(fovy, aspect, near, far):
                f = 1.0 / math.tan(fovy / 2.0)
                return [
                    f/aspect, 0, 0, 0,
                    0, f, 0, 0,
                    0, 0, (far+near)/(near-far), -1,
                    0, 0, (2*far*near)/(near-far), 0
                ]

            def mat4_lookat(eye, center, up):
                fx, fy, fz = [center[i] - eye[i] for i in range(3)]
                rlf = 1.0 / math.sqrt(fx*fx + fy*fy + fz*fz)
                fx *= rlf
                fy *= rlf
                fz *= rlf
                sx = fy*up[2] - fz*up[1]
                sy = fz*up[0] - fx*up[2]
                sz = fx*up[1] - fy*up[0]
                rls = 1.0 / math.sqrt(sx*sx + sy*sy + sz*sz)
                sx *= rls
                sy *= rls
                sz *= rls
                ux = sy*fz - sz*fy
                uy = sz*fx - sx*fz
                uz = sx*fy - sy*fx
                return [
                    sx, sy, sz, 0,
                    ux, uy, uz, 0,
                    -fx, -fy, -fz, 0,
                    0, 0, 0, 1
                ]

            # Caméra
            theta, phi, dist = self.cam_theta, self.cam_phi, self.cam_dist
            eye = [dist*math.sin(theta)*math.cos(phi), dist *
                   math.sin(phi), dist*math.cos(theta)*math.cos(phi)]
            center = [0, 0, 0]
            up = [0, 1, 0]
            view_mtx = mat4_lookat(eye, center, up)
            proj_mtx = mat4_perspective(math.radians(55), aspect, 0.1, 100.0)

            def mat4_mult(a, b):
                return [sum(a[k + 4*row] * b[col + 4*k] for k in range(4)) for row in range(4) for col in range(4)]
            mvp = mat4_mult(proj_mtx, view_mtx)
            mvp_buf = self.device.newBufferWithBytes_length_options_(
                struct.pack("16f", *mvp), 16*4, mtl.MTLResourceStorageModeShared)

            # Rendu des rubans
            enc.setDepthStencilState_(self.depthState)
            enc.setRenderPipelineState_(self.ribbonsPSO)
            for i in range(used):
                enc.setVertexBuffer_offset_atIndex_(
                    current_pos_buffers[i], 0, 0)
                enc.setVertexBuffer_offset_atIndex_(mvp_buf, 0, 1)
                enc.setVertexBuffer_offset_atIndex_(
                    current_col_buffers[i], 0, 2)
                enc.drawPrimitives_vertexStart_vertexCount_(
                    mtl.MTLPrimitiveTypeTriangleStrip, 0, self.N2)

            # Axes
            if self.showAxes:
                enc.setVertexBuffer_offset_atIndex_(self.axisPos, 0, 0)
                enc.setVertexBuffer_offset_atIndex_(mvp_buf, 0, 1)
                enc.setVertexBuffer_offset_atIndex_(self.axisCol, 0, 2)
                enc.drawPrimitives_vertexStart_vertexCount_(
                    mtl.MTLPrimitiveTypeLine, 0, 6)

            # HUD
            if self.showHUD and self.hudtex.tex:
                enc.setDepthStencilState_(self.depthStateHUD)
                enc.setRenderPipelineState_(self.hudPSO)
                enc.setVertexBuffer_offset_atIndex_(self.hudVB, 0, 0)
                enc.setFragmentTexture_atIndex_(self.hudtex.tex, 0)
                enc.setFragmentSamplerState_atIndex_(self.hudSampler, 0)
                enc.drawPrimitives_vertexStart_vertexCount_(
                    mtl.MTLPrimitiveTypeTriangleStrip, 0, 4)

            enc.endEncoding()

            # Gestionnaire de completion pour la synchronisation
            def completion_handler(_):
                self._in_flight_semaphore.release()
            cmd.addCompletedHandler_(completion_handler)

            if view.currentDrawable() is not None:
                cmd.presentDrawable_(view.currentDrawable())
            cmd.commit()

        except Exception as e:
            self._in_flight_semaphore.release()
            dprint(f"[RENDER ERROR] {e}")
            import traceback
            traceback.print_exc()


class App(NSObject):
    def run(self):
        app = NSApplication.sharedApplication()
        self.renderer = Renderer.alloc().init()
        dprint("[App] Starting NSApplication")
        app.run()


def main():
    App.alloc().init().run()


if __name__ == "__main__":
    main()
