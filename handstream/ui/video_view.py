"""Draws the phone and turns mouse, wheel and keyboard into phone input."""

from __future__ import annotations

import logging
import math
import time
from typing import Callable, Optional

import numpy as np
from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QMatrix3x3,
    QMouseEvent,
    QOpenGLFunctions,
    QPainter,
    QPen,
    QSurfaceFormat,
    QVector2D,
    QWheelEvent,
)
from PySide6.QtOpenGL import (
    QOpenGLFramebufferObject,
    QOpenGLPixelTransferOptions,
    QOpenGLShader,
    QOpenGLShaderProgram,
    QOpenGLTexture,
    QOpenGLVertexArrayObject,
)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from shiboken6 import VoidPtr

from ..backends.base import Button, Contact
from ..core import keymap, ocr
from ..core.perf import perf
from ..core.decoder import VideoFrame
from ..core.geometry import Viewport
from ..core.refine import TILE
from ..core.session import Exact, Quality, Session
from . import theme
from .gestures import PinchGesture, ScrollGesture

logger = logging.getLogger(__name__)

FULL_SCREEN_BACKGROUND = (0.0, 0.0, 0.0)  # pure black around the picture in full screen
_TAP_RADIUS = 22.0  # a fingertip, in window pixels
_TAP_FADE = 0.35  # seconds a lifted finger takes to fade

_TRIANGLE = """#version 330 core
out vec2 uv;
void main() {  // one triangle that covers the whole target
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    uv = p;
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}"""

# Pass 1: video and exact capture, combined at the phone's own resolution. Row 0 is the top.
_COMPOSE = """#version 330 core
in vec2 uv;
out vec4 color;
uniform sampler2D luma, chromaU, chromaV, exact, mask;
uniform int mode;  // 0 video, 1 exact, 2 per tile
uniform vec4 picture;  // where the picture sits in the video frame
uniform vec2 tiles;  // how much of the mask the whole video frame spans
uniform mat3 toRgb;
uniform float blackLevel;
uniform bool p3;

vec3 toLinear(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 toSrgb(vec3 c) { return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }

vec3 video(vec2 at) {
    vec3 yuv = vec3(texture(luma, at).r - blackLevel, texture(chromaU, at).r - 0.50196, texture(chromaV, at).r - 0.50196);
    vec3 rgb = clamp(toRgb * yuv, 0.0, 1.0);
    if (p3) {
        mat3 p3ToSrgb = mat3(1.2249, -0.0420, -0.0197, -0.2247, 1.0419, -0.0786, 0.0, 0.0, 1.0979);
        rgb = toSrgb(clamp(p3ToSrgb * toLinear(rgb), 0.0, 1.0));
    }
    return rgb;
}
void main() {
    vec2 at = picture.xy + uv * picture.zw;
    bool live = mode == 0 || (mode == 2 && texture(mask, at * tiles).r > 0.5);
    color = vec4(live ? video(at) : texelFetch(exact, ivec2(gl_FragCoord.xy), 0).rgb, 1.0);
}"""

# Pass 2: to the window. One to one copies pixels untouched; anything else is a Lanczos resample.
_PRESENT = """#version 330 core
out vec4 color;
uniform sampler2D picture;
uniform vec2 size;       // of the picture, panel orientation
uniform vec4 rect;       // upright picture in the window: x, y from the top, width, height
uniform float windowHeight;
uniform int rotation;

float lanczos(float x) {
    x = abs(x);
    if (x < 1e-4) return 1.0;
    if (x >= 2.0) return 0.0;
    float p = 3.14159265 * x;
    return 2.0 * sin(p) * sin(p * 0.5) / (p * p);
}
void main() {
    vec2 at = (vec2(gl_FragCoord.x, windowHeight - gl_FragCoord.y) - rect.xy) / rect.zw;
    vec2 shown = rect.zw;
    if (rotation == 90) { at = vec2(at.y, 1.0 - at.x); shown = shown.yx; }
    else if (rotation == 180) at = 1.0 - at;
    else if (rotation == 270) { at = vec2(1.0 - at.y, at.x); shown = shown.yx; }
    vec2 texel = at * size;
    vec2 ratio = size / shown;
    ivec2 last = ivec2(size) - 1;
    if (abs(ratio.x - 1.0) < 1e-3) {
        color = vec4(texelFetch(picture, clamp(ivec2(floor(texel)), ivec2(0), last), 0).rgb, 1.0);
        return;
    }
    vec2 width = max(ratio, vec2(1.0));
    ivec2 radius = min(ivec2(ceil(width * 2.0)), ivec2(8));
    ivec2 base = ivec2(floor(texel));
    vec3 sum = vec3(0.0), low = vec3(1.0), high = vec3(0.0);
    float total = 0.0;
    for (int j = -radius.y; j <= radius.y; ++j) {
        float wy = lanczos((float(base.y + j) + 0.5 - texel.y) / width.y);
        if (wy == 0.0) continue;
        for (int i = -radius.x; i <= radius.x; ++i) {
            float w = wy * lanczos((float(base.x + i) + 0.5 - texel.x) / width.x);
            if (w == 0.0) continue;
            vec3 c = texelFetch(picture, clamp(base + ivec2(i, j), ivec2(0), last), 0).rgb;
            sum += c * w;
            total += w;
            if (abs(i) <= 1 && abs(j) <= 1) { low = min(low, c); high = max(high, c); }
        }
    }
    vec3 result = sum / total;
    if (ratio.x < 1.0) result = clamp(result, low, high);  // no halos when enlarging
    color = vec4(clamp(result, 0.0, 1.0), 1.0);
}"""

_MATRICES = {  # (Kr, Kb)
    "601": (0.299, 0.114),
    "709": (0.2126, 0.0722),
    "2020": (0.2627, 0.0593),
}


def yuv_matrix(matrix: str, full_range: bool) -> list[float]:
    """Row-major YUV to RGB."""
    kr, kb = _MATRICES[matrix]
    kg = 1 - kr - kb
    ys = 1.0 if full_range else 255 / 219
    cs = 1.0 if full_range else 255 / 224
    return [
        ys, 0.0, 2 * (1 - kr) * cs,
        ys, -2 * kb * (1 - kb) / kg * cs, -2 * kr * (1 - kr) / kg * cs,
        ys, 2 * (1 - kb) * cs, 0.0,
    ]  # fmt: skip


def default_surface_format() -> QSurfaceFormat:
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSwapInterval(1)
    return fmt


class _Texture:
    """A texture that follows the size of what is uploaded to it."""

    def __init__(self, channels: int, smooth: bool) -> None:
        self._channels = channels
        self._smooth = smooth
        self._texture: Optional[QOpenGLTexture] = None
        self._size = (0, 0)

    def upload(self, data: np.ndarray) -> None:
        height, width = data.shape[:2]
        rgba = self._channels == 4
        if self._texture is None or self._size != (width, height):
            self.destroy()
            t = QOpenGLTexture(QOpenGLTexture.Target.Target2D)
            t.setFormat(
                QOpenGLTexture.TextureFormat.RGBA8_UNorm if rgba else QOpenGLTexture.TextureFormat.R8_UNorm
            )
            t.setSize(width, height)
            t.setMipLevels(1)
            t.allocateStorage()
            f = QOpenGLTexture.Filter.Linear if self._smooth else QOpenGLTexture.Filter.Nearest
            t.setMinMagFilters(f, f)
            t.setWrapMode(QOpenGLTexture.WrapMode.ClampToEdge)
            self._texture, self._size = t, (width, height)
        data = np.ascontiguousarray(data)
        options = QOpenGLPixelTransferOptions()
        options.setAlignment(1)
        pixels = QOpenGLTexture.PixelFormat.RGBA if rgba else QOpenGLTexture.PixelFormat.Red
        self._texture.setData(
            pixels, QOpenGLTexture.PixelType.UInt8, VoidPtr(data.ctypes.data, data.nbytes), options
        )

    def bind(self, unit: int) -> None:
        if self._texture is not None:
            self._texture.bind(unit)

    def destroy(self) -> None:
        if self._texture is not None:
            self._texture.destroy()
            self._texture = None


class Selection:
    """Text being highlighted on a frozen exact capture. Coordinates are upright picture pixels."""

    def __init__(self, exact: Exact, words: list[ocr.Word], size: tuple[int, int]) -> None:
        self.exact = exact
        self.words = words
        self.size = size
        self.anchor: Optional[tuple[float, float]] = None
        self.chosen: list[ocr.Word] = []

    def drag_to(self, point: tuple[float, float]) -> None:
        if self.anchor is None:
            self.anchor = point
        self.chosen = ocr.select(self.words, self.anchor, point)

    def word_at(self, point: tuple[float, float]) -> Optional[ocr.Word]:
        for w in self.words:
            if w.x <= point[0] <= w.x + w.width and w.y <= point[1] <= w.y + w.height:
                return w
        return None


def is_controls_key(key: int, modifiers: Qt.KeyboardModifier, keys_to_phone: bool) -> bool:
    """Esc shows or hides this app's controls; so does H, unless the keyboard is typing on the phone."""
    held = Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier
    held |= Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
    if modifiers & held:
        return False
    return key == Qt.Key.Key_Escape or (key == Qt.Key.Key_H and not keys_to_phone)


class VideoView(QOpenGLWidget):
    paste_requested = Signal()
    select_requested = Signal()
    text_selected = Signal(str)
    selection_ended = Signal()
    shortcut = Signal(int)  # Qt key, pressed with Alt
    controls_toggled = Signal()  # Esc, or H when the keyboard is not typing on the phone
    full_screen_requested = Signal()  # a double click, when clicks are not taps on the phone

    GRIP = 8  # how close to the edge of a borderless window a drag resizes it

    def __init__(self, session: Session) -> None:
        super().__init__()
        self._session = session
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setMinimumSize(160, 200)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        session.frame_ready.connect(self.update)

        self._luma, self._u, self._v = (_Texture(1, True) for _ in range(3))
        self._exact_texture = _Texture(4, False)
        self._mask = _Texture(1, False)
        self._compose: Optional[QOpenGLShaderProgram] = None
        self._present: Optional[QOpenGLShaderProgram] = None
        self._vao: Optional[QOpenGLVertexArrayObject] = None
        self._canvas: Optional[QOpenGLFramebufferObject] = None
        self._gl: Optional[QOpenGLFunctions] = None
        self._shown_frame: Optional[VideoFrame] = None
        self._shown_exact: Optional[Exact] = None
        self._shown_generation = -1
        self._panel: Optional[tuple[int, int]] = None
        self.gl_error = ""

        self.actual_pixels = False
        self.keys_to_phone = True  # typing goes to the phone (cable mode); not over AirPlay
        self.touch_to_phone = True  # clicks are taps on the phone (cable mode); not over AirPlay
        self.frameless = False  # the window has no frame: the picture is where it is moved from
        self._cursor = QPointF()
        self._dragging: Optional[int] = None
        self._held: dict[int, int] = {}
        self._selection: Optional[Selection] = None
        self._select_on_arrival: Optional[QPointF] = None
        self._toast = ""
        self._toast_action: Optional[Callable[[], None]] = None  # what a click on the message does
        self._toast_action_text = ""
        self._toast_box = QRectF()
        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.timeout.connect(self._clear_toast)
        self._theme = theme.DARK
        self._recording = ""  # while recording: how long, shown in the top left corner
        # Show taps: where the phone is being touched, as panel points; a lifted finger fades out.
        self.show_taps = False
        self._taps: dict[int, tuple[float, float, Optional[float]]] = {}  # id -> x, y, when lifted
        self._tap_timer = QTimer(self)
        self._tap_timer.setInterval(16)
        self._tap_timer.timeout.connect(self._fade_taps)
        self._press_timer = QTimer(self)
        self._press_timer.setSingleShot(True)
        self._press_timer.setInterval(650)
        self._press_timer.timeout.connect(self._end_long_press)
        self._long_press: Optional[tuple[float, float]] = None
        self._scroll = ScrollGesture(self._touch, self)
        self._pinch = PinchGesture(self._touch, self)

    # ---- picture ----------------------------------------------------------------------------

    @property
    def panel_size(self) -> Optional[tuple[int, int]]:
        return self._panel

    def upright_size(self) -> Optional[tuple[int, int]]:
        if self._panel is None:
            return None
        w, h = self._panel
        return (h, w) if self._session.rotation in (90, 270) else (w, h)

    def viewport(self) -> Optional[Viewport]:
        """In device pixels, like everything the mouse code compares with it."""
        if self._panel is None:
            return None
        ratio = self.devicePixelRatio()
        window = (self.width() * ratio, self.height() * ratio)
        view = Viewport.fit(window, self._panel, self._session.rotation, self.actual_pixels)
        if not self.actual_pixels:
            return view
        # Larger than the window: the part shown follows the cursor.
        x, y = view.x, view.y
        if view.width > window[0]:
            x = -round((view.width - window[0]) * self._pan(self._cursor.x() / max(1, self.width())))
        if view.height > window[1]:
            y = -round((view.height - window[1]) * self._pan(self._cursor.y() / max(1, self.height())))
        return Viewport(x, y, view.width, view.height, view.rotation)

    @staticmethod
    def _pan(share: float) -> float:
        return min(max((share - 0.1) / 0.8, 0.0), 1.0)

    def initializeGL(self) -> None:
        self._gl = self.context().functions()
        fmt = self.context().format()
        logger.info(
            "OpenGL %d.%d, swap interval %d, screen %.0f Hz, scale %.2f",
            fmt.majorVersion(), fmt.minorVersion(), fmt.swapInterval(),
            self.screen().refreshRate(), self.devicePixelRatio(),
        )
        self._vao = QOpenGLVertexArrayObject(self)
        self._vao.create()
        self._compose = self._program(_COMPOSE)
        self._present = self._program(_PRESENT)
        self._luma.destroy()
        self._shown_frame = self._shown_exact = None
        self._shown_generation = -1
        self._canvas = None

    def _program(self, fragment: str) -> QOpenGLShaderProgram:
        program = QOpenGLShaderProgram(self)
        kinds = QOpenGLShader.ShaderTypeBit
        ok = program.addShaderFromSourceCode(kinds.Vertex, _TRIANGLE)
        ok = ok and program.addShaderFromSourceCode(kinds.Fragment, fragment) and program.link()
        if not ok:
            self.gl_error = program.log()
            logger.error("shader: %s", program.log())
        return program

    def paintGL(self) -> None:
        try:
            self._paint_picture()
        except Exception:
            logger.exception("drawing failed")
        if self._selection is None and not self._toast and not self._taps and not self._recording:
            return
        # Hand QPainter a clean context: it shares this one, and assumes these.
        gl = self._gl
        gl.glUseProgram(0)
        gl.glBindBuffer(0x8892, 0)
        for unit in range(5):
            gl.glActiveTexture(0x84C0 + unit)
            gl.glBindTexture(0x0DE1, 0)
        gl.glActiveTexture(0x84C0)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._paint_overlay(painter)
        painter.end()

    def _paint_picture(self) -> None:
        gl = self._gl
        frame, exact, view, quality = self._session.picture()
        ratio = self.devicePixelRatio()
        width, height = round(self.width() * ratio), round(self.height() * ratio)
        gl.glDisable(0x0BE2)  # GL_BLEND
        gl.glDisable(0x0B71)  # GL_DEPTH_TEST
        gl.glDisable(0x0C11)  # GL_SCISSOR_TEST

        if self._selection is not None:
            exact, mode = self._selection.exact, 1
        elif quality is Quality.SMOOTH or exact is None:
            mode = 0
        elif quality is Quality.EXACT or frame is None:
            mode = 1
        elif view.dirty is None:
            mode = 0
        else:
            mode = 2
        if frame is None and mode != 1:
            self._panel = None
        elif exact is not None and mode != 0:
            self._panel = (exact.image.width(), exact.image.height())
        else:
            rect = exact.rect if exact is not None else self._session.placement(frame)
            self._panel = (round(frame.width * rect[2]), round(frame.height * rect[3]))

        self._clear(gl, width, height)
        if self._panel is None or not (self._compose.isLinked() and self._present.isLinked()):
            return

        if frame is not None and frame is not self._shown_frame and mode != 1:
            for texture, plane in ((self._luma, frame.y), (self._u, frame.u), (self._v, frame.v)):
                texture.upload(plane)
            self._shown_frame = frame
            perf.sample("decoded_to_drawn_ms", (time.monotonic() - frame.time) * 1000)
            perf.count("frames_drawn")
        if exact is not None and exact is not self._shown_exact and mode != 0:
            image = exact.image
            pixels = np.frombuffer(image.constBits(), np.uint8).reshape(image.height(), image.bytesPerLine())
            self._exact_texture.upload(pixels[:, : image.width() * 4].reshape(image.height(), image.width(), 4))
            self._shown_exact = exact
        if mode == 2 and view.generation != self._shown_generation:
            self._mask.upload(view.dirty.astype(np.uint8) * 255)
            self._shown_generation = view.generation

        self._vao.bind()
        pw, ph = self._panel
        if self._canvas is None or (self._canvas.width(), self._canvas.height()) != (pw, ph):
            self._canvas = QOpenGLFramebufferObject(pw, ph)
        self._canvas.bind()
        gl.glViewport(0, 0, pw, ph)
        p = self._compose
        p.bind()
        for unit, (name, texture) in enumerate(
            (
                ("luma", self._luma), ("chromaU", self._u), ("chromaV", self._v),
                ("exact", self._exact_texture), ("mask", self._mask),
            )
        ):  # fmt: skip
            texture.bind(unit)
            p.setUniformValue1i(p.uniformLocation(name), unit)
        p.setUniformValue1i(p.uniformLocation("mode"), mode)
        rect = exact.rect if exact is not None else (self._session.placement(frame) if frame is not None else (0.0, 0.0, 1.0, 1.0))
        p.setUniformValue(p.uniformLocation("picture"), *(float(v) for v in rect))
        if frame is not None:
            p.setUniformValue(
                p.uniformLocation("toRgb"), QMatrix3x3(yuv_matrix(frame.matrix, frame.full_range))
            )
            p.setUniformValue1f(p.uniformLocation("blackLevel"), 0.0 if frame.full_range else 16 / 255)
            p.setUniformValue1i(p.uniformLocation("p3"), int(frame.p3))
            tiles = (
                frame.width / (math.ceil(frame.width / TILE) * TILE),
                frame.height / (math.ceil(frame.height / TILE) * TILE),
            )
            p.setUniformValue(p.uniformLocation("tiles"), QVector2D(*tiles))
        gl.glDrawArrays(0x0004, 0, 3)
        p.release()

        gl.glBindFramebuffer(0x8D40, self.defaultFramebufferObject())
        gl.glViewport(0, 0, width, height)
        view_rect = self.viewport()
        gl.glEnable(0x0C11)
        left, top = max(0, math.floor(view_rect.x)), max(0, math.floor(view_rect.y))
        right = min(width, math.ceil(view_rect.x + view_rect.width))
        bottom = min(height, math.ceil(view_rect.y + view_rect.height))
        gl.glScissor(left, height - bottom, max(0, right - left), max(0, bottom - top))
        p = self._present
        p.bind()
        gl.glActiveTexture(0x84C0)
        gl.glBindTexture(0x0DE1, self._canvas.texture())
        p.setUniformValue1i(p.uniformLocation("picture"), 0)
        p.setUniformValue(p.uniformLocation("size"), QVector2D(pw, ph))
        p.setUniformValue(
            p.uniformLocation("rect"),
            float(view_rect.x), float(view_rect.y), float(view_rect.width), float(view_rect.height),
        )
        p.setUniformValue1f(p.uniformLocation("windowHeight"), float(height))
        p.setUniformValue1i(p.uniformLocation("rotation"), view_rect.rotation)
        gl.glDrawArrays(0x0004, 0, 3)
        p.release()
        gl.glDisable(0x0C11)
        gl.glBindTexture(0x0DE1, 0)
        self._vao.release()

    def background(self) -> tuple[float, float, float]:
        return FULL_SCREEN_BACKGROUND if self.window().isFullScreen() else self._theme.video_background

    def set_theme(self, t: theme.Theme) -> None:
        self._theme = t
        self.update()

    def set_recording(self, text: str) -> None:
        """While recording, how long it has been ("0:42"); empty when not recording."""
        if text != self._recording:
            self._recording = text
            self.update()

    def _clear(self, gl: QOpenGLFunctions, width: int, height: int) -> None:
        gl.glViewport(0, 0, width, height)
        gl.glClearColor(*self.background(), 1.0)
        gl.glClear(0x4000)

    # ---- overlay ------------------------------------------------------------------------------

    def toast(self, message: str, action: Optional[Callable[[], None]] = None, action_text: str = "") -> None:
        """A short message at the bottom. With an action, it says what a click does, and stays longer."""
        self._toast = message
        self._toast_action, self._toast_action_text = action, action_text if action is not None else ""
        self._toast_timer.start(5000 if action is not None else 2600)
        self.update()

    def _clear_toast(self) -> None:
        self._toast = ""
        self._toast_action, self._toast_action_text = None, ""
        self._toast_box = QRectF()
        if self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
            self.unsetCursor()
        self.update()

    def _on_toast(self, position: QPointF) -> bool:
        return self._toast_action is not None and self._toast_box.contains(position)

    def _paint_overlay(self, p: QPainter) -> None:
        if self._selection is not None:
            self._paint_selection(p, self._selection)
        if self._taps:
            self._paint_taps(p)
        if self._recording:
            self._paint_recording(p)
        if self._toast:
            t = self._theme
            font = QFont("Segoe UI")
            font.setPixelSize(13)
            p.setFont(font)
            metrics = QFontMetricsF(font)
            action = f"   {self._toast_action_text}" if self._toast_action_text else ""
            room = self.width() - 60 - metrics.horizontalAdvance(action)
            text = metrics.elidedText(self._toast, Qt.TextElideMode.ElideMiddle, max(40.0, room))
            w = metrics.horizontalAdvance(text + action) + 32
            box = QRectF((self.width() - w) / 2, self.height() - 64, w, 36)
            self._toast_box = box
            background = QColor(t.tip_bg)
            background.setAlpha(240)
            p.setPen(QPen(QColor(t.tip_border), 1))
            p.setBrush(background)
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 18, 18)
            inside = box.adjusted(16, 0, -16, 0)
            p.setPen(QColor(t.text))
            p.drawText(inside, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)
            if action:
                p.setPen(QColor(t.link))
                p.drawText(inside, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, action.strip())

    def _paint_recording(self, p: QPainter) -> None:
        """A red dot and the time, in the top left corner. On this PC only: not in the recording."""
        t = self._theme
        font = QFont("Segoe UI")
        font.setPixelSize(12)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetricsF(font)
        box = QRectF(10, 10, metrics.horizontalAdvance(self._recording) + 34, 24)
        background = QColor(t.tip_bg)
        background.setAlpha(230)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(t.tip_border), 1))
        p.setBrush(background)
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 12, 12)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(t.record))
        p.drawEllipse(QPointF(box.left() + 13, box.center().y()), 4.5, 4.5)
        p.setFont(font)
        p.setPen(QColor(t.text))
        p.drawText(box.adjusted(24, 0, -10, 0), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._recording)
        p.restore()

    # ---- show taps ----

    def _touch(self, contacts: list[Contact]) -> None:
        """Every touch goes to the phone through here, so show taps sees taps, drags, swipes and pinches."""
        if self.show_taps:
            now = time.monotonic()
            for c in contacts:
                self._taps[c.identity] = (c.x, c.y, None if c.touching else now)
            if not self._tap_timer.isActive():
                self._tap_timer.start()
            self.update()
        self._session.touch(contacts)

    def _fade_taps(self) -> None:
        now = time.monotonic()
        for identity, (_x, _y, lifted) in list(self._taps.items()):
            if lifted is not None and now - lifted >= _TAP_FADE:
                del self._taps[identity]
        if not self._taps or all(lifted is None for *_, lifted in self._taps.values()):
            self._tap_timer.stop()
        self.update()

    def clear_taps(self) -> None:
        self._taps.clear()
        self._tap_timer.stop()
        self.update()

    def _paint_taps(self, p: QPainter) -> None:
        view = self.viewport()
        if view is None:
            return
        ratio = self.devicePixelRatio()
        now = time.monotonic()
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        for x, y, lifted in self._taps.values():
            px, py = view.from_panel(x, y)
            centre = QPointF(px / ratio, py / ratio)
            strength = 1.0 if lifted is None else max(0.0, 1.0 - (now - lifted) / _TAP_FADE)
            radius = _TAP_RADIUS * (1.0 if lifted is None else 1.0 + 0.25 * (1.0 - strength))
            # A light ring and a dark ring, so it shows on any picture.
            p.setBrush(QColor(255, 255, 255, round(70 * strength)))
            p.setPen(QPen(QColor(0, 0, 0, round(90 * strength)), 4))
            p.drawEllipse(centre, radius, radius)
            p.setPen(QPen(QColor(255, 255, 255, round(230 * strength)), 2))
            p.drawEllipse(centre, radius, radius)
        p.restore()

    def _paint_selection(self, p: QPainter, selection: Selection) -> None:
        view = self.viewport()
        if view is None:
            return
        ratio = self.devicePixelRatio()
        sx, sy = view.width / selection.size[0] / ratio, view.height / selection.size[1] / ratio
        ox, oy = view.x / ratio, view.y / ratio

        def rect(w: ocr.Word, grow: float = 1.5) -> QRectF:
            return QRectF(ox + w.x * sx, oy + w.y * sy, w.width * sx, w.height * sy).adjusted(
                -grow, -grow, grow, grow
            )

        # Dim everything but the text, so it is plain that this is a frozen, selectable picture.
        p.save()
        p.setPen(Qt.PenStyle.NoPen)
        p.fillRect(QRectF(ox, oy, view.width / ratio, view.height / ratio), QColor(10, 10, 12, 70))
        p.setBrush(QColor(255, 255, 255, 26))
        for w in selection.words:
            p.drawRoundedRect(rect(w), 2, 2)
        chosen = QColor(self._theme.accent)  # the theme's accent, see-through over the phone's words
        chosen.setAlpha(110)
        p.setBrush(chosen)
        # One block per line, so a selection reads as a highlight and not as separate boxes.
        line: Optional[int] = None
        block = QRectF()
        for w in selection.chosen:
            if w.line == line:
                block = block.united(rect(w, 3))
            else:
                if line is not None:
                    p.drawRoundedRect(block, 3, 3)
                line, block = w.line, rect(w, 3)
        if line is not None:
            p.drawRoundedRect(block, 3, 3)
        p.restore()

    # ---- text selection -------------------------------------------------------------------------

    @property
    def selecting(self) -> bool:
        return self._selection is not None or self._select_on_arrival is not None

    def begin_selection(self, exact: Exact, words: list[ocr.Word], size: tuple[int, int]) -> None:
        self._release_everything()
        self._selection = Selection(exact, words, size)
        pressed, self._select_on_arrival = self._select_on_arrival, None
        if pressed is not None and self._dragging == -1:
            self._selection.drag_to(self._selection_point(pressed))
            self._selection.drag_to(self._selection_point(self._cursor))
        self.setCursor(Qt.CursorShape.IBeamCursor)
        self.setFocus()
        self.update()

    def cancel_selection(self) -> None:
        self._select_on_arrival = None
        self._dragging = None
        had = self._selection is not None
        self._selection = None
        self.unsetCursor()
        self.update()
        if had:
            self.selection_ended.emit()

    def select_all(self) -> None:
        if self._selection is not None:
            self._selection.chosen = list(self._selection.words)
            self.update()

    def _selection_point(self, position: QPointF) -> tuple[float, float]:
        view, selection = self.viewport(), self._selection
        if view is None or selection is None:
            return 0.0, 0.0
        ratio = self.devicePixelRatio()
        u, v = view.to_upright(position.x() * ratio, position.y() * ratio)
        return u * selection.size[0], v * selection.size[1]

    def _finish_selection(self) -> None:
        if self._selection is not None and self._selection.chosen:
            self.text_selected.emit(ocr.to_text(self._selection.chosen))
            self.cancel_selection()

    # ---- mouse ----------------------------------------------------------------------------------

    def _panel_point(self, position: QPointF, must_hit: bool) -> Optional[tuple[float, float]]:
        view = self.viewport()
        if view is None:
            return None
        ratio = self.devicePixelRatio()
        x, y = position.x() * ratio, position.y() * ratio
        if must_hit and not view.contains(x, y):
            return None
        return view.to_panel(x, y)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus()
        self._cursor = event.position()
        button = event.button()
        if button == Qt.MouseButton.LeftButton and self._on_toast(event.position()):
            action = self._toast_action
            self._clear_toast()
            if action is not None:
                action()
            return
        if self._selection is not None:
            if button == Qt.MouseButton.LeftButton:
                self._selection.anchor = None
                self._selection.drag_to(self._selection_point(event.position()))
                self._dragging = -1
                self.update()
            else:
                self.cancel_selection()
            return
        if self._move_window(event):
            return
        point = self._panel_point(event.position(), must_hit=True)
        if point is None:
            return
        if button == Qt.MouseButton.LeftButton and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            self._dragging = -1
            self._select_on_arrival = event.position()
            self.select_requested.emit()
        elif button == Qt.MouseButton.LeftButton:
            self._scroll.cancel()
            self._pinch.cancel()
            self._dragging = 0
            self._touch([Contact(0, *point)])
        elif button == Qt.MouseButton.RightButton and self._long_press is None:
            self._scroll.cancel()
            self._long_press = point
            self._touch([Contact(0, *point)])
            self._press_timer.start()
        elif button == Qt.MouseButton.MiddleButton:
            self._session.button(Button.HOME)

    def _move_window(self, event: QMouseEvent) -> bool:
        """A borderless window is moved by dragging the picture (resized from its edges): with a plain
        drag when clicks are not taps on the phone, with Ctrl+drag when they are."""
        if not self.frameless or event.button() != Qt.MouseButton.LeftButton:
            return False
        modifiers = event.modifiers()
        if modifiers & Qt.KeyboardModifier.AltModifier:
            return False
        if self.touch_to_phone and not modifiers & Qt.KeyboardModifier.ControlModifier:
            return False
        handle = self.window().windowHandle()
        if handle is None:
            return False
        edges = self.edges_at(event.position())
        if edges:
            handle.startSystemResize(edges)
        else:
            handle.startSystemMove()
        return True

    def edges_at(self, position: QPointF) -> Qt.Edge:
        edges = Qt.Edge(0)
        if position.x() < self.GRIP:
            edges |= Qt.Edge.LeftEdge
        elif position.x() >= self.width() - self.GRIP:
            edges |= Qt.Edge.RightEdge
        if position.y() < self.GRIP:
            edges |= Qt.Edge.TopEdge
        elif position.y() >= self.height() - self.GRIP:
            edges |= Qt.Edge.BottomEdge
        return edges

    def _show_grip(self, position: QPointF) -> None:
        edges = self.edges_at(position)
        corner = {Qt.Edge.LeftEdge | Qt.Edge.TopEdge, Qt.Edge.RightEdge | Qt.Edge.BottomEdge}
        if not edges:
            self.unsetCursor()
        elif edges in corner:
            self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        elif edges & (Qt.Edge.TopEdge | Qt.Edge.BottomEdge) and edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeBDiagCursor)
        elif edges & (Qt.Edge.LeftEdge | Qt.Edge.RightEdge):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
        else:
            self.setCursor(Qt.CursorShape.SizeVerCursor)

    def _end_long_press(self) -> None:
        point, self._long_press = self._long_press, None
        if point is not None:
            self._touch([Contact(0, *point, touching=False)])

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._cursor = event.position()
        if not event.buttons():
            on_toast = self._on_toast(event.position())
            if on_toast:
                self.setCursor(Qt.CursorShape.PointingHandCursor)
            elif self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
                self.unsetCursor()
        if self.frameless and not self.touch_to_phone and not event.buttons() and self._selection is None:
            self._show_grip(event.position())
        if self._dragging == 0:
            point = self._panel_point(event.position(), must_hit=False)
            if point is not None:
                self._touch([Contact(0, *point)])
        elif self._dragging == -1 and self._selection is not None:
            self._selection.drag_to(self._selection_point(event.position()))
        if self.actual_pixels or self._selection is not None:
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return
        dragging, self._dragging = self._dragging, None
        if dragging == 0:
            point = self._panel_point(event.position(), must_hit=False)
            if point is not None:
                self._touch([Contact(0, *point, touching=False)])
        elif dragging == -1:
            self._finish_selection()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if self._selection is not None:
            word = self._selection.word_at(self._selection_point(event.position()))
            self._selection.chosen = [word] if word is not None else []
            self._finish_selection()
        elif not self.touch_to_phone and event.button() == Qt.MouseButton.LeftButton:
            self.full_screen_requested.emit()
        else:
            self.mousePressEvent(event)  # a double tap is two taps

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._selection is not None:
            return
        view = self.viewport()
        point = self._panel_point(event.position(), must_hit=True)
        if view is None or point is None:
            return
        pixels, angle = event.pixelDelta(), event.angleDelta()
        ratio = self.devicePixelRatio()
        if not pixels.isNull():
            du, dv = pixels.x() * ratio / view.width, pixels.y() * ratio / view.height
        else:
            # A wheel notch moves about as far as a short flick of a finger.
            du, dv = angle.x() / 120 * 0.11, angle.y() / 120 * 0.085
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self._pinch.zoom(point, 1.18 ** ((angle.y() or pixels.y()) / 120))
        else:
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                du, dv = dv, 0.0
            self._scroll.move(point, du, dv, view.rotation)
        event.accept()

    # ---- keyboard ---------------------------------------------------------------------------------

    def event(self, event) -> bool:  # type: ignore[override]
        # Tab belongs to the phone, not to Qt's focus chain.
        if event.type() in (event.Type.KeyPress, event.Type.KeyRelease) and event.key() in (
            Qt.Key.Key_Tab,
            Qt.Key.Key_Backtab,
        ):
            (self.keyPressEvent if event.type() == event.Type.KeyPress else self.keyReleaseEvent)(event)
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            return  # the phone repeats held keys itself
        modifiers = event.modifiers()
        if self._selection is not None:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel_selection()
            elif modifiers & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_A:
                self.select_all()
            elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) or (
                modifiers & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_C
            ):
                self._finish_selection()
            return
        if event.key() == Qt.Key.Key_Alt:
            return  # reserved for this app's own shortcuts
        if event.key() == Qt.Key.Key_F11 or (event.key() == Qt.Key.Key_Escape and self.window().isFullScreen()):
            self.shortcut.emit(event.key())  # Esc leaves full screen
            return
        if is_controls_key(event.key(), modifiers, self.keys_to_phone):
            self.controls_toggled.emit()
            return
        altgr = bool(modifiers & Qt.KeyboardModifier.ControlModifier)
        if modifiers & Qt.KeyboardModifier.AltModifier and not altgr:
            self.shortcut.emit(event.key())
            return
        if modifiers & Qt.KeyboardModifier.ControlModifier and event.key() == Qt.Key.Key_V:
            self.paste_requested.emit()
            return
        usage = keymap.hid_usage(event.nativeScanCode())
        if usage is not None:
            self._held[event.nativeScanCode()] = usage
            self._session.keys(sorted(set(self._held.values())))

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.isAutoRepeat():
            return
        if self._held.pop(event.nativeScanCode(), None) is not None:
            self._session.keys(sorted(set(self._held.values())))

    def press_command(self, usage: int) -> None:
        """Command plus one key, pressed and released."""
        self._held.clear()
        self._session.keys([keymap.LEFT_GUI])
        self._session.keys([keymap.LEFT_GUI, usage])
        self._session.keys([keymap.LEFT_GUI])
        self._session.keys([])

    def focusOutEvent(self, event) -> None:  # type: ignore[override]
        self._release_everything()
        super().focusOutEvent(event)

    def _release_everything(self) -> None:
        """Never leave a finger or a key held down on the phone."""
        if self._held:
            self._held.clear()
            self._session.keys([])
        self._scroll.cancel()
        self._pinch.cancel()
        self._press_timer.stop()
        self._end_long_press()
        if self._dragging == 0:
            point = self._panel_point(self._cursor, must_hit=False)
            self._dragging = None
            if point is not None:
                self._touch([Contact(0, *point, touching=False)])

    def cleanup(self) -> None:
        self.makeCurrent()
        for texture in (self._luma, self._u, self._v, self._exact_texture, self._mask):
            texture.destroy()
        self._canvas = None
        self.doneCurrent()


__all__ = ["VideoView", "default_surface_format"]
