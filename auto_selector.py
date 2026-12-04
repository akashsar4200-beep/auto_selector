import os
os.environ["QT_LOGGING_RULES"] = "qt.qpa.*=false"

import sys
import ctypes
import asyncio
import re
import pyperclip
import pyautogui
import winocr
from PyQt6 import QtWidgets, QtCore, QtGui


class HighlightOverlay(QtWidgets.QWidget):
    def __init__(self, rects):
        super().__init__()
        self.setWindowFlags(
            QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowTransparentForInput
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        screens = QtWidgets.QApplication.screens()
        total_rect = screens[0].geometry()
        for s in screens[1:]:
            total_rect = total_rect.united(s.geometry())
        self.setGeometry(total_rect)

        self.total_rect = total_rect
        self.rects = rects

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform == "win32":
            try:
                GWL_EXSTYLE = -20
                WS_EX_TRANSPARENT = 0x00000020
                WS_EX_LAYERED = 0x00080000
                WS_EX_NOACTIVATE = 0x08000000
                user32 = ctypes.windll.user32
                user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
                user32.GetWindowLongW.restype = ctypes.c_long
                user32.SetWindowLongW.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_int,
                    ctypes.c_long,
                ]
                user32.SetWindowLongW.restype = ctypes.c_long
                hwnd = int(self.winId())
                ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                user32.SetWindowLongW(
                    hwnd,
                    GWL_EXSTYLE,
                    ex_style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE,
                )
            except Exception:
                pass

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)

        brush = QtGui.QBrush(QtGui.QColor(255, 235, 59, 100))
        pen = QtGui.QPen(QtGui.QColor(244, 67, 54), 2)
        painter.setBrush(brush)
        painter.setPen(pen)

        primary = QtWidgets.QApplication.primaryScreen()
        dpr = primary.devicePixelRatio() if primary else 1.0
        origin_x = (primary.geometry().x() if primary else 0) - self.total_rect.x()
        origin_y = (primary.geometry().y() if primary else 0) - self.total_rect.y()

        for r in self.rects:
            x = int(round(r["x"] / dpr)) + origin_x
            y = int(round(r["y"] / dpr)) + origin_y
            w = int(round(r["w"] / dpr))
            h = int(round(r["h"] / dpr))
            painter.drawRect(x, y, w, h)


class FinderWorker(QtCore.QThread):
    finished_signal = QtCore.pyqtSignal(list)
    status_signal = QtCore.pyqtSignal(str)

    def __init__(self, target_texts):
        super().__init__()
        self.target_texts = target_texts

    def run(self):
        self.status_signal.emit("...")
        found_rects = []
        seen = set()
        try:
            screenshot = pyautogui.screenshot()
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            ocr_result = loop.run_until_complete(
                winocr.recognize_pil(screenshot, lang="en")
            )
            loop.close()

            if ocr_result and hasattr(ocr_result, "lines"):
                for line in ocr_result.lines:
                    words = getattr(line, "words", [])
                    word_entries = []
                    for w in words:
                        word_text_lower = getattr(w, "text", "").strip().lower()
                        rect = getattr(w, "bounding_rect", None) or getattr(
                            w, "rect", None
                        )
                        if word_text_lower and rect is not None:
                            word_entries.append((word_text_lower, rect))
                    if not word_entries:
                        continue

                    parts = []
                    word_spans = []
                    cursor = 0
                    for idx, (w_txt, w_rect) in enumerate(word_entries):
                        if idx > 0:
                            parts.append(" ")
                            cursor += 1
                        start_idx = cursor
                        parts.append(w_txt)
                        cursor += len(w_txt)
                        word_spans.append((start_idx, cursor, w_rect))
                    line_text = "".join(parts)

                    for target in self.target_texts:
                        target_norm = re.sub(r"\s+", " ", target.strip().lower())
                        if not target_norm:
                            continue

                        prefix = (
                            r"(?<!\w)"
                            if (target_norm[0].isalnum() or target_norm[0] == "_")
                            else r"(?<!\S)"
                        )
                        suffix = (
                            r"(?!\w)"
                            if (target_norm[-1].isalnum() or target_norm[-1] == "_")
                            else r"(?!\S)"
                        )
                        pattern = prefix + re.escape(target_norm) + suffix

                        for match in re.finditer(pattern, line_text):
                            matched_rects = [
                                rect
                                for start, end, rect in word_spans
                                if end > match.start() and start < match.end()
                            ]
                            if not matched_rects:
                                continue

                            bx = int(min(getattr(r, "x", 0) for r in matched_rects))
                            by = int(min(getattr(r, "y", 0) for r in matched_rects))
                            right = int(
                                max(
                                    getattr(r, "x", 0) + getattr(r, "width", 0)
                                    for r in matched_rects
                                )
                            )
                            bottom = int(
                                max(
                                    getattr(r, "y", 0) + getattr(r, "height", 0)
                                    for r in matched_rects
                                )
                            )
                            bw = right - bx
                            bh = bottom - by
                            if bw > 0 and bh > 0:
                                key = (bx, by, bw, bh)
                                if key not in seen:
                                    seen.add(key)
                                    found_rects.append(
                                        {"x": bx, "y": by, "w": bw, "h": bh}
                                    )
        except Exception as e:
            print("Finder Error:", e)

        self.status_signal.emit("FIND")
        self.finished_signal.emit(found_rects)


class MultiFinderBubble(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Tool
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground)
        self.resize(55, 55)
        self.old_pos = None
        self.press_pos = None
        self.bubble_text = "FIND"
        self.worker = None
        self.overlay = None

    def paintEvent(self, event):
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        painter.setBrush(QtGui.QBrush(QtGui.QColor(255, 193, 7)))
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255), 2))
        painter.drawEllipse(4, 4, 46, 46)
        painter.setPen(QtGui.QColor(0, 0, 0))
        painter.setFont(QtGui.QFont("Segoe UI", 9, QtGui.QFont.Weight.Bold))
        painter.drawText(
            self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, self.bubble_text
        )

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            pt = event.globalPosition().toPoint()
            self.old_pos = pt
            self.press_pos = pt
        elif event.button() == QtCore.Qt.MouseButton.RightButton:
            self.clear_overlay()
            QtWidgets.QApplication.quit()

    def mouseMoveEvent(self, event):
        if self.old_pos:
            delta = event.globalPosition().toPoint() - self.old_pos
            self.move(self.pos() + delta)
            self.old_pos = event.globalPosition().toPoint()

    def mouseReleaseEvent(self, event):
        if (
            event.button() == QtCore.Qt.MouseButton.LeftButton
            and self.press_pos is not None
        ):
            if (event.globalPosition().toPoint() - self.press_pos).manhattanLength() < 5:
                self.toggle_highlighting()
            self.old_pos = None
            self.press_pos = None

    def clear_overlay(self):
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.close()
            self.overlay.deleteLater()
            self.overlay = None
        self.bubble_text = "FIND"
        self.update()

    def toggle_highlighting(self):
        if self.overlay is not None:
            self.clear_overlay()
            return
        if self.worker is not None and self.worker.isRunning():
            return
        self.start_highlighting()

    def start_highlighting(self):
        clip_text = pyperclip.paste()
        if not clip_text:
            return
        lines = [line.strip().lower() for line in clip_text.split("\n") if line.strip()]
        targets = []
        for line in lines:
            clean_line = re.sub(r"^(\d+|[a-zA-Z])[\.\-\)]\s*", "", line).strip()
            clean_line = re.sub(r"\s+", " ", clean_line)
            if clean_line:
                targets.append(clean_line)
        if targets:
            self.update_bubble("...")
            self.worker = FinderWorker(targets)
            self.worker.status_signal.connect(self.update_bubble)
            self.worker.finished_signal.connect(self.show_overlay)
            self.worker.start()

    def update_bubble(self, txt):
        self.bubble_text = txt
        self.update()

    def show_overlay(self, rects):
        if self.overlay is not None:
            self.overlay.hide()
            self.overlay.close()
            self.overlay.deleteLater()
            self.overlay = None
        if rects:
            self.overlay = HighlightOverlay(rects)
            self.overlay.show()


if __name__ == "__main__":
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    bubble = MultiFinderBubble()
    bubble.move(400, 120)
    bubble.show()
    sys.exit(app.exec())
