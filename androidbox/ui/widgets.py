import weakref

from PySide6.QtCore import QEvent, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QAbstractButton, QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLayout,
                               QPushButton, QSizePolicy, QToolButton, QToolTip, QVBoxLayout, QWidget)

from .. import native
from ..i18n import N_, _
from . import theme
from .theme import COLORS, ICONS, Fonts

def status_colors():
    return {"on": COLORS["green"], "booting": COLORS["yellow"], "stopping": COLORS["yellow"], "crashed": COLORS["red"]}


STATUS_COLORS = status_colors()


def refresh_colors():
    # Run once the theme is chosen: the other modules hold this same dictionary
    STATUS_COLORS.clear()
    STATUS_COLORS.update(status_colors())


# Widgets whose look is an inline stylesheet, with the function that writes it. Held weakly, so a closed page
# doesn't linger, and the function must not capture the widget (it is handed it instead)
STYLED = weakref.WeakKeyDictionary()


def styled(widget, apply):
    """Run apply(widget) now, and again whenever the theme changes. Read colours from COLORS inside it."""
    STYLED[widget] = apply
    apply(widget)
    return widget


def retheme():
    """Bring every widget that is already on screen into the current theme."""
    refresh_colors()
    for widget, apply in list(STYLED.items()):
        try:
            apply(widget)
        except RuntimeError:
            STYLED.pop(widget, None)
    for widget in QApplication.allWidgets():
        if hasattr(widget, "retheme"):
            widget.retheme()
        widget.update()


def style_title_bar(window):
    if native.WINDOWS:
        native.style_title_bar(window.winId(), QColor(COLORS["sidebar"]))


def corner(radius):
    # The Glitch theme has sharp 3px corners
    return min(radius, 3) if theme.glitched() else radius


def icon_font(size):
    font = QFont(Fonts.icons)
    font.setPixelSize(size)
    return font


def text_font(size, strong=False):
    font = QFont(Fonts.strong if strong else Fonts.text)
    font.setPixelSize(size)
    if strong and Fonts.strong_weight:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def text_width(text, size=14):
    return QFontMetrics(text_font(size)).horizontalAdvance(text)


def glyph_css(size):
    return f'font-family: "{Fonts.icons}"; font-size: {size}px;'


def avatar(text, color, size=40, glyph=False):
    """color is the name of a theme colour, such as "accent", so the badge can follow a theme change."""
    badge = QLabel(text)
    badge.setFixedSize(size, size)
    badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
    badge.setProperty("glyph", glyph)
    recolor(badge, color)
    return badge


def recolor(badge, color, ink=None):
    def apply(badge):
        size = badge.width()
        font = glyph_css(size // 2) if badge.property("glyph") else \
            f'font-family: "{Fonts.strong}"; {Fonts.strong_weight} font-size: {size * 2 // 5}px;'
        ink_color = COLORS[ink or ("on_accent" if color == "accent" else "bright")]
        radius = min(3, size // 4) if theme.glitched() else size // 4
        badge.setStyleSheet(f"background: {COLORS[color]}; color: {ink_color}; border-radius: {radius}px; {font}")

    styled(badge, apply)


SPLIT_NAMES = ("Brand", "Heading", "HeaderTitle")


def label(text="", name=None, wrap=False):
    # These are always split labels, which paint as plain labels unless the Glitch theme is on, so the theme can
    # change while they are showing
    if name in SPLIT_NAMES:
        from .glitch import SplitLabel
        widget = SplitLabel(text)
    else:
        widget = QLabel(text)
    if name:
        widget.setObjectName(name)
    widget.setWordWrap(wrap)
    return widget


def button(text, on_click=None, kind=None, size=None):
    widget = QPushButton(text)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        widget.setProperty("kind", kind)
    if size:
        widget.setProperty("size", size)
    if on_click:
        widget.clicked.connect(on_click)
    return widget


def wrap_button_text(widget, text, width):
    """Sets a button's text, broken onto more lines where it is wider than the room it has. A button can't wrap
    by itself. "  ·  " is where a line breaks first."""
    widget.setText(text)
    if widget.sizeHint().width() <= width:
        return
    metrics = widget.fontMetrics()
    room = width - (widget.sizeHint().width() - metrics.horizontalAdvance(text))
    lines = []
    for part in text.split("  ·  "):
        line = ""
        for word in part.split():
            if line and metrics.horizontalAdvance(f"{line} {word}") > room:
                lines.append(line)
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append(line)
    widget.setText("\n".join(lines))


def fit_placeholder(field, most=380):
    """Widens a text field to show its whole placeholder, so what shares its row moves to the next line. One too
    long even for that is in the tooltip too."""
    field.ensurePolished()
    field.setMinimumWidth(min(field.fontMetrics().horizontalAdvance(field.placeholderText()) + 36, most))
    field.setToolTip(field.placeholderText())


def card(*widgets, spacing=12):
    frame = QFrame()
    frame.setObjectName("Card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 16, 16, 16)
    layout.setSpacing(spacing)
    for widget in widgets:
        layout.addWidget(widget)
    return frame


def divider():
    line = QFrame()
    line.setObjectName("Divider")
    return line


# Qt's "no maximum"
QWIDGETSIZE_MAX = 16777215

# The narrowest a piece of wrapping text is squeezed to before whatever follows it moves to the next line
TEXT_BASIS = 220


class WrapLayout(QLayout):
    """A row that carries on to the next line when it runs out of width, so a language with longer words, or a
    narrow window, never pushes anything off the side. addStretch() works as it does in a QHBoxLayout."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.entries = []
        # How many widgets come before each stretch
        self.stretches = []
        # Widgets that take whatever width their line has left over
        self.filling = []

    def setStretchFactor(self, widget, stretch):
        self.filling.append(widget)
        self.invalidate()

    def addItem(self, item):
        self.entries.append(item)

    def addStretch(self, stretch=1):
        self.stretches.append(len(self.entries))

    def count(self):
        return len(self.entries)

    def itemAt(self, index):
        return self.entries[index] if 0 <= index < len(self.entries) else None

    def takeAt(self, index):
        if not 0 <= index < len(self.entries):
            return None
        self.stretches = [at - 1 if at > index else at for at in self.stretches]
        return self.entries.pop(index)

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        margins = self.contentsMargins()
        inner = width - margins.left() - margins.right()
        lines = self.lines(inner)
        return (sum(height for _, height in lines) + max(len(lines) - 1, 0) * self.spacing()
                + margins.top() + margins.bottom())

    def sizeHint(self):
        # Everything on one line
        sizes = [item.sizeHint() for item in self.entries if not item.isEmpty()]
        margins = self.contentsMargins()
        return QSize(sum(size.width() for size in sizes) + max(len(sizes) - 1, 0) * self.spacing()
                     + margins.left() + margins.right(),
                     max((size.height() for size in sizes), default=0) + margins.top() + margins.bottom())

    def minimumSize(self):
        sizes = [item.minimumSize() for item in self.entries if not item.isEmpty()]
        margins = self.contentsMargins()
        return QSize(max((size.width() for size in sizes), default=0) + margins.left() + margins.right(),
                     max((size.height() for size in sizes), default=0) + margins.top() + margins.bottom())

    def lines(self, width):
        """[(line, height)], a line being [(index, item, width, height)]"""
        lines, line, used = [], [], 0
        for index, item in enumerate(self.entries):
            if item.isEmpty():
                continue
            wanted = item.sizeHint().width()
            if item.hasHeightForWidth() or item.widget() in self.filling:
                wanted = min(wanted, TEXT_BASIS)
            wanted = min(max(wanted, item.minimumSize().width()), max(width, 0))
            if line and used + self.spacing() + wanted > width:
                lines.append(line)
                line, used = [], 0
            used += wanted + (self.spacing() if line else 0)
            line.append([index, item, wanted, 0])
        if line:
            lines.append(line)
        result = []
        for line in lines:
            self.share(line, width)
            for entry in line:
                item, wide = entry[1], entry[2]
                entry[3] = item.heightForWidth(wide) if item.hasHeightForWidth() else item.sizeHint().height()
                entry[3] = max(entry[3], item.minimumSize().height())
            result.append((line, max(entry[3] for entry in line)))
        return result

    def share(self, line, width):
        spare = width - sum(entry[2] for entry in line) - self.spacing() * (len(line) - 1)
        filling = [entry for entry in line if entry[1].widget() in self.filling]
        if filling:
            filling[0][2] += max(spare, 0)
            return
        # Text that was held back gets its full width first
        for entry in line:
            if entry[1].hasHeightForWidth():
                more = max(min(entry[1].sizeHint().width() - entry[2], spare), 0)
                entry[2] += more
                spare -= more
        if spare <= 0 or self.stretches_in(line):
            return
        growing = [entry for entry in line if entry[1].expandingDirections() & Qt.Orientation.Horizontal
                   or entry[1].hasHeightForWidth()]
        for position, entry in enumerate(growing):
            more = spare // (len(growing) - position)
            more = max(min(entry[1].maximumSize().width() - entry[2], more), 0)
            entry[2] += more
            spare -= more

    def stretches_in(self, line):
        """Where this line's stretches are: the positions in the line they come before"""
        indexes = [entry[0] for entry in line]
        places = []
        for at in self.stretches:
            if at in indexes:
                places.append(indexes.index(at))
            elif at == indexes[-1] + 1:
                places.append(len(line))
        # A row that is centred as a whole stays centred on every line it wraps to
        if 0 in self.stretches and len(self.entries) in self.stretches:
            places = [0, len(line)]
        return places

    def setGeometry(self, rect):
        super().setGeometry(rect)
        area = rect.marginsRemoved(self.contentsMargins())
        lines = self.lines(area.width())
        # Not every layout above asks what height these lines need at this width, so the row claims it itself
        owner = self.parentWidget()
        # A row given a fixed height, such as the sidebar's logo, keeps it
        if owner is not None and owner.layout() is self and owner.maximumHeight() == QWIDGETSIZE_MAX:
            needed = self.heightForWidth(rect.width())
            if needed != owner.minimumHeight():
                owner.setMinimumHeight(needed)
        y = area.top()
        for line, height in lines:
            if len(lines) == 1:
                height = max(height, area.height())
            places = self.stretches_in(line)
            spare = max(area.width() - sum(e[2] for e in line) - self.spacing() * (len(line) - 1), 0)
            x = area.left()
            for position, (_, item, wide, tall) in enumerate(line):
                if position in places:
                    x += spare // len(places) * places.count(position)
                grows = item.widget() is not None and bool(item.widget().sizePolicy().verticalPolicy().value
                                                           & QSizePolicy.PolicyFlag.GrowFlag.value)
                tall = height if grows else min(tall, height)
                item.setGeometry(QRect(x, y + (height - tall) // 2, wide, tall))
                x += wide + self.spacing()
            y += height + self.spacing()


def row(*widgets, spacing=8, margins=(0, 0, 0, 0)):
    container = QWidget()
    layout = WrapLayout(container)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        else:
            layout.addWidget(widget)
    return container


def column(*widgets, spacing=8, margins=(0, 0, 0, 0)):
    container = QWidget()
    layout = QVBoxLayout(container)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    for widget in widgets:
        if widget is None:
            layout.addStretch(1)
        else:
            layout.addWidget(widget)
    return container


class SidebarButton(QAbstractButton):
    def __init__(self, text):
        super().__init__()
        self.setText(text)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.hovered = False

    def enterEvent(self, event):
        self.hovered = True
        self.update()

    def leaveEvent(self, event):
        self.hovered = False
        self.update()

    def paint_background(self, painter):
        if self.isChecked() or self.hovered:
            painter.setBrush(QColor(COLORS["selected" if self.isChecked() else "hover"]))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(QRectF(self.rect()), corner(8), corner(8))

    def ink(self):
        return QColor(COLORS["bright"] if self.isChecked() else COLORS["text"] if self.hovered else COLORS["muted"])


class NavButton(SidebarButton):
    def __init__(self, glyph, text):
        super().__init__(text)
        self.setFixedHeight(36)
        self.glyph = glyph

    def resizeEvent(self, event):
        two = QFontMetrics(text_font(14, strong=True)).horizontalAdvance(self.text()) > self.width() - 46
        self.setFixedHeight(48 if two else 36)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.paint_background(painter)
        painter.setPen(QColor(COLORS["accent"]) if self.isChecked() else self.ink())
        painter.setFont(icon_font(16))
        painter.drawText(QRectF(10, 0, 22, self.height()), Qt.AlignmentFlag.AlignCenter, self.glyph)
        painter.setPen(self.ink())
        painter.setFont(text_font(14, strong=self.isChecked()))
        painter.drawText(QRectF(42, 0, self.width() - 46, self.height()),
                         Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
                         self.text())


class TabButton(SidebarButton):
    """A page tab in the header: just its name, with a soft pill behind the one you're on."""

    def __init__(self, text):
        super().__init__(text)
        self.setFixedHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        # Less room around the name, for a narrow window
        self.tight = False
        self.retheme()

    def set_tight(self, tight):
        if tight != self.tight:
            self.tight = tight
            self.retheme()

    def retheme(self):
        # The two themes use different fonts, so the tab is measured again. The one you're on is in the strong font
        self.setFixedWidth(max(text_width(self.text(), 14), QFontMetrics(text_font(14, strong=True))
                               .horizontalAdvance(self.text())) + (20 if self.tight else 36))

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.paint_background(painter)
        painter.setPen(self.ink())
        painter.setFont(text_font(14, strong=self.isChecked()))
        painter.drawText(QRectF(self.rect()), Qt.AlignmentFlag.AlignCenter, self.text())


POWER_ZONE = QRectF(-44, 22, 30, 28)
STATE_WORDS = {"on": N_("Running"), "booting": N_("Starting"), "stopping": N_("Stopping"), "crashed": N_("Stopped")}


class InstanceButton(SidebarButton):
    """An instance in the sidebar: a live picture of its screen, its name, and what it's doing."""

    power_clicked = Signal()
    menu_requested = Signal(object)

    def __init__(self, instance):
        super().__init__(instance.name)
        self.setFixedHeight(72)
        self.instance = instance
        self.state = "off"
        self.thumb = None
        self.scaled_thumb = None
        self.stats = ""
        self.power_hit = False

    def power_zone(self):
        # A small start/stop button at the right of the card, so an instance can be started without opening it
        return POWER_ZONE.translated(self.width(), 0)

    def event(self, event):
        # The card cuts long names short, so its tooltip has the whole name, and the power button says what it does
        if event.type() == QEvent.Type.ToolTip:
            if self.state not in ("booting", "stopping") and self.power_zone().contains(QPointF(event.pos())):
                text = _("Start") if self.state in ("off", "crashed") else _("Stop")
            else:
                text = self.instance.name
            QToolTip.showText(event.globalPos(), text, self)
            return True
        return super().event(event)

    def contextMenuEvent(self, event):
        self.menu_requested.emit(event.globalPos())

    def mousePressEvent(self, event):
        self.power_hit = self.hovered and self.state not in ("booting", "stopping") \
            and self.power_zone().contains(event.position())
        if not self.power_hit:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self.power_hit:
            self.power_hit = False
            if self.power_zone().contains(event.position()):
                self.power_clicked.emit()
            return
        super().mouseReleaseEvent(event)

    def set_state(self, state):
        self.state = state
        self.update()

    def set_live(self, thumb, stats):
        if thumb is not self.thumb or stats != self.stats:
            if thumb is not self.thumb:
                self.scaled_thumb = None
            self.thumb, self.stats = thumb, stats
            self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        painter.setBrush(QColor(COLORS["selected"] if self.isChecked() else COLORS["hover"] if self.hovered
                                else COLORS["surface"]))
        painter.setPen(QPen(QColor(COLORS["accent"]), 1.5) if self.isChecked() else Qt.PenStyle.NoPen)
        painter.drawRoundedRect(card, corner(14), corner(14))

        tile = QRectF(11, 10, 32, 52)
        path = QPainterPath()
        path.addRoundedRect(tile, corner(8), corner(8))
        painter.save()
        painter.setClipPath(path)
        if self.thumb is not None and not self.thumb.isNull():
            # Scaled once for each new picture, not again for every repaint the mouse causes
            if self.scaled_thumb is None:
                self.scaled_thumb = self.thumb.scaled(tile.size().toSize(),
                                                      Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                      Qt.TransformationMode.SmoothTransformation)
            scaled = self.scaled_thumb
            painter.drawPixmap(tile.toRect(), scaled, QRectF((scaled.width() - tile.width()) / 2, 0,
                                                              tile.width(), tile.height()).toRect())
        else:
            painter.fillPath(path, QColor(COLORS["accent"] if self.isChecked() else COLORS["raised"]))
            painter.setPen(QColor(COLORS["on_accent"] if self.isChecked() else COLORS["text"]))
            painter.setFont(text_font(13, strong=True))
            painter.drawText(tile, Qt.AlignmentFlag.AlignCenter, self.instance.initials)
        painter.restore()

        if self.hovered and self.state not in ("booting", "stopping"):
            zone = self.power_zone()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(COLORS["raised"]))
            painter.drawRoundedRect(zone, corner(9), corner(9))
            running = self.state == "on"
            painter.setPen(QColor(COLORS["red"] if running else COLORS["accent"]))
            painter.setFont(icon_font(14))
            painter.drawText(zone, Qt.AlignmentFlag.AlignCenter, ICONS["stop" if running else "power"])

        left = 56
        painter.setPen(QColor(COLORS["bright"] if self.isChecked() else COLORS["text"]))
        painter.setFont(text_font(14, strong=True))
        name = painter.fontMetrics().elidedText(self.instance.name, Qt.TextElideMode.ElideRight, self.width() - left - 12)
        painter.drawText(QRectF(left, 12, self.width() - left - 12, 20), Qt.AlignmentFlag.AlignVCenter, name)

        color = STATUS_COLORS.get(self.state)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(color or COLORS["dim"]))
        painter.drawEllipse(QRectF(left, 42, 7, 7))
        painter.setPen(QColor(COLORS["muted"] if self.state == "on" else COLORS["faint"]))
        painter.setFont(text_font(12))
        words = _(STATE_WORDS.get(self.state, N_("Off")))
        line = f"{words}  ·  {self.stats}" if self.stats and self.state == "on" else words
        painter.drawText(QRectF(left + 14, 36, self.width() - left - 22, 20), Qt.AlignmentFlag.AlignVCenter,
                         painter.fontMetrics().elidedText(line, Qt.TextElideMode.ElideRight,
                                                          self.width() - left - 22))


class ProfileButton(QAbstractButton):
    def __init__(self):
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(36)
        self.tag = ""
        self.hovered = False
        # Just the badge and the arrow, for a header with no room for the name
        self.compact = False

    def show_profile(self, name, tag):
        self.setText(name)
        self.tag = tag
        self.retheme()
        self.update()

    def full_width(self):
        return text_width(self.text()) + 78

    def set_compact(self, compact):
        if compact != self.compact:
            self.compact = compact
            self.retheme()
            self.update()

    def retheme(self):
        self.setFixedWidth(62 if self.compact else self.full_width())

    def enterEvent(self, event):
        self.hovered = True
        self.update()

    def leaveEvent(self, event):
        self.hovered = False
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        if self.hovered:
            painter.setBrush(QColor(COLORS["hover"]))
            painter.drawRoundedRect(QRectF(self.rect()), corner(8), corner(8))
        tile = QRectF(6, 6, 24, 24)
        painter.setBrush(QColor(COLORS["accent"]))
        painter.drawRoundedRect(tile, corner(6), corner(6))
        painter.setPen(QColor(COLORS["on_accent"]))
        painter.setFont(text_font(11, strong=True))
        painter.drawText(tile, Qt.AlignmentFlag.AlignCenter, self.tag)
        painter.setPen(QColor(COLORS["bright"] if self.hovered else COLORS["text"]))
        if not self.compact:
            painter.setFont(text_font(14))
            painter.drawText(QRectF(38, 0, self.width() - 62, self.height()),
                             Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        painter.setPen(QColor(COLORS["muted"]))
        painter.setFont(icon_font(10))
        painter.drawText(QRectF(self.width() - 26, 0, 20, self.height()), Qt.AlignmentFlag.AlignCenter,
                         ICONS["chevron"])


class Toggle(QAbstractButton):
    def __init__(self, checked=False):
        super().__init__()
        self.setCheckable(True)
        self.setChecked(checked)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.position = 1.0 if checked else 0.0
        self.animation = QVariantAnimation(self, duration=120)
        self.animation.valueChanged.connect(self.move_knob)
        self.toggled.connect(self.slide)

    def move_knob(self, value):
        self.position = value
        self.update()

    def slide(self, checked):
        self.animation.stop()
        self.animation.setStartValue(self.position)
        self.animation.setEndValue(1.0 if checked else 0.0)
        self.animation.start()

    def sizeHint(self):
        return QSize(40, 22)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(COLORS["accent"] if self.isChecked() else COLORS["raised"]))
        painter.drawRoundedRect(QRectF(0, 0, 40, 22), 11, 11)
        painter.setBrush(QColor(COLORS["on_accent"] if self.isChecked() else COLORS["muted"]))
        painter.drawEllipse(QRectF(4 + 18 * self.position, 4, 14, 14))


class ToolButton(QToolButton):
    def __init__(self, glyph, tooltip, on_click=None, checkable=False):
        super().__init__()
        self.setText(glyph)
        self.setToolTip(tooltip)
        self.setCheckable(checkable)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.set_compact(False)
        if on_click:
            self.clicked.connect(on_click)

    def set_compact(self, compact):
        size, self.glyph_size = (32, 15) if compact else (40, 17)
        self.setFixedSize(size, size)
        self.retheme()

    def retheme(self):
        self.setStyleSheet(f"""
            QToolButton {{ border: none; border-radius: 8px; color: {COLORS["muted"]}; background: transparent;
                           {glyph_css(self.glyph_size)} }}
            QToolButton:hover {{ background: {COLORS["hover"]}; color: {COLORS["bright"]}; }}
            QToolButton:checked {{ background: {COLORS["selected"]}; color: {COLORS["accent"]}; }}
            QToolButton:disabled {{ color: {COLORS["dim"]}; }}
        """)


class Toast(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.opacity = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.opacity)
        self.fade = QVariantAnimation(self, duration=200)
        self.fade.valueChanged.connect(self.opacity.setOpacity)
        self.fade.finished.connect(lambda: self.opacity.opacity() == 0 and self.hide())
        self.timer = QTimer(self, singleShot=True, timeout=self.fade_out)
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        # A toast shown at startup is placed before the window has its real size, so follow the parent
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize:
            self.place()
        return False

    def place(self):
        parent = self.parentWidget()
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 24)

    def show_message(self, text, tone="text", seconds=3.5):
        self.setText(text)
        self.setWordWrap(False)
        self.setMinimumWidth(0)
        self.setMaximumWidth(QWIDGETSIZE_MAX)
        key = {"good": "green", "bad": "red"}.get(tone)
        styled(self, lambda toast: toast.setStyleSheet(f"border-left: 3px solid {COLORS[key]};" if key else ""))
        self.adjustSize()
        room = self.parentWidget().width() - 32
        if self.width() > room:
            self.setWordWrap(True)
            self.setFixedWidth(room)
            self.adjustSize()
        self.place()
        self.raise_()
        self.show()
        self.fade.stop()
        self.fade.setStartValue(self.opacity.opacity())
        self.fade.setEndValue(1.0)
        self.fade.start()
        self.timer.start(int(seconds * 1000))

    def fade_out(self):
        self.fade.stop()
        self.fade.setStartValue(1.0)
        self.fade.setEndValue(0.0)
        self.fade.start()


class Offer(QFrame):
    """A suggestion that waits at the bottom of the window with one button, and goes away by itself. Unlike a
    dialog it doesn't take the keyboard away from the game"""

    def __init__(self, parent, seconds=15):
        super().__init__(parent)
        self.setObjectName("Toast")
        self.seconds = seconds
        self.action = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 8, 8)
        layout.setSpacing(10)
        self.text = label("", wrap=True)
        self.text.setStyleSheet("background: transparent;")
        self.yes = button("", self.accept)
        self.no = button(_("Not now"), self.dismiss, kind="secondary")
        for widget in (self.text, self.yes, self.no):
            widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            layout.addWidget(widget)
        self.timer = QTimer(self, singleShot=True, timeout=self.dismiss)
        parent.installEventFilter(self)
        self.hide()

    def eventFilter(self, watched, event):
        if watched is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
            self.place()
        return False

    def place(self):
        parent = self.parentWidget()
        # Wrapping text asks for less than it could use, so measure it on one line
        margins = self.layout().contentsMargins()
        wanted = (self.text.fontMetrics().horizontalAdvance(self.text.text()) + self.yes.sizeHint().width()
                  + self.no.sizeHint().width() + margins.left() + margins.right()
                  + 2 * self.layout().spacing() + 8)
        self.setFixedWidth(min(wanted, parent.width() - 32))
        # The total also counts the padding the theme gives the frame around the layout
        height = self.layout().totalHeightForWidth(self.width())
        self.setFixedHeight(height if height > 0 else self.sizeHint().height())
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 76)

    def show_offer(self, text, action_text, action):
        self.text.setText(text)
        self.yes.setText(action_text)
        self.action = action
        self.place()
        self.raise_()
        self.show()
        self.timer.start(self.seconds * 1000)

    def accept(self):
        action, self.action = self.action, None
        self.dismiss()
        if action:
            action()

    def dismiss(self):
        self.timer.stop()
        self.hide()


class Modal(QWidget):
    closed = Signal()

    def __init__(self, parent, title, body=None, width=440, dismissable=True):
        super().__init__(parent)
        self.dismissable = dismissable
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet("Modal { background: rgba(0, 0, 0, 150); }")
        self.setGeometry(parent.rect())
        outer = QVBoxLayout(self)
        outer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.card = QFrame()
        self.card.setObjectName("Dialog")
        self.card.setFixedWidth(width)
        outer.addWidget(self.card)
        self.body = QVBoxLayout(self.card)
        self.body.setContentsMargins(20, 20, 20, 16)
        self.body.setSpacing(10)
        heading = label(title, "Heading")
        heading.ensurePolished()
        # Only a title too long for the dialog wraps: a wrapping one takes spare height, which spreads the rest out
        heading.setWordWrap(heading.fontMetrics().horizontalAdvance(title) > width - 44)
        self.body.addWidget(heading)
        if body:
            self.body.addWidget(label(body, "Muted", wrap=True))
        self.footer = WrapLayout()
        self.footer.setSpacing(8)
        self.footer.addStretch(1)
        self.footer_added = False
        self.primary = None
        self.done = False
        parent.installEventFilter(self)
        self.card.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.card:
            # A dialog is sized as if every row stayed on one line, so give the wrapped ones their height
            if event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.Resize):
                height = self.body.totalHeightForWidth(self.card.width())
                if height > 0 and height != self.card.minimumHeight():
                    self.card.setMinimumHeight(height)
        elif event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
        return False

    def add(self, widget):
        self.body.addWidget(widget)
        return widget

    def action(self, text, on_click=None, kind=None):
        if not self.footer_added:
            self.body.addSpacing(8)
            self.body.addLayout(self.footer)
            self.footer_added = True
        widget = button(text, kind=kind)

        def clicked():
            if on_click and on_click() is False:
                return
            self.close_modal()

        widget.clicked.connect(clicked)
        self.footer.addWidget(widget)
        # Enter presses the main button. Never a red one: deleting or erasing always takes a click
        if kind is None:
            self.primary = widget
        return widget

    def cancel(self, text=None):
        return self.action(_("Cancel") if text is None else text, kind="secondary")

    def open(self):
        self.show()
        self.raise_()
        self.setFocus()
        return self

    def keyPressEvent(self, event):
        if self.done:
            return
        if event.key() == Qt.Key.Key_Escape and self.dismissable:
            self.close_modal()
        elif event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # A button tabbed to wins, so Enter on Cancel cancels. Otherwise the main action, never a danger one
            focused = self.focusWidget()
            target = focused if isinstance(focused, QAbstractButton) and self.isAncestorOf(focused) else self.primary
            if target is not None and target.isEnabled() and target.isVisible():
                target.click()

    def mousePressEvent(self, event):
        if self.dismissable and not self.card.geometry().contains(event.position().toPoint()):
            self.close_modal()

    def close_modal(self):
        if self.done:
            return
        self.done = True
        self.parentWidget().removeEventFilter(self)
        self.closed.emit()
        self.deleteLater()


def confirm(parent, title, text, action, on_confirm, danger=False):
    modal = Modal(parent, title, text)
    modal.cancel()
    modal.action(action, on_confirm, kind="danger" if danger else None)
    return modal.open()
