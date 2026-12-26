"""
Main Application Window for SKYTV HD RED Studio:
- Hardware-accelerated libmpv video viewport (MPEG-2 1080i/720p, H.264, AC-3, Deinterlace)
- Transparent per-pixel-alpha Korean CEA-708 / KS X 5005-1 Closed Caption & Channel Banner OSD Overlay
- Multi-Audio PID Switching (주음성 / 부음성·외국어·화면해설) + Dual-Mono (1+1 좌/우/스테레오) routing
- Channel Manager, Live PSIP EPG Guide with one-click Scheduled Recording, Recording Scheduler,
  Timeshift player, Recorded File Playback mode, Sleep Timer, Snapshot, Driver Manager, System Tray.
"""
from __future__ import annotations

from datetime import datetime
import glob
import os
import sys
import time
from typing import List, Optional

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QActionGroup,
    QColor,
    QFont,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QSplitter,
    QSystemTrayIcon,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import __app_name__, __version__
from .flowlayout import FlowLayout
from .dialogs import (
    ChannelEditDialog,
    ChannelScanDialog,
    DriverManagerDialog,
    ScheduleEditDialog,
    SettingsDialog,
)
from .engine import BroadcastEngine, sanitize_filename
from .psip import EpgEvent, VirtualChannel
from .scheduler import RecordingSchedule, ScheduleController
from .storage import StorageManager, get_app_root
from .theme import apply_dark_titlebar, get_app_icon


def _prepare_libmpv_path() -> None:
    root = get_app_root()
    candidates = [
        os.path.join(root, "vendor", "mpv"),
        root,
        os.path.join(root, "_internal"),
        os.path.join(root, "_internal", "vendor", "mpv"),
    ]
    for d in candidates:
        if os.path.isfile(os.path.join(d, "libmpv-2.dll")):
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            if hasattr(os, "add_dll_directory"):
                try:
                    os.add_dll_directory(d)
                except OSError:
                    pass
            break


# Narrowest video pane the splitter allows (16:9). The control bar wraps below it instead of
# forcing its one-row width on the pane, which used to pin the splitter handle in place.
VIDEO_MIN_WIDTH = 400
WATCHED_ROW_COLOR = "#2c4a34"   # channel being received; deliberately not the selection colour


class VideoViewport(QWidget):
    double_clicked = Signal()
    right_clicked = Signal(QPoint)
    wheel_step = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WA_NativeWindow)
        self.setStyleSheet("background-color: #000000;")
        self.setMinimumSize(VIDEO_MIN_WIDTH, VIDEO_MIN_WIDTH * 9 // 16)
        self.setFocusPolicy(Qt.StrongFocus)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()

    def contextMenuEvent(self, event) -> None:
        self.right_clicked.emit(event.globalPos())

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        if delta != 0:
            self.wheel_step.emit(5 if delta > 0 else -5)


class OsdOverlayWindow(QWidget):
    """Frameless transparent overlay synchronized over VideoViewport for Korean DTV Captions & Channel Banner."""

    def __init__(self, storage: StorageManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus,
        )
        self.storage = storage
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        self.caption_text: str = ""
        self.banner_title: str = ""
        self.banner_sub: str = ""
        self._banner_timer = QTimer(self)
        self._banner_timer.setSingleShot(True)
        self._banner_timer.timeout.connect(self._clear_banner)

    def set_caption(self, text: str) -> None:
        if self.caption_text != text:
            self.caption_text = text
            self.update()

    def show_banner(self, title: str, subtitle: str = "", ms: int = 3500) -> None:
        self.banner_title = title
        self.banner_sub = subtitle
        self._banner_timer.start(ms)
        self.update()

    def _clear_banner(self) -> None:
        self.banner_title = ""
        self.banner_sub = ""
        self.update()

    def paintEvent(self, event) -> None:
        s = self.storage.settings
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        # 1. Top-right Channel / EPG / OSD Banner
        if self.banner_title:
            f_title = QFont("Malgun Gothic", 15, QFont.Bold)
            f_sub = QFont("Malgun Gothic", 10)
            p.setFont(f_title)
            fm_t = p.fontMetrics()
            w_t = fm_t.horizontalAdvance(self.banner_title)
            p.setFont(f_sub)
            fm_s = p.fontMetrics()
            w_s = fm_s.horizontalAdvance(self.banner_sub) if self.banner_sub else 0

            box_w = min(self.width() - 32, max(240, max(w_t, w_s) + 36))
            box_h = 70 if self.banner_sub else 46
            rect = QRect(self.width() - box_w - 20, 18, box_w, box_h)

            path = QPainterPath()
            path.addRoundedRect(rect, 8, 8)
            p.fillPath(path, QColor(20, 23, 28, 215))
            p.setPen(QPen(QColor("#386cb0"), 1.5))
            p.drawPath(path)

            p.setFont(f_title)
            p.setPen(QColor("#eceef1"))
            p.drawText(rect.adjusted(16, 8, -16, -8), Qt.AlignLeft | Qt.AlignTop, self.banner_title)
            if self.banner_sub:
                p.setFont(f_sub)
                p.setPen(QColor("#8fc1ff"))
                p.drawText(rect.adjusted(16, 38, -16, -8), Qt.AlignLeft | Qt.AlignTop, self.banner_sub)

        # 2. Bottom Korean KS X 5005-1 Closed Captions
        if s.captions_enabled and self.caption_text:
            font = QFont("Malgun Gothic", s.caption_font_size, QFont.Bold)
            p.setFont(font)
            max_w = max(200, int(self.width() * 0.84))
            bound = p.fontMetrics().boundingRect(
                QRect(0, 0, max_w, self.height() // 2),
                Qt.AlignHCenter | Qt.TextWordWrap,
                self.caption_text,
            )
            pad_x, pad_y = 20, 10
            bw = bound.width() + pad_x * 2
            bh = bound.height() + pad_y * 2
            cx = (self.width() - bw) // 2 + s.caption_offset_x
            cy = self.height() - bh - 36 + s.caption_offset_y
            cx = max(8, min(self.width() - bw - 8, cx))
            cy = max(8, min(self.height() - bh - 8, cy))
            bg_rect = QRect(cx, cy, bw, bh)

            bg_path = QPainterPath()
            bg_path.addRoundedRect(bg_rect, 8, 8)
            p.fillPath(bg_path, QColor(12, 14, 18, s.caption_bg_opacity))

            # Subtle text drop-shadow for crisp readability over bright 1080i scenes
            p.setPen(QColor(0, 0, 0, 230))
            p.drawText(bg_rect.translated(2, 2), Qt.AlignCenter | Qt.TextWordWrap, self.caption_text)
            p.setPen(QColor("#ffffff"))
            p.drawText(bg_rect, Qt.AlignCenter | Qt.TextWordWrap, self.caption_text)


class MainWindow(QMainWindow):
    sig_caption = Signal(str, int)
    sig_channels = Signal(object)
    sig_epg = Signal(int)
    sig_signal = Signal(dict)
    sig_error = Signal(str)
    sig_sched_start = Signal(object)
    sig_sched_stop = Signal(object, bool)
    sig_sleep_due = Signal()
    sig_rec_finished = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        _prepare_libmpv_path()
        self.storage = StorageManager()
        self.setWindowTitle(f"{__app_name__} v{__version__}")
        self.resize(1360, 820)
        if self.storage.settings.always_on_top:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)

        self.file_playback_mode = False
        self.playing_file_path = ""
        self._seek_dragging = False
        self._pending_osd_idx: Optional[int] = None
        self._quitting = False
        self._cleaned_up = False
        self._sched_rec_path = ""          # file started by the running scheduled job
        self._pending_power_action = ""    # post action waiting for a remux to finish
        self._power_wait_ticks = 0
        self._timeshift_full_notified = False
        # True while the window is closed to the tray: nothing is shown or played, and the tuner
        # runs only for a recording.
        self._background = False
        self._epg_channel_key = ""         # channel whose guide the EPG tab shows
        self._epg_next_change = 0           # unix time at which the listed programmes change

        # Signals from background threads
        self.sig_caption.connect(self._on_caption_ui)
        self.sig_channels.connect(self._on_channels_discovered_ui)
        self.sig_epg.connect(self._on_epg_updated_ui)
        self.sig_signal.connect(self._on_signal_ui)
        self.sig_error.connect(self._on_error_ui)
        self.sig_sched_start.connect(self._on_schedule_start_ui)
        self.sig_sched_stop.connect(self._on_schedule_stop_ui)
        self.sig_sleep_due.connect(self._on_sleep_timer_due_ui)
        self.sig_rec_finished.connect(self._on_recording_finished_ui)

        self.engine = BroadcastEngine(
            storage=self.storage,
            on_caption=lambda t, s: self.sig_caption.emit(t, s),
            on_channels_discovered=lambda chs: self.sig_channels.emit(chs),
            on_epg_updated=lambda sid: self.sig_epg.emit(sid),
            on_signal_updated=lambda d: self.sig_signal.emit(d),
            on_error=lambda err: self.sig_error.emit(err),
            on_recording_finished=lambda info: self.sig_rec_finished.emit(info),
        )
        self.scheduler = ScheduleController(
            storage=self.storage,
            on_start_job=lambda j: self.sig_sched_start.emit(j),
            on_stop_job=lambda j, cancelled: self.sig_sched_stop.emit(j, cancelled),
            on_sleep_timer_due=lambda: self.sig_sleep_due.emit(),
        )

        self._build_ui()
        self._init_mpv()
        self._init_shortcuts()
        self._init_tray()

        self.osd = OsdOverlayWindow(self.storage, self)
        self._osd_commit_timer = QTimer(self)
        self._osd_commit_timer.setSingleShot(True)
        self._osd_commit_timer.timeout.connect(self._commit_quick_channel_surf)

        self._ui_timer = QTimer(self)
        self._ui_timer.timeout.connect(self._tick_ui)
        self._ui_timer.start(500)
        # EIT/ETT sections arrive in bursts after a channel change: rebuild the guide once per burst.
        self._epg_refresh_timer = QTimer(self)
        self._epg_refresh_timer.setSingleShot(True)
        self._epg_refresh_timer.setInterval(400)
        self._epg_refresh_timer.timeout.connect(self.refresh_epg_table)
        self._splitter_save_timer = QTimer(self)
        self._splitter_save_timer.setSingleShot(True)
        self._splitter_save_timer.setInterval(800)
        self._splitter_save_timer.timeout.connect(self.storage.save_settings)

        self.refresh_channel_table()
        self.refresh_schedule_table()
        self.refresh_recordings_table()

        # Windows log-off/shutdown ends the app without closeEvent(): finalize recordings there too.
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._final_cleanup)

        QTimer.singleShot(350, self._auto_tune_startup)
        if self.storage.load_warnings:
            QTimer.singleShot(600, self._show_load_warnings)

    # --- UI Layout ---
    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root_lay = QVBoxLayout(central)
        root_lay.setContentsMargins(6, 6, 6, 4)
        root_lay.setSpacing(6)

        self.splitter = QSplitter(Qt.Horizontal)
        self.splitter.setHandleWidth(7)
        self.splitter.setChildrenCollapsible(False)   # the side panel has its own fold button
        root_lay.addWidget(self.splitter, 1)

        # Left: Video Viewport + Playback/Timeshift Bar + Main Control Bar
        left_wrap = QWidget()
        left_lay = QVBoxLayout(left_wrap)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(6)

        self.video_view = VideoViewport()
        self.video_view.double_clicked.connect(self.toggle_fullscreen)
        self.video_view.right_clicked.connect(self._show_video_context_menu)
        self.video_view.wheel_step.connect(self._adjust_volume)
        left_lay.addWidget(self.video_view, 1)

        # Seek / Timeshift bar (shown during Timeshift or File Playback)
        self.seek_panel = QFrame(); self.seek_panel.setObjectName("PanelCard")
        seek_lay = QHBoxLayout(self.seek_panel)
        seek_lay.setContentsMargins(8, 4, 8, 4)
        self.btn_play_pause = QPushButton("일시정지")
        self.btn_back10 = QPushButton("-10초")
        self.btn_fwd10 = QPushButton("+10초")
        self.sld_seek = QSlider(Qt.Horizontal)
        self.sld_seek.setRange(0, 1000)
        self.lbl_seek_time = QLabel("00:00 / 00:00")
        self.cmb_speed = QComboBox()
        for spd in ("0.5x", "0.75x", "1.0x", "1.25x", "1.5x", "2.0x"):
            self.cmb_speed.addItem(spd, float(spd[:-1]))
        self.cmb_speed.setCurrentIndex(2)
        self.btn_return_live = QPushButton("실시간 방송 복귀")
        self.btn_return_live.setObjectName("PrimaryButton")

        for w in (self.btn_play_pause, self.btn_back10, self.btn_fwd10):
            seek_lay.addWidget(w)
        seek_lay.addWidget(self.sld_seek, 1)
        seek_lay.addWidget(self.lbl_seek_time)
        seek_lay.addWidget(self.cmb_speed)
        seek_lay.addWidget(self.btn_return_live)
        self.seek_panel.setVisible(False)
        left_lay.addWidget(self.seek_panel)

        self.btn_play_pause.clicked.connect(self._toggle_pause)
        self.btn_back10.clicked.connect(lambda: self._seek_relative(-10))
        self.btn_fwd10.clicked.connect(lambda: self._seek_relative(10))
        self.sld_seek.sliderPressed.connect(lambda: setattr(self, "_seek_dragging", True))
        self.sld_seek.sliderReleased.connect(self._on_seek_released)
        self.cmb_speed.currentIndexChanged.connect(self._on_speed_changed)
        self.btn_return_live.clicked.connect(self._return_to_live_tv)

        # Control Bar
        # Wraps onto further rows when the video pane is narrowed with the splitter.
        self.ctrl_bar = QFrame(); self.ctrl_bar.setObjectName("PanelCard")
        ctrl_lay = FlowLayout(self.ctrl_bar, h_spacing=6, v_spacing=6)
        ctrl_lay.setContentsMargins(8, 6, 8, 6)
        ctrl_lay.setMinimumRowWidth(VIDEO_MIN_WIDTH - 16)

        self.btn_ch_prev = QPushButton("▲ 이전채널")
        self.btn_ch_next = QPushButton("▼ 다음채널")
        self.btn_rec = QPushButton("● 녹화")
        self.btn_rec.setObjectName("RecordButton")
        self.btn_rec_timed = QPushButton("⏱ 시간지정")
        self.btn_timeshift = QPushButton("⏪ 타임시프트")
        self.btn_snapshot = QPushButton("📷 캡처")

        # Multi-Audio selector + Dual-Mono channel selector
        self.cmb_audio_track = QComboBox()
        self.cmb_audio_track.setMinimumWidth(195)
        self.cmb_audio_track.setToolTip("다중음성채널 선택 (주음성 / 부음성·외국어·화면해설)")
        self.cmb_audio_track.activated.connect(self._on_audio_track_selected)

        self.cmb_dual_mono = QComboBox()
        self.cmb_dual_mono.addItem("스테레오", "stereo")
        self.cmb_dual_mono.addItem("좌(주음성)", "left")
        self.cmb_dual_mono.addItem("우(부음성)", "right")
        idx_dm = self.cmb_dual_mono.findData(self.storage.settings.audio_channel_mode)
        if idx_dm >= 0:
            self.cmb_dual_mono.setCurrentIndex(idx_dm)
        self.cmb_dual_mono.setToolTip("1+1 듀얼모노 방송 좌/우 음성 분리 선택")
        self.cmb_dual_mono.activated.connect(self._apply_audio_channel_mode)

        self.btn_cc = QPushButton("자막 ON" if self.storage.settings.captions_enabled else "자막 OFF")
        self.btn_aspect = QPushButton(f"비율 {self.storage.settings.aspect_ratio}")
        self.btn_mute = QPushButton("🔇" if self.storage.settings.muted else "🔊")
        self.sld_vol = QSlider(Qt.Horizontal)
        self.sld_vol.setRange(0, 200)
        self.sld_vol.setFixedWidth(95)
        self.sld_vol.setValue(self.storage.settings.volume)
        self.lbl_vol = QLabel(f"{self.storage.settings.volume}%")
        self.lbl_vol.setFixedWidth(38)

        self.btn_driver = QPushButton("드라이버")
        self.btn_settings = QPushButton("설정")
        self.btn_toggle_dock = QPushButton("패널 접기")

        for w in (
            self.btn_ch_prev, self.btn_ch_next, self.btn_rec, self.btn_rec_timed,
            self.btn_timeshift, self.btn_snapshot, self.cmb_audio_track,
            self.cmb_dual_mono, self.btn_cc, self.btn_aspect,
        ):
            ctrl_lay.addWidget(w)
        ctrl_lay.addStretch()
        # The volume controls wrap as one unit (mute button, slider and percentage belong together).
        vol_box = QWidget()
        vol_lay = QHBoxLayout(vol_box)
        vol_lay.setContentsMargins(0, 0, 0, 0)
        vol_lay.setSpacing(6)
        for w in (self.btn_mute, self.sld_vol, self.lbl_vol):
            vol_lay.addWidget(w)
        for w in (vol_box, self.btn_driver, self.btn_settings, self.btn_toggle_dock):
            ctrl_lay.addWidget(w)
        left_lay.addWidget(self.ctrl_bar)

        self.btn_ch_prev.clicked.connect(lambda: self._step_channel(-1))
        self.btn_ch_next.clicked.connect(lambda: self._step_channel(1))
        self.btn_rec.clicked.connect(self.toggle_recording)
        self.btn_rec_timed.clicked.connect(self._prompt_timed_recording)
        self.btn_timeshift.clicked.connect(self.toggle_timeshift)
        self.btn_snapshot.clicked.connect(self.take_snapshot)
        self.btn_cc.clicked.connect(self.toggle_captions)
        self.btn_aspect.clicked.connect(self.cycle_aspect_ratio)
        self.btn_mute.clicked.connect(self.toggle_mute)
        self.sld_vol.valueChanged.connect(self._on_volume_slider)
        self.btn_driver.clicked.connect(self.open_driver_manager)
        self.btn_settings.clicked.connect(self.open_settings)
        self.btn_toggle_dock.clicked.connect(self.toggle_side_panel)

        self.splitter.addWidget(left_wrap)

        # Right Side Dock Tabs: 채널 | EPG 편성표 | 예약 녹화 | 녹화 파일
        self.side_tabs = QTabWidget()
        self.side_tabs.setMinimumWidth(390)
        self._build_channels_tab()
        self._build_epg_tab()
        self._build_schedule_tab()
        self._build_recordings_tab()
        self.splitter.addWidget(self.side_tabs)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.splitterMoved.connect(self._on_splitter_moved)
        self.side_tabs.currentChanged.connect(self._on_side_tab_changed)
        self._side_width_applied = False

        # Status Bar
        sb = self.statusBar()
        self.lbl_st_mode = QLabel("DTV 대기")
        self.lbl_st_sig = QLabel("신호: -")
        self.lbl_st_av = QLabel("해상도/음성: -")
        self.lbl_st_rec = QLabel("")
        self.lbl_st_rec.setStyleSheet("color: #ff7b72; font-weight: 600;")
        sb.addWidget(self.lbl_st_mode, 1)
        sb.addPermanentWidget(self.lbl_st_rec)
        sb.addPermanentWidget(self.lbl_st_av)
        sb.addPermanentWidget(self.lbl_st_sig)

    def _build_channels_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        top = QHBoxLayout()
        self.edt_ch_filter = QLineEdit(); self.edt_ch_filter.setPlaceholderText("채널 검색 필터...")
        self.chk_fav_only = QCheckBox("즐겨찾기만")
        self.chk_fav_only.setChecked(self.storage.settings.favorites_only)
        self.chk_show_paid = QCheckBox("유료포함")
        self.chk_show_paid.setChecked(self.storage.settings.show_paid_channels)
        top.addWidget(self.edt_ch_filter, 1)
        top.addWidget(self.chk_fav_only)
        top.addWidget(self.chk_show_paid)
        lay.addLayout(top)

        self.tbl_channels = QTableWidget(0, 4)
        self.tbl_channels.setHorizontalHeaderLabels(["★", "채널", "방송국명", "음성/RF"])
        self.tbl_channels.setAlternatingRowColors(True)
        self.tbl_channels.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_channels.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_channels.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_channels.verticalHeader().setVisible(False)
        hdr = self.tbl_channels.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.Stretch)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_channels, 1)

        btns = QHBoxLayout()
        btn_scan = QPushButton("자동 검색"); btn_scan.setObjectName("PrimaryButton")
        btn_add = QPushButton("추가")
        btn_edit = QPushButton("수정")
        btn_fav = QPushButton("★ 즐겨찾기")
        btn_del = QPushButton("삭제")
        for b in (btn_scan, btn_add, btn_edit, btn_fav, btn_del):
            btns.addWidget(b)
        lay.addLayout(btns)

        self.edt_ch_filter.textChanged.connect(self.refresh_channel_table)
        self.chk_fav_only.toggled.connect(self._on_ch_filter_toggled)
        self.chk_show_paid.toggled.connect(self._on_ch_filter_toggled)
        self.tbl_channels.cellDoubleClicked.connect(self._on_channel_double_clicked)
        self.tbl_channels.itemSelectionChanged.connect(self._on_channel_selected_for_epg)
        btn_scan.clicked.connect(self.open_channel_scanner)
        btn_add.clicked.connect(self._add_channel_manual)
        btn_edit.clicked.connect(self._edit_selected_channel)
        btn_fav.clicked.connect(self._toggle_selected_favorite)
        btn_del.clicked.connect(self._delete_selected_channel)

        self.side_tabs.addTab(tab, "채널")

    def _build_epg_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        top = QHBoxLayout()
        self.lbl_epg_ch = QLabel("채널을 선택하면 실시간 수신된 PSIP 편성표를 표시합니다.")
        self.edt_epg_search = QLineEdit(); self.edt_epg_search.setPlaceholderText("프로그램 제목 검색...")
        top.addWidget(self.lbl_epg_ch, 1)
        lay.addLayout(top)
        lay.addWidget(self.edt_epg_search)

        self.tbl_epg = QTableWidget(0, 3)
        self.tbl_epg.setHorizontalHeaderLabels(["시간", "프로그램명", "방송정보"])
        self.tbl_epg.setAlternatingRowColors(True)
        self.tbl_epg.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_epg.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_epg.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_epg.verticalHeader().setVisible(False)
        hdr = self.tbl_epg.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.Stretch)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_epg, 1)

        self.txt_epg_desc = QTextEdit()
        self.txt_epg_desc.setReadOnly(True)
        self.txt_epg_desc.setMaximumHeight(95)
        self.txt_epg_desc.setPlaceholderText("프로그램 상세 설명 (ETT)")
        lay.addWidget(self.txt_epg_desc)

        btn_epg_rec = QPushButton("선택한 EPG 프로그램 예약 녹화 등록")
        btn_epg_rec.setObjectName("PrimaryButton")
        lay.addWidget(btn_epg_rec)

        self.edt_epg_search.textChanged.connect(lambda _: self.refresh_epg_table())
        self.tbl_epg.itemSelectionChanged.connect(self._on_epg_row_selected)
        btn_epg_rec.clicked.connect(self._schedule_from_selected_epg)

        self.side_tabs.addTab(tab, "EPG 편성표")

    def _build_schedule_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.tbl_sched = QTableWidget(0, 4)
        self.tbl_sched.setHorizontalHeaderLabels(["상태", "시각/반복", "채널", "제목/동작"])
        self.tbl_sched.setAlternatingRowColors(True)
        self.tbl_sched.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_sched.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_sched.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_sched.verticalHeader().setVisible(False)
        hdr = self.tbl_sched.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.Stretch)
        lay.addWidget(self.tbl_sched, 1)

        btns = QHBoxLayout()
        btn_add = QPushButton("예약 추가"); btn_add.setObjectName("PrimaryButton")
        btn_edit = QPushButton("편집")
        btn_toggle = QPushButton("활성/해제")
        btn_del = QPushButton("삭제")
        for b in (btn_add, btn_edit, btn_toggle, btn_del):
            btns.addWidget(b)
        lay.addLayout(btns)

        btn_hib = QPushButton("예약 대기 최대절전 모드 진입 (예약 시각 자동 기상)")
        lay.addWidget(btn_hib)

        btn_add.clicked.connect(self._add_schedule_dialog)
        btn_edit.clicked.connect(self._edit_schedule_dialog)
        btn_toggle.clicked.connect(self._toggle_schedule_enabled)
        btn_del.clicked.connect(self._delete_schedule)
        btn_hib.clicked.connect(self._enter_scheduled_hibernate)

        self.side_tabs.addTab(tab, "예약 녹화")

    def _build_recordings_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)

        self.tbl_recs = QTableWidget(0, 3)
        self.tbl_recs.setHorizontalHeaderLabels(["녹화 파일명", "크기", "일시"])
        self.tbl_recs.setAlternatingRowColors(True)
        self.tbl_recs.setSelectionBehavior(QTableWidget.SelectRows)
        self.tbl_recs.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_recs.setEditTriggers(QTableWidget.NoEditTriggers)
        self.tbl_recs.verticalHeader().setVisible(False)
        hdr = self.tbl_recs.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        lay.addWidget(self.tbl_recs, 1)

        btns = QHBoxLayout()
        btn_play = QPushButton("선택 파일 재생"); btn_play.setObjectName("PrimaryButton")
        btn_open_ext = QPushButton("외부 파일 열기")
        btn_folder = QPushButton("폴더 열기")
        btn_refresh = QPushButton("새로고침")
        for b in (btn_play, btn_open_ext, btn_folder, btn_refresh):
            btns.addWidget(b)
        lay.addLayout(btns)

        self.tbl_recs.cellDoubleClicked.connect(lambda r, c: self._play_selected_recording())
        btn_play.clicked.connect(self._play_selected_recording)
        btn_open_ext.clicked.connect(self._open_external_video_file)
        btn_folder.clicked.connect(self._open_recording_folder)
        btn_refresh.clicked.connect(self.refresh_recordings_table)

        self.side_tabs.addTab(tab, "녹화 파일")

    # --- libmpv Initialization ---
    def _init_mpv(self) -> None:
        import mpv

        s = self.storage.settings
        opts = dict(
            wid=str(int(self.video_view.winId())),
            vo=os.environ.get("SKYTV_MPV_VO") or "gpu",  # override: headless tests use "null"
            deinterlace="yes" if s.deinterlace else "no",
            keep_open="yes",
            cache="yes",
            demuxer_max_bytes="256MiB",
            demuxer_max_back_bytes="256MiB",
            volume_max=200,
            volume=s.volume,
            mute=s.muted,
            sub_visibility=False,  # Our custom Korean KS X 5005-1 CEA-708 OSD renders Hangul cleanly
            sub_auto="exact",      # a recording's same-named .srt/.smi sidecar loads by itself
            input_default_bindings=False,
            input_vo_keyboard=False,
        )
        if sys.platform == "win32":
            opts.update(gpu_api="d3d11", hwdec="d3d11va")
        if os.environ.get("SKYTV_MPV_AO"):
            opts["ao"] = os.environ["SKYTV_MPV_AO"]
        self.mpv = mpv.MPV(**opts)
        self._apply_aspect_ratio_to_mpv()
        self._apply_audio_channel_mode(save=False)

    def _init_shortcuts(self) -> None:
        QShortcut(QKeySequence(Qt.Key_Up), self, activated=lambda: self._quick_surf_step(-1))
        QShortcut(QKeySequence(Qt.Key_Down), self, activated=lambda: self._quick_surf_step(1))
        QShortcut(QKeySequence(Qt.Key_Left), self, activated=lambda: self._adjust_volume(-5))
        QShortcut(QKeySequence(Qt.Key_Right), self, activated=lambda: self._adjust_volume(5))
        QShortcut(QKeySequence("M"), self, activated=self.toggle_mute)
        QShortcut(QKeySequence("C"), self, activated=self.toggle_captions)
        QShortcut(QKeySequence("A"), self, activated=self.cycle_audio_track)
        QShortcut(QKeySequence("D"), self, activated=self.toggle_deinterlace)
        QShortcut(QKeySequence("R"), self, activated=self.toggle_recording)
        QShortcut(QKeySequence("T"), self, activated=self.toggle_timeshift)
        QShortcut(QKeySequence("S"), self, activated=self.take_snapshot)
        QShortcut(QKeySequence("F"), self, activated=self.toggle_fullscreen)
        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self._exit_fullscreen_if_needed)
        QShortcut(QKeySequence("Tab"), self, activated=self.toggle_side_panel)

    def _init_tray(self) -> None:
        self.tray = QSystemTrayIcon(get_app_icon(), self)
        self.tray.setToolTip(__app_name__)
        menu = QMenu()
        act_show = menu.addAction("창 열기")
        act_rec = menu.addAction("즉시 녹화 시작/중지")
        menu.addSeparator()
        act_quit = menu.addAction("완전 종료")
        act_show.triggered.connect(self._restore_from_tray)
        act_rec.triggered.connect(self.toggle_recording)
        act_quit.triggered.connect(self._quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self._restore_from_tray() if reason == QSystemTrayIcon.Trigger else None
        )
        self.tray.show()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self._sync_osd_geometry()
        if self._background:
            self._leave_background()

    # --- Closed to the tray: nobody is watching ---
    def _stay_in_tray_on_close(self) -> bool:
        if self.engine.is_recording:
            return True  # only "완전 종료" in the tray menu ends a recording
        # Only schedules that can still run keep the app in the tray (expired ones do not).
        return self.storage.settings.minimize_to_tray and self.scheduler.has_pending()

    def _enter_background(self) -> None:
        """The window was closed but the app stays in the tray: stop showing and playing TV."""
        self._background = True
        self._osd_commit_timer.stop()
        self._pending_osd_idx = None
        self._exit_fullscreen_if_needed()
        self.hide()
        self.osd.hide()
        self._stop_viewing()
        if self.engine.is_recording:
            # The recording goes on without picture and sound until the window is opened again.
            self.engine.recording_stealth = True
            self.lbl_st_mode.setText(f"[스텔스 녹화중] {os.path.basename(self.engine.recording_path)}")
            msg = (
                "녹화는 화면과 소리 없이(스텔스) 계속됩니다.\n"
                "창을 다시 열면 방송 화면으로 돌아오고, 녹화를 끝내려면 트레이 메뉴의 '완전 종료'를 선택하십시오."
            )
        else:
            self._stop_stream()
            msg = "TV 수신을 멈추고, 예약 녹화 대기를 위해 시스템 트레이에서 계속 실행됩니다."
        self.tray.showMessage(__app_name__, msg, QSystemTrayIcon.Information, 3500)

    def _leave_background(self) -> None:
        """The window is open again: back to normal live viewing (a running recording continues)."""
        self._background = False
        ch = self.engine.current_channel
        if self.engine.is_recording and ch is not None:
            self.engine.recording_stealth = False
            self._show_live_picture(ch)
            self.osd.show_banner("실시간 방송 화면 복귀", "녹화는 계속됩니다", ms=3000)
            return
        # Starting the tuner again blocks for a moment: let the window appear first.
        self.lbl_st_mode.setText("TV 수신을 다시 시작하는 중...")
        QTimer.singleShot(50, self._resume_live_after_reopen)

    def _resume_live_after_reopen(self) -> None:
        if self._cleaned_up or self._background or self.engine.daemon_running or self.file_playback_mode:
            return  # closed again, or a schedule / the user already started something
        ch = self.engine.current_channel
        if ch is None:
            last_key = self.storage.settings.last_channel_key
            chs = self.storage.channels
            ch = next((c for c in chs if c.key == last_key), chs[0] if chs else None)
        if ch is not None:
            self.tune_to_channel(ch)  # restarts the tuner that was released on close
        else:
            self.lbl_st_mode.setText("등록된 채널 없음 — 우측 [채널] 탭에서 '자동 검색'을 실행하십시오.")

    def _stop_viewing(self) -> None:
        """Stop whatever the player shows: live picture, timeshift or a recorded file."""
        had_timeshift = self.engine.timeshift_active
        if had_timeshift:
            self.engine.stop_timeshift()
        self.btn_timeshift.setText("⏪ 타임시프트")
        self._timeshift_full_notified = False
        self.file_playback_mode = False
        self.playing_file_path = ""
        self.seek_panel.setVisible(False)
        self.osd.set_caption("")
        try:
            self.mpv.command("stop")
        except Exception:
            pass
        if had_timeshift:
            # The buffer file can be several GB; remove it once the player has let go of it.
            QTimer.singleShot(1500, self.engine.cleanup_timeshift_file)

    def _stop_stream(self) -> None:
        """Release the tuner: nothing is watched or recorded. The channel stays remembered."""
        self.engine.stop_daemon()
        self.lbl_st_mode.setText("창 닫힘 — TV 수신 중지 (트레이에서 대기 중)")
        self.lbl_st_sig.setText("수신 중지")
        self.lbl_st_sig.setStyleSheet("")
        self.lbl_st_av.setText("해상도/음성: -")

    def _show_live_picture(self, ch: VirtualChannel) -> None:
        self.mpv.play(self.engine.live_url)
        self.mpv.pause = False
        self.mpv.speed = 1.0
        self.lbl_st_mode.setText(f"DTV 실시간 | {ch.channel_number_str} {ch.name} (RF {ch.phys_channel})")

    def _quit_app(self) -> None:
        self._quitting = True
        self.close()
        # When the window is hidden in the tray, closing it is not a "last window closed"
        # event, so the process would stay alive without any UI. Quit explicitly.
        app = QApplication.instance()
        if app is not None:
            app.quit()

    # --- Geometry & Window Events ---
    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_dark_titlebar(self)
        QTimer.singleShot(50, self._sync_osd_geometry)
        if not self._side_width_applied:
            self._side_width_applied = True
            QTimer.singleShot(0, self._apply_saved_side_width)

    def _apply_saved_side_width(self) -> None:
        want = self.storage.settings.side_panel_width
        sizes = self.splitter.sizes()
        if want <= 0 or len(sizes) != 2 or not self.side_tabs.isVisible():
            return
        total = sum(sizes)
        left_min = self.splitter.widget(0).minimumSizeHint().width()
        side = max(self.side_tabs.minimumWidth(), min(want, total - left_min))
        if total - side >= left_min:
            self.splitter.setSizes([total - side, side])

    def _on_splitter_moved(self, pos: int, index: int) -> None:
        self._sync_osd_geometry()
        if self.side_tabs.isVisible() and not self.isFullScreen():
            self.storage.settings.side_panel_width = self.splitter.sizes()[1]
            self._splitter_save_timer.start()

    def _on_side_tab_changed(self, index: int) -> None:
        if index == 1:
            self.refresh_epg_table()   # the "now" row and the list are computed when it is filled

    def moveEvent(self, event) -> None:
        super().moveEvent(event)
        self._sync_osd_geometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync_osd_geometry()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if hasattr(self, "osd"):
            if self.isMinimized() or not self.isVisible():
                self.osd.hide()
            else:
                QTimer.singleShot(30, self._sync_osd_geometry)

    def _sync_osd_geometry(self) -> None:
        if not hasattr(self, "osd"):
            return
        if not self.isVisible() or self.isMinimized() or not self.video_view.isVisible():
            self.osd.hide()
            return
        tl = self.video_view.mapToGlobal(QPoint(0, 0))
        self.osd.setGeometry(QRect(tl, self.video_view.size()))
        if not self.osd.isVisible():
            self.osd.show()

    def closeEvent(self, event) -> None:
        if not self._quitting and not self._cleaned_up and self._stay_in_tray_on_close():
            # Closing the window means "not watching": the picture, the sound and (unless a
            # recording needs it) the tuner stop, and the app waits in the tray.
            event.ignore()
            self._enter_background()
            return

        self._final_cleanup()
        super().closeEvent(event)

    def _final_cleanup(self) -> None:
        """Idempotent shutdown used by closeEvent and by QApplication.aboutToQuit (session end)."""
        if self._cleaned_up:
            return
        self._cleaned_up = True
        self._ui_timer.stop()
        self._epg_refresh_timer.stop()
        if self._splitter_save_timer.isActive():
            self._splitter_save_timer.stop()
            self.storage.save_settings()
        if hasattr(self, "osd"):
            self.osd.close()
        self.scheduler.shutdown()
        self.engine.stop_daemon()  # finalizes a running recording and its subtitle files
        try:
            self.mpv.terminate()
        except Exception:
            pass
        self.engine.shutdown()     # after mpv released the timeshift file so it can be deleted
        self.tray.hide()

    def _show_load_warnings(self) -> None:
        msgs = list(self.storage.load_warnings)
        self.storage.load_warnings.clear()
        if msgs:
            QMessageBox.warning(self, "저장 데이터 확인", "\n".join(msgs))

    def _open_recording_folder(self) -> None:
        path = self.storage.settings.recording_dir
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)
        except (OSError, AttributeError) as exc:
            QMessageBox.warning(self, "폴더 열기 실패", f"{path}\n{exc}")

    # --- Channel Tuning & Playback ---
    def _visible_channels(self) -> List[VirtualChannel]:
        s = self.storage.settings
        q = self.edt_ch_filter.text().strip().lower() if hasattr(self, "edt_ch_filter") else ""
        out = []
        for c in self.storage.channels:
            if s.favorites_only and not c.favorite:
                continue
            if not s.show_paid_channels and c.access_controlled:
                continue
            if q and q not in c.name.lower() and q not in c.channel_number_str.lower():
                continue
            out.append(c)
        return out

    def _auto_tune_startup(self) -> None:
        self._sync_osd_geometry()
        if self._cleaned_up or self._background or self.engine.current_channel is not None:
            return
        if not self.storage.channels:
            self.lbl_st_mode.setText("등록된 채널 없음 — 우측 [채널] 탭에서 '자동 검색'을 실행하십시오.")
            return
        last_key = self.storage.settings.last_channel_key
        target = next((c for c in self.storage.channels if c.key == last_key), self.storage.channels[0])
        self.tune_to_channel(target)

    def tune_to_channel(self, ch: VirtualChannel, stealth: bool = False) -> bool:
        """Switch to a live channel. Returns False when refused (recording) or the tuner failed."""
        stealth = stealth or self._background  # nothing is shown while the window is closed
        cur = self.engine.current_channel
        if self.engine.is_recording and cur is not None and cur.key != ch.key:
            # One tuner: changing the channel would silently put another programme into the
            # file being recorded.
            self.osd.show_banner("녹화 중에는 채널을 바꿀 수 없습니다", "녹화를 먼저 중지하십시오 (R)", ms=3000)
            return False
        self.file_playback_mode = False
        self.playing_file_path = ""
        self.seek_panel.setVisible(False)
        self.btn_timeshift.setText("⏪ 타임시프트")
        self._timeshift_full_notified = False
        self.osd.set_caption("")
        if self.engine.timeshift_active:
            # tune_channel() ends the timeshift; delete its buffer once the player has let go of it
            QTimer.singleShot(1500, self.engine.cleanup_timeshift_file)

        url = self.engine.tune_channel(ch)
        if not url:
            return False  # the engine has already reported the cause (status bar + banner)
        self._refresh_audio_combo(ch)
        try:
            # mpv keeps the last manual choice across files; every channel starts on its main audio.
            self.mpv.aid = "auto"
            self.mpv.sub_visibility = False
        except Exception:
            pass
        if stealth:
            self.mpv.command("stop")
            self.lbl_st_mode.setText(f"[스텔스 대기] {ch.channel_number_str} {ch.name}")
        else:
            self._show_live_picture(ch)

        cur_ev, _ = self.engine.current_and_next_epg(ch)
        sub_txt = f"현재 방송: {cur_ev.title}" if cur_ev else f"물리채널 {ch.phys_channel} ({ch.input_type.upper()})"
        self.osd.show_banner(f"{ch.channel_number_str}  {ch.name}", sub_txt)
        self._highlight_active_channel_row(ch)
        self.refresh_epg_table(ch)
        return True

    def _step_channel(self, delta: int) -> None:
        chs = self._visible_channels()
        if not chs:
            return
        cur = self.engine.current_channel
        idx = next((i for i, c in enumerate(chs) if cur and c.key == cur.key), 0)
        nxt = chs[(idx + delta) % len(chs)]
        self.tune_to_channel(nxt)

    def _quick_surf_step(self, delta: int) -> None:
        """Fast Up/Down OSD channel preview (commits tuning 450ms after key release, per SKYTV manual p.9)."""
        chs = self._visible_channels()
        if not chs:
            return
        if self._pending_osd_idx is None:
            cur = self.engine.current_channel
            self._pending_osd_idx = next((i for i, c in enumerate(chs) if cur and c.key == cur.key), 0)
        self._pending_osd_idx = (self._pending_osd_idx + delta) % len(chs)
        cand = chs[self._pending_osd_idx]
        cur_ev, _ = self.engine.current_and_next_epg(cand)
        sub = cur_ev.title if cur_ev else f"RF {cand.phys_channel} — 키를 떼면 전환됩니다"
        self.osd.show_banner(f"▶ {cand.channel_number_str}  {cand.name}", sub, ms=2000)
        self._osd_commit_timer.start(450)

    def _commit_quick_channel_surf(self) -> None:
        chs = self._visible_channels()
        if self._pending_osd_idx is not None and 0 <= self._pending_osd_idx < len(chs):
            target = chs[self._pending_osd_idx]
            self._pending_osd_idx = None
            if not self.engine.current_channel or target.key != self.engine.current_channel.key:
                self.tune_to_channel(target)

    # --- Multi-Audio & Dual-Mono ---
    def _refresh_audio_combo(self, ch: Optional[VirtualChannel] = None) -> None:
        target = ch or self.engine.current_channel
        self.cmb_audio_track.blockSignals(True)
        self.cmb_audio_track.clear()
        if target and target.audio_tracks:
            for idx, tr in enumerate(target.audio_tracks, 1):
                self.cmb_audio_track.addItem(tr.display_name, idx)
        else:
            self.cmb_audio_track.addItem("주음성 (기본)", 1)
        self.cmb_audio_track.setCurrentIndex(0)
        self.cmb_audio_track.blockSignals(False)

    def _on_audio_track_selected(self, combo_idx: int) -> None:
        aid = self.cmb_audio_track.itemData(combo_idx)
        if aid is not None:
            try:
                self.mpv.aid = int(aid)
                self.osd.show_banner("음성 채널 변경", self.cmb_audio_track.currentText(), ms=2200)
            except Exception:
                pass

    def cycle_audio_track(self) -> None:
        n = self.cmb_audio_track.count()
        if n > 1:
            nxt = (self.cmb_audio_track.currentIndex() + 1) % n
            self.cmb_audio_track.setCurrentIndex(nxt)
            self._on_audio_track_selected(nxt)
        else:
            # Cycle Dual-Mono Stereo / Left / Right when single PID
            nxt_dm = (self.cmb_dual_mono.currentIndex() + 1) % self.cmb_dual_mono.count()
            self.cmb_dual_mono.setCurrentIndex(nxt_dm)
            self._apply_audio_channel_mode()

    # libavfilter graphs must be wrapped as lavfi=[...]; the bare "pan=stereo|c0=c0|c1=c0" form is
    # rejected by libmpv (its option parser reads it as filter "pan" with a parameter "stereo|c0").
    DUAL_MONO_FILTERS = {
        "left": "lavfi=[pan=stereo|c0=c0|c1=c0]",
        "right": "lavfi=[pan=stereo|c0=c1|c1=c1]",
        "stereo": "",
    }

    def _apply_audio_channel_mode(self, _index: int = 0, save: bool = True) -> None:
        mode = self.cmb_dual_mono.currentData() or "stereo"
        if save:
            self.storage.settings.audio_channel_mode = mode
            self.storage.save_settings()
        try:
            self.mpv.af = self.DUAL_MONO_FILTERS.get(mode, "")
        except Exception as exc:
            if hasattr(self, "osd"):
                self.osd.show_banner("듀얼모노 전환 실패", str(exc), ms=3000)

    # --- Video / Captions / Volume ---
    def toggle_captions(self) -> None:
        s = self.storage.settings
        s.captions_enabled = not s.captions_enabled
        self.storage.save_settings()
        self.btn_cc.setText("자막 ON" if s.captions_enabled else "자막 OFF")
        self.osd.update()
        self.osd.show_banner("DTV 폐쇄자막", "켜짐 (KS X 5005-1 한글)" if s.captions_enabled else "꺼짐", ms=1800)

    def toggle_deinterlace(self) -> None:
        s = self.storage.settings
        s.deinterlace = not s.deinterlace
        self.storage.save_settings()
        self.mpv.deinterlace = "yes" if s.deinterlace else "no"
        self.osd.show_banner("잔상제거 (디인터레이스)", "활성화 (1080i → 59.94p)" if s.deinterlace else "비활성화", ms=1800)

    def cycle_aspect_ratio(self) -> None:
        order = ["16:9", "16:10", "4:3", "auto", "stretch"]
        cur = self.storage.settings.aspect_ratio
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "16:9"
        self.storage.settings.aspect_ratio = nxt
        self.storage.save_settings()
        self.btn_aspect.setText(f"비율 {nxt}")
        self._apply_aspect_ratio_to_mpv()
        self.osd.show_banner("화면 비율", nxt, ms=1500)

    def _apply_aspect_ratio_to_mpv(self) -> None:
        ar = self.storage.settings.aspect_ratio
        try:
            if ar == "auto":
                self.mpv.keepaspect = True
                self.mpv.video_aspect_override = "-1"
            elif ar == "stretch":
                self.mpv.keepaspect = False
            else:
                self.mpv.keepaspect = True
                self.mpv.video_aspect_override = ar
        except Exception:
            pass

    def toggle_mute(self) -> None:
        s = self.storage.settings
        s.muted = not s.muted
        self.storage.save_settings()
        self.mpv.mute = s.muted
        self.btn_mute.setText("🔇" if s.muted else "🔊")
        self.osd.show_banner("음소거" if s.muted else f"볼륨 {s.volume}%", ms=1400)

    def _on_volume_slider(self, val: int) -> None:
        self.storage.settings.volume = val
        self.lbl_vol.setText(f"{val}%")
        try:
            self.mpv.volume = val
        except Exception:
            pass
        self.storage.save_settings()

    def _adjust_volume(self, step: int) -> None:
        nv = max(0, min(200, self.sld_vol.value() + step))
        self.sld_vol.setValue(nv)
        self.osd.show_banner(f"볼륨 {nv}%", "소프트웨어 증폭 영역" if nv > 100 else "", ms=1200)

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self._exit_fullscreen_if_needed()
        else:
            self.side_tabs.setVisible(False)
            self.ctrl_bar.setVisible(False)
            self.statusBar().setVisible(False)
            self.showFullScreen()
        QTimer.singleShot(50, self._sync_osd_geometry)

    def _exit_fullscreen_if_needed(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.ctrl_bar.setVisible(True)
            self.statusBar().setVisible(True)
            self.side_tabs.setVisible(self.btn_toggle_dock.text() == "패널 접기")
            QTimer.singleShot(50, self._sync_osd_geometry)

    def toggle_side_panel(self) -> None:
        vis = not self.side_tabs.isVisible()
        self.side_tabs.setVisible(vis)
        self.btn_toggle_dock.setText("패널 접기" if vis else "패널 펼치기")
        QTimer.singleShot(30, self._sync_osd_geometry)

    # --- Recording, Timeshift & Snapshot ---
    def toggle_recording(self) -> None:
        if self.engine.is_recording:
            was_stealth = self.engine.recording_stealth
            rec_path, subs = self.engine.stop_recording()
            self._after_recording_stopped(rec_path, subs, was_stealth=was_stealth)
        elif self._background:
            self._start_recording_in_background()
        else:
            if not self.engine.current_channel:
                QMessageBox.information(self, "녹화", "먼저 TV 채널을 수신하십시오.")
                return
            if self.file_playback_mode:
                QMessageBox.information(self, "녹화", "파일 재생 중입니다. 실시간 방송으로 돌아간 뒤 녹화하십시오.")
                return
            path = self.engine.start_recording()
            if not path:
                return  # the engine already reported why the file could not be created
            self._update_rec_button_style(True)
            self.osd.show_banner("● 실시간 무손실 녹화 시작", os.path.basename(path), ms=3000)

    def _start_recording_in_background(self) -> None:
        """Tray menu "녹화 시작" while the window is closed: record without picture and sound."""
        ch = self.engine.current_channel
        if ch is None:
            last_key = self.storage.settings.last_channel_key
            ch = next((c for c in self.storage.channels if c.key == last_key), None)
        if ch is None:
            self.tray.showMessage(__app_name__, "녹화할 채널이 없습니다. 창을 열어 채널을 먼저 수신하십시오.", QSystemTrayIcon.Warning, 4000)
            return
        if not self.tune_to_channel(ch):   # the tuner was released when the window was closed
            self.tray.showMessage(__app_name__, "TV 카드를 열 수 없어 녹화를 시작하지 못했습니다.", QSystemTrayIcon.Warning, 5000)
            return
        path = self.engine.start_recording(stealth=True)
        if not path:
            self._stop_stream()
            self.tray.showMessage(__app_name__, "녹화 파일을 만들 수 없습니다 (저장 폴더/디스크 공간 확인).", QSystemTrayIcon.Warning, 5000)
            return
        self._update_rec_button_style(True)
        self.lbl_st_mode.setText(f"[스텔스 녹화중] {os.path.basename(path)}")
        self.tray.showMessage(__app_name__, f"스텔스 녹화 시작: {os.path.basename(path)}", QSystemTrayIcon.Information, 3500)

    def _after_recording_stopped(
        self, rec_path: str, subs: list, was_stealth: bool = False, note: str = "", handover: bool = False
    ) -> None:
        """
        Bring every recording-related control back in line after a recording ended (any cause).
        handover: another job tunes right away, so neither the picture nor the tuner is touched.
        """
        self._update_rec_button_style(False)
        self.refresh_recordings_table()
        if rec_path:
            sub_note = f" (+ 자막 {len(subs)}파일)" if subs else ""
            self.osd.show_banner(note or "녹화 저장 완료", os.path.basename(rec_path) + sub_note, ms=3500)
        else:
            self.osd.show_banner("녹화된 데이터 없음", note or "수신된 방송 데이터가 없어 파일을 만들지 않았습니다.", ms=4000)
        if handover or self._cleaned_up:
            return
        if self._background:
            # Nobody is watching and nothing is recorded any more: release the tuner.
            if not self.engine.is_recording:
                self._stop_stream()
            return
        ch = self.engine.current_channel
        if was_stealth and ch is not None and not self.file_playback_mode:
            # Stealth recording stopped the picture; show live TV again.
            self._show_live_picture(ch)

    def _prompt_timed_recording(self) -> None:
        if not self.engine.current_channel:
            return
        mins, ok = QInputDialog.getInt(
            self,
            "녹화 종료 시간 지정",
            "현재부터 몇 분 동안 녹화한 뒤 자동 종료할까요?",
            60, 1, 720, 10,
        )
        if not ok:
            return
        if not self.engine.is_recording:
            if self.file_playback_mode:
                QMessageBox.information(self, "녹화", "파일 재생 중입니다. 실시간 방송으로 돌아간 뒤 녹화하십시오.")
                return
            path = self.engine.start_recording(duration_minutes=mins)
            if not path:
                return
            self._update_rec_button_style(True)
            self.osd.show_banner(f"● {mins}분 지정 녹화 시작", os.path.basename(path), ms=3000)
        else:
            self.engine.recording_auto_stop_at = time.time() + mins * 60
            self.osd.show_banner(f"녹화 종료 시간 변경: {mins}분 후 자동 정지", ms=2500)

    def _update_rec_button_style(self, active: bool) -> None:
        self.btn_rec.setText("■ 녹화중지" if active else "● 녹화")
        self.btn_rec.setProperty("recording", "true" if active else "false")
        self.btn_rec.style().unpolish(self.btn_rec)
        self.btn_rec.style().polish(self.btn_rec)

    def toggle_timeshift(self) -> None:
        if self.file_playback_mode:
            return
        if self.engine.timeshift_active:
            self._return_to_live_tv()
        else:
            if not self.engine.current_channel:
                return
            if self.engine.recording_stealth:
                return  # nothing is being shown during a stealth recording
            ts_path = self.engine.start_timeshift()
            if not ts_path:
                return
            self._timeshift_full_notified = False
            self.seek_panel.setVisible(True)
            self.btn_timeshift.setText("⏪ 타임시프트 ON")
            self.osd.set_caption("")  # live captions would run ahead of the delayed picture
            # Wait briefly for initial TS buffer write then open rolling file in mpv
            QTimer.singleShot(700, lambda: self._open_timeshift_file(ts_path))
            self.osd.show_banner("타임시프트 활성화", "일시정지 및 되감기/탐색이 가능합니다.", ms=2500)
        QTimer.singleShot(40, self._sync_osd_geometry)

    def _open_timeshift_file(self, ts_path: str) -> None:
        # The user may have changed channel or returned to live during the 700 ms delay.
        if self.engine.timeshift_active and self.engine.timeshift_path == ts_path and not self.file_playback_mode:
            self.mpv.play(ts_path)

    def _return_to_live_tv(self) -> None:
        self.engine.stop_timeshift()
        self.btn_timeshift.setText("⏪ 타임시프트")
        self.file_playback_mode = False
        self.playing_file_path = ""
        self.seek_panel.setVisible(False)
        if self.engine.current_channel:
            self.mpv.play(self.engine.live_url)
            self.mpv.pause = False
            self.mpv.speed = 1.0
            ch = self.engine.current_channel
            self.lbl_st_mode.setText(f"DTV 실시간 | {ch.channel_number_str} {ch.name} (RF {ch.phys_channel})")
            self.osd.show_banner("실시간 방송 복귀", f"{ch.channel_number_str} {ch.name}", ms=2000)
        QTimer.singleShot(40, self._sync_osd_geometry)
        # The buffer file can be several GB; remove it once the player has let go of it.
        QTimer.singleShot(1500, self.engine.cleanup_timeshift_file)

    def take_snapshot(self) -> None:
        snap_dir = os.path.join(self.storage.settings.recording_dir, "Snapshots")
        ch_name = self.engine.current_channel.name if self.engine.current_channel else "Capture"
        ext = self.storage.settings.snapshot_format
        fname = f"{sanitize_filename(ch_name)}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.{ext}"
        full = os.path.join(snap_dir, fname)
        try:
            os.makedirs(snap_dir, exist_ok=True)
            self.mpv.command("screenshot-to-file", full, "video")
            self.osd.show_banner("📷 정지영상 캡처 저장", fname, ms=2500)
        except Exception as exc:
            QMessageBox.warning(self, "캡처 실패", str(exc))

    # --- File Playback Mode ---
    def play_recorded_file(self, path: str) -> None:
        if not os.path.isfile(path):
            return
        if self.engine.recording_stealth:
            self.osd.show_banner("스텔스 녹화 중", "녹화를 중지한 뒤 파일을 재생하십시오.", ms=3000)
            return
        self.engine.stop_timeshift()
        self.btn_timeshift.setText("⏪ 타임시프트")
        self.file_playback_mode = True
        self.playing_file_path = path
        self.seek_panel.setVisible(True)
        self.osd.set_caption("")
        # The same-named .srt/.smi sidecar is loaded by mpv itself (sub-auto=exact). Calling
        # "sub-add" right after play() fails because the file is not loaded yet.
        self.mpv.sub_visibility = True
        self.mpv.aid = "auto"
        self.mpv.play(path)
        self.mpv.pause = False
        self.btn_play_pause.setText("일시정지")
        self.lbl_st_mode.setText(f"파일 재생 | {os.path.basename(path)}")
        self.osd.show_banner("녹화 파일 재생", os.path.basename(path), ms=2800)
        QTimer.singleShot(600, self._populate_file_audio_tracks)
        QTimer.singleShot(40, self._sync_osd_geometry)

    def _populate_file_audio_tracks(self) -> None:
        if not self.file_playback_mode or self._cleaned_up:   # runs 600 ms after play: the app may be gone
            return
        self.cmb_audio_track.blockSignals(True)
        self.cmb_audio_track.clear()
        for t in (self.mpv.track_list or []):
            if t.get("type") == "audio":
                tid = t.get("id", 1)
                lang = t.get("lang") or "kor"
                codec = t.get("codec") or "ac3"
                self.cmb_audio_track.addItem(f"트랙 {tid} ({lang}, {codec})", tid)
        if self.cmb_audio_track.count() == 0:
            self.cmb_audio_track.addItem("기본 오디오", 1)
        self.cmb_audio_track.blockSignals(False)

    def _toggle_pause(self) -> None:
        self.mpv.pause = not bool(self.mpv.pause)
        self.btn_play_pause.setText("재생" if self.mpv.pause else "일시정지")

    def _seek_relative(self, sec: int) -> None:
        try:
            self.mpv.command("seek", str(sec), "relative")
        except Exception:
            pass

    def _on_seek_released(self) -> None:
        self._seek_dragging = False
        dur = self.mpv.duration or 0
        if dur > 0:
            target = (self.sld_seek.value() / 1000.0) * dur
            try:
                self.mpv.time_pos = target
            except Exception:
                pass

    def _on_speed_changed(self) -> None:
        spd = self.cmb_speed.currentData()
        if spd:
            self.mpv.speed = float(spd)

    # --- Context Menu (Right Click on Video) ---
    def _show_video_context_menu(self, global_pos: QPoint) -> None:
        menu = QMenu(self)
        menu.addAction("전체화면 전환 (F)", self.toggle_fullscreen)
        act_top = menu.addAction("항상 위에 표시")
        act_top.setCheckable(True)
        act_top.setChecked(self.storage.settings.always_on_top)
        act_top.triggered.connect(self._toggle_always_on_top)

        menu.addSeparator()
        # Audio tracks submenu
        sub_aud = menu.addMenu("DTV 다중음성 채널 선택 (A)")
        for i in range(self.cmb_audio_track.count()):
            txt = self.cmb_audio_track.itemText(i)
            act = sub_aud.addAction(txt)
            act.setCheckable(True)
            act.setChecked(i == self.cmb_audio_track.currentIndex())
            act.triggered.connect(lambda checked=False, idx=i: (self.cmb_audio_track.setCurrentIndex(idx), self._on_audio_track_selected(idx)))
        sub_aud.addSeparator()
        for idx_dm, lbl in enumerate(["듀얼모노: 스테레오(양쪽)", "듀얼모노: 좌측(주음성)", "듀얼모노: 우측(부음성)"]):
            act = sub_aud.addAction(lbl)
            act.setCheckable(True)
            act.setChecked(idx_dm == self.cmb_dual_mono.currentIndex())
            act.triggered.connect(lambda checked=False, i=idx_dm: (self.cmb_dual_mono.setCurrentIndex(i), self._apply_audio_channel_mode()))

        # Closed captions submenu
        sub_cc = menu.addMenu("DTV 폐쇄자막 (KS X 5005-1)")
        act_cc_on = sub_cc.addAction("자막 표시 (C)")
        act_cc_on.setCheckable(True)
        act_cc_on.setChecked(self.storage.settings.captions_enabled)
        act_cc_on.triggered.connect(self.toggle_captions)
        sub_cc.addSeparator()
        grp_svc = QActionGroup(sub_cc)
        for svc_no in range(1, 7):
            lbl = f"자막 서비스 {svc_no}" + (" (한국어 기본)" if svc_no == 1 else (" (영어/보조)" if svc_no == 2 else ""))
            if svc_no in self.engine.captions.available_services:
                lbl += " [수신중]"
            a = QAction(lbl, sub_cc, checkable=True)
            a.setChecked(self.storage.settings.caption_service == svc_no)
            a.triggered.connect(lambda checked=False, sn=svc_no: self._set_caption_service(sn))
            grp_svc.addAction(a)
            sub_cc.addAction(a)
        if self.file_playback_mode:
            sub_cc.addSeparator()
            sub_cc.addAction("외부 자막 파일(.srt/.smi) 불러오기...", self._load_external_subtitle)

        # Video options
        sub_vid = menu.addMenu("화면 비율 / 잔상제거")
        act_deint = sub_vid.addAction("1080i 잔상제거 (디인터레이스, D)")
        act_deint.setCheckable(True)
        act_deint.setChecked(self.storage.settings.deinterlace)
        act_deint.triggered.connect(self.toggle_deinterlace)
        sub_vid.addSeparator()
        for ar in ("16:9", "16:10", "4:3", "auto", "stretch"):
            a = sub_vid.addAction(f"화면비율: {ar}")
            a.setCheckable(True)
            a.setChecked(self.storage.settings.aspect_ratio == ar)
            a.triggered.connect(lambda checked=False, r=ar: self._set_aspect_ratio(r))

        # Sleep timer submenu
        sub_sleep = menu.addMenu("취침 예약 (최대절전 종료)")
        sub_sleep.addAction("해제", lambda: self._set_sleep_timer(0))
        for mins in (10, 20, 30, 60, 120, 180):
            sub_sleep.addAction(f"{mins}분 후 최대절전", lambda checked=False, m=mins: self._set_sleep_timer(m))

        menu.addSeparator()
        menu.addAction("● 실시간 녹화 시작/중지 (R)", self.toggle_recording)
        menu.addAction("스텔스 녹화 시작 (화면/소리 끔)", self._start_stealth_recording_now)
        menu.addAction("📷 정지영상 캡처 (S)", self.take_snapshot)
        menu.addAction("녹화 파일 열기...", self._open_external_video_file)
        menu.addSeparator()
        menu.addAction("채널 자동 검색...", self.open_channel_scanner)
        menu.addAction("Windows 11 드라이버 관리자...", self.open_driver_manager)
        menu.addAction("환경설정...", self.open_settings)
        menu.exec(global_pos)

    def _toggle_always_on_top(self) -> None:
        s = self.storage.settings
        s.always_on_top = not s.always_on_top
        self.storage.save_settings()
        self.setWindowFlag(Qt.WindowStaysOnTopHint, s.always_on_top)
        self.show()

    def _set_caption_service(self, svc_no: int) -> None:
        self.storage.settings.caption_service = svc_no
        self.storage.save_settings()
        self.engine.captions.target_service = svc_no
        self.osd.set_caption("")
        self.osd.show_banner(f"자막 서비스 {svc_no} 선택", ms=1800)

    def _set_aspect_ratio(self, ar: str) -> None:
        self.storage.settings.aspect_ratio = ar
        self.storage.save_settings()
        self.btn_aspect.setText(f"비율 {ar}")
        self._apply_aspect_ratio_to_mpv()

    def _set_sleep_timer(self, mins: int) -> None:
        self.scheduler.set_sleep_timer(mins)
        msg = f"{mins}분 후 PC 최대절전 모드로 전환됩니다." if mins > 0 else "취침 예약이 해제되었습니다."
        self.osd.show_banner("취침 예약", msg, ms=2500)

    def _start_stealth_recording_now(self) -> None:
        if not self.engine.current_channel:
            return
        if self.file_playback_mode:
            return
        if not self.engine.is_recording:
            path = self.engine.start_recording(stealth=True)
            if not path:
                return
            if self.engine.timeshift_active:
                self.engine.stop_timeshift()
                self.btn_timeshift.setText("⏪ 타임시프트")
                self.seek_panel.setVisible(False)
            self._update_rec_button_style(True)
            self.mpv.command("stop")
            self.osd.set_caption("")
            self.lbl_st_mode.setText(f"[스텔스 녹화중] {os.path.basename(path)}")

    def _load_external_subtitle(self) -> None:
        f, _ = QFileDialog.getOpenFileName(self, "자막 파일 열기", self.storage.settings.recording_dir, "Subtitles (*.srt *.smi *.ass *.vtt)")
        if f:
            try:
                self.mpv.sub_visibility = True
                self.mpv.command("sub-add", f, "select")
            except Exception:
                pass

    # --- Channels Tab Actions ---
    def refresh_channel_table(self, *_args, select_key: Optional[str] = None) -> None:
        """
        Rebuild the list. The selected row follows its channel (not its row number) through
        filtering and rediscovery; select_key moves the selection to that channel instead.
        Nothing here counts as the user picking a row, so no selection signal is emitted.
        """
        chs = self._visible_channels()
        if select_key is None:
            sel = self._selected_channel()
            select_key = sel.key if sel else ""
        cur_key = self.engine.current_channel.key if self.engine.current_channel else ""
        tbl = self.tbl_channels
        blocked = tbl.blockSignals(True)
        try:
            tbl.setRowCount(len(chs))
            sel_row = -1
            for r, c in enumerate(chs):
                watched = c.key == cur_key
                it_fav = QTableWidgetItem("★" if c.favorite else "☆")
                it_fav.setTextAlignment(Qt.AlignCenter)
                if c.favorite:
                    it_fav.setForeground(QColor("#8fc1ff"))
                it_num = QTableWidgetItem(c.channel_number_str)
                it_num.setData(Qt.UserRole, c.key)
                it_name = QTableWidgetItem(c.name)
                aud_cnt = len(c.audio_tracks)
                aud_tag = f"{aud_cnt}음성" if aud_cnt > 1 else "1음성"
                it_rf = QTableWidgetItem(f"RF {c.phys_channel} ({aud_tag})")

                for col, it in enumerate((it_fav, it_num, it_name, it_rf)):
                    if watched:
                        # Not the selection colour: a watched row and a selected row used to look
                        # the same, as if two channels were selected.
                        it.setBackground(QColor(WATCHED_ROW_COLOR))
                        font = it.font()
                        font.setBold(True)
                        it.setFont(font)
                        it.setToolTip("시청 중인 채널")
                    tbl.setItem(r, col, it)
                if c.key == select_key:
                    sel_row = r
            if sel_row >= 0:
                tbl.selectRow(sel_row)
            else:
                tbl.clearSelection()
                tbl.setCurrentItem(None)
        finally:
            tbl.blockSignals(blocked)

    def _highlight_active_channel_row(self, ch: VirtualChannel) -> None:
        """After a channel change (any way: list, keys, buttons, schedule) the list selects that channel."""
        self.refresh_channel_table(select_key=ch.key)
        row = self.tbl_channels.currentRow()
        if row >= 0:
            self.tbl_channels.scrollToItem(self.tbl_channels.item(row, 1))

    def _selected_channel(self) -> Optional[VirtualChannel]:
        row = self.tbl_channels.currentRow()
        if row < 0:
            return None
        it = self.tbl_channels.item(row, 1)
        if not it:
            return None
        key = it.data(Qt.UserRole)
        return next((c for c in self.storage.channels if c.key == key), None)

    def _on_channel_double_clicked(self, row: int, col: int) -> None:
        ch = self._selected_channel()
        if ch:
            self.tune_to_channel(ch)

    def _on_channel_selected_for_epg(self) -> None:
        ch = self._selected_channel()
        if ch:
            self.refresh_epg_table(ch)

    def _on_ch_filter_toggled(self) -> None:
        self.storage.settings.favorites_only = self.chk_fav_only.isChecked()
        self.storage.settings.show_paid_channels = self.chk_show_paid.isChecked()
        self.storage.save_settings()
        self.refresh_channel_table()

    def open_channel_scanner(self) -> None:
        if self.engine.is_recording:
            QMessageBox.information(self, "채널 검색", "녹화 중에는 채널 검색을 할 수 없습니다. 녹화를 먼저 중지하십시오.")
            return
        was_ch = self.engine.current_channel
        dlg = ChannelScanDialog(self.engine, self)
        dlg.exec()
        self.refresh_channel_table()
        # The scan left the tuner on the last scanned RF and may have rebuilt the channel list:
        # look the previous channel up again and always retune.
        target = None
        if was_ch is not None:
            target = self.storage.find_channel(was_ch.key) or next(
                (
                    c for c in self.storage.channels
                    if (c.input_type, c.phys_channel, c.video_pid) == (was_ch.input_type, was_ch.phys_channel, was_ch.video_pid)
                ),
                None,
            )
        if target is None and self.storage.channels:
            target = self.storage.channels[0]
        if target is not None:
            self.tune_to_channel(target)

    def _add_channel_manual(self) -> None:
        dlg = ChannelEditDialog(None, self)
        if dlg.exec() == ChannelEditDialog.Accepted:
            self.storage.channels.append(dlg.result_channel())
            self.storage.save_channels()
            self.refresh_channel_table()

    def _edit_selected_channel(self) -> None:
        ch = self._selected_channel()
        if not ch:
            return
        old_key = ch.key
        dlg = ChannelEditDialog(ch, self)
        if dlg.exec() == ChannelEditDialog.Accepted:
            dlg.result_channel()
            self.storage.save_channels()
            # Schedules and "last channel" refer to channels by key; follow the edit.
            self.storage.notify_key_remap({old_key: ch.key})
            self.refresh_channel_table()
            self.refresh_schedule_table()

    def _toggle_selected_favorite(self) -> None:
        ch = self._selected_channel()
        if ch:
            ch.favorite = not ch.favorite
            self.storage.save_channels()
            self.refresh_channel_table()

    def _delete_selected_channel(self) -> None:
        ch = self._selected_channel()
        if not ch:
            return
        # Remembered as deleted so that live PSIP discovery does not add it back by itself;
        # an explicit channel scan restores it.
        self.storage.delete_channel(ch.key)
        self.refresh_channel_table()

    # --- EPG Tab Actions ---
    def _epg_target(self) -> Optional[VirtualChannel]:
        """The one channel the guide shows: the watched channel, or a row the user picked since."""
        key = self._epg_channel_key
        if key:
            ch = next((c for c in self.storage.channels if c.key == key), None)
            if ch is not None:
                return ch
        return self.engine.current_channel

    def refresh_epg_table(self, ch: Optional[VirtualChannel] = None) -> None:
        """
        Fill the guide for one channel. `ch` switches the guide to that channel (a channel change
        or a row the user picked); without it the channel shown stays the same, so EIT updates and
        timers can never swap in another channel's programmes.
        """
        if ch is not None:
            self._epg_channel_key = ch.key
        target = self._epg_target()
        tbl = self.tbl_epg
        if not target:
            tbl.setRowCount(0)
            self._epg_next_change = 0
            return
        now_ts = int(time.time())
        # Programmes that are over are of no use in a live guide (per physical mux, not by source_id alone).
        all_events = [e for e in self.engine.epg_events_for(target) if e.end_unix > now_ts]
        events = all_events
        q = self.edt_epg_search.text().strip().lower()
        if q:
            events = [e for e in events if q in e.title.lower() or q in e.description.lower()]

        cur = self.engine.current_channel
        head = f"[{target.channel_number_str} {target.name}]"
        if cur is not None and cur.key == target.key:
            text = f"{head} 시청 중인 채널의 편성표"
        else:
            text = f"{head} 편성표 — 목록에서 선택한 채널 (시청 중 아님)"
        if not all_events:
            text += " · 수신된 편성 정보 없음"
        self.lbl_epg_ch.setText(text)

        # The next moment a programme starts or ends: the list is rebuilt then (see _tick_ui).
        changes = [e.start_unix if e.start_unix > now_ts else e.end_unix for e in all_events]
        self._epg_next_change = min(changes) if changes else 0

        sel_id = None
        row = tbl.currentRow()
        if row >= 0 and tbl.item(row, 0) is not None:
            sel_key, sel_ev, _ = tbl.item(row, 0).data(Qt.UserRole)
            if sel_key == target.key:
                sel_id = sel_ev

        blocked = tbl.blockSignals(True)
        try:
            tbl.setRowCount(len(events))
            sel_row = -1
            for r, ev in enumerate(events):
                st = datetime.fromtimestamp(ev.start_unix)
                et = datetime.fromtimestamp(ev.end_unix)
                t_str = f"{st.strftime('%m/%d %H:%M')}~{et.strftime('%H:%M')}"
                it_time = QTableWidgetItem(t_str)
                it_time.setData(Qt.UserRole, (target.key, ev.event_id, ev.source_id))
                it_title = QTableWidgetItem(ev.title)
                badges_str = " ".join(f"[{b}]" for b in ev.badges)
                if ev.rating:
                    badges_str = f"{ev.rating} {badges_str}".strip()
                it_info = QTableWidgetItem(badges_str)

                is_now = ev.start_unix <= now_ts < ev.end_unix
                for col, it in enumerate((it_time, it_title, it_info)):
                    if is_now:
                        it.setBackground(QColor("#2c4a34"))
                    tbl.setItem(r, col, it)
                if ev.event_id == sel_id:
                    sel_row = r
            if sel_row >= 0:
                tbl.selectRow(sel_row)     # the programme the user had selected stays selected
            else:
                tbl.clearSelection()
                tbl.setCurrentItem(None)
        finally:
            tbl.blockSignals(blocked)
        self._on_epg_row_selected()        # description pane follows (an ETT text may have arrived)

    def _selected_epg_event(self) -> tuple[Optional[VirtualChannel], Optional[EpgEvent]]:
        row = self.tbl_epg.currentRow()
        if row < 0:
            return None, None
        it = self.tbl_epg.item(row, 0)
        if not it:
            return None, None
        ch_key, ev_id, src_id = it.data(Qt.UserRole)
        ch = next((c for c in self.storage.channels if c.key == ch_key), None)
        ev = self.engine.find_epg_event(ch, ev_id)
        return ch, ev

    def _on_epg_row_selected(self) -> None:
        _, ev = self._selected_epg_event()
        if not ev:
            self.txt_epg_desc.clear()
            return
        st = datetime.fromtimestamp(ev.start_unix).strftime("%Y-%m-%d %H:%M")
        et = datetime.fromtimestamp(ev.end_unix).strftime("%H:%M")
        badges = " ".join(f"[{b}]" for b in ev.badges)
        desc = ev.description or "(상세 ETT 설명이 아직 수신되지 않았거나 방송사에서 송출하지 않는 프로그램입니다.)"
        text = f"{ev.title} {badges}\n방영 시각: {st} ~ {et} ({ev.duration_sec // 60}분)\n\n{desc}"
        if self.txt_epg_desc.toPlainText() != text:   # a refresh must not reset the reader's scroll position
            self.txt_epg_desc.setPlainText(text)

    def _schedule_from_selected_epg(self) -> None:
        ch, ev = self._selected_epg_event()
        if not ch or not ev:
            QMessageBox.information(self, "EPG 예약", "편성표에서 예약할 프로그램을 먼저 선택하십시오.")
            return
        st_iso = datetime.fromtimestamp(ev.start_unix).replace(microsecond=0).isoformat()
        et_iso = datetime.fromtimestamp(ev.end_unix).replace(microsecond=0).isoformat()
        draft = RecordingSchedule(
            title=ev.title,
            channel_key=ch.key,
            channel_label=f"{ch.channel_number_str} {ch.name}",
            start_iso=st_iso,
            end_iso=et_iso,
            repeat="once",
            mode="record",
            post_action="none",
        )
        dlg = ScheduleEditDialog(self.storage.channels, sched=draft, parent=self)
        if dlg.exec() == ScheduleEditDialog.Accepted:
            warn = self.scheduler.add_schedule(dlg.result_schedule())
            self.refresh_schedule_table()
            self.side_tabs.setCurrentIndex(2)
            if warn:
                QMessageBox.warning(self, "예약 시간 중복 안내", warn)

    # --- Schedule Tab Actions ---
    def refresh_schedule_table(self) -> None:
        items = self.scheduler.schedules
        self.tbl_sched.setRowCount(len(items))
        rep_map = {"once": "1회", "daily": "매일", "weekly": "매주"}
        mode_map = {"record": "녹화", "stealth": "스텔스녹화", "watch": "시청"}
        for r, s in enumerate(items):
            st_lbl = {"active": "진행중", "waiting": "대기", "expired": "만료", "disabled": "꺼짐"}[self.scheduler.status_of(s)]
            it_st = QTableWidgetItem(st_lbl)
            it_st.setData(Qt.UserRole, s.id)
            t_txt = f"{s.start_dt.strftime('%m/%d %H:%M')}~{s.end_dt.strftime('%H:%M')} ({rep_map.get(s.repeat, s.repeat)})"
            it_time = QTableWidgetItem(t_txt)
            it_ch = QTableWidgetItem(s.channel_label)
            it_title = QTableWidgetItem(f"[{mode_map.get(s.mode, s.mode)}] {s.title}")
            for col, it in enumerate((it_st, it_time, it_ch, it_title)):
                self.tbl_sched.setItem(r, col, it)

    def _selected_schedule(self) -> Optional[RecordingSchedule]:
        row = self.tbl_sched.currentRow()
        if row < 0:
            return None
        it = self.tbl_sched.item(row, 0)
        if not it:
            return None
        sid = it.data(Qt.UserRole)
        return next((s for s in self.scheduler.schedules if s.id == sid), None)

    def _add_schedule_dialog(self) -> None:
        dlg = ScheduleEditDialog(self.storage.channels, default_channel=self.engine.current_channel, parent=self)
        if dlg.exec() == ScheduleEditDialog.Accepted:
            warn = self.scheduler.add_schedule(dlg.result_schedule())
            self.refresh_schedule_table()
            if warn:
                QMessageBox.warning(self, "예약 중복 경고", warn)

    def _edit_schedule_dialog(self) -> None:
        s = self._selected_schedule()
        if not s:
            return
        dlg = ScheduleEditDialog(self.storage.channels, sched=s, parent=self)
        if dlg.exec() == ScheduleEditDialog.Accepted:
            warn = self.scheduler.update_schedule(dlg.result_schedule())
            self.refresh_schedule_table()
            if warn:
                QMessageBox.warning(self, "예약 중복 경고", warn)

    def _toggle_schedule_enabled(self) -> None:
        s = self._selected_schedule()
        if s:
            if not s.enabled and self.scheduler.status_of(s) == "expired":
                QMessageBox.information(self, "예약", "이미 지난 1회 예약입니다. [편집]에서 시각을 바꾸면 다시 사용할 수 있습니다.")
                return
            self.scheduler.set_enabled(s.id, not s.enabled)
            self.refresh_schedule_table()

    def _delete_schedule(self) -> None:
        s = self._selected_schedule()
        if s:
            self.scheduler.remove_schedule(s.id)
            self.refresh_schedule_table()

    def _enter_scheduled_hibernate(self) -> None:
        if not self.scheduler.has_pending():
            QMessageBox.information(self, "최대절전 대기", "앞으로 실행될 예약 녹화가 없습니다. 먼저 예약을 등록하십시오.")
            return
        ans = QMessageBox.question(
            self,
            "예약 대기 최대절전 모드 진입",
            "지금 PC를 최대절전 모드로 전환하시겠습니까?\n예약 시작 40초 전에 Windows 하드웨어 타이머로 자동 복귀하여 녹화를 수행합니다.",
        )
        if ans == QMessageBox.Yes:
            ScheduleController.execute_power_action("hibernate")

    # --- Recordings Tab Actions ---
    def refresh_recordings_table(self) -> None:
        rec_root = self.storage.settings.recording_dir
        files = []
        if os.path.isdir(rec_root):
            for ext in ("*.ts", "*.mp4", "*.mkv", "*.tp", "*.mpg"):
                files.extend(glob.glob(os.path.join(rec_root, "**", ext), recursive=True))
        # stat each file once; a file may vanish (deleted, remux temp renamed) while we list
        rows = []
        for p in files:
            if ".remuxing." in os.path.basename(p):
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            rows.append((st.st_mtime, st.st_size, p))
        rows.sort(reverse=True)
        self.tbl_recs.setRowCount(len(rows))
        for r, (mtime, size, p) in enumerate(rows):
            sz_mb = size / (1024 * 1024)
            dt = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
            it_name = QTableWidgetItem(os.path.basename(p))
            it_name.setData(Qt.UserRole, p)
            it_sz = QTableWidgetItem(f"{sz_mb:,.1f} MB")
            it_dt = QTableWidgetItem(dt)
            self.tbl_recs.setItem(r, 0, it_name)
            self.tbl_recs.setItem(r, 1, it_sz)
            self.tbl_recs.setItem(r, 2, it_dt)

    def _play_selected_recording(self) -> None:
        row = self.tbl_recs.currentRow()
        if row < 0:
            return
        it = self.tbl_recs.item(row, 0)
        if it:
            self.play_recorded_file(it.data(Qt.UserRole))

    def _open_external_video_file(self) -> None:
        f, _ = QFileDialog.getOpenFileName(
            self,
            "녹화/동영상 파일 열기",
            self.storage.settings.recording_dir,
            "Video Files (*.ts *.tp *.mp4 *.mkv *.mpg *.avi);;All Files (*.*)",
        )
        if f:
            self.play_recorded_file(f)

    # --- Settings & Driver Manager ---
    def open_settings(self) -> None:
        dlg = SettingsDialog(self.storage, self)
        if dlg.exec() == SettingsDialog.Accepted:
            self.scheduler.save()
            self.osd.update()
            self.refresh_recordings_table()

    def open_driver_manager(self) -> None:
        DriverManagerDialog(self).exec()

    # --- Background Callbacks (Main Qt Thread) ---
    def _on_caption_ui(self, text: str, service: int) -> None:
        # Live captions belong to the live picture only (not to a file or the delayed timeshift).
        if (
            not self.file_playback_mode
            and not self.engine.timeshift_active
            and not self.engine.recording_stealth
            and not self._background
        ):
            self.osd.set_caption(text)

    def _on_channels_discovered_ui(self, chs: object) -> None:
        self.refresh_channel_table()
        if self.engine.current_channel:
            prev_idx = self.cmb_audio_track.currentIndex()
            self._refresh_audio_combo(self.engine.current_channel)
            if 0 <= prev_idx < self.cmb_audio_track.count():
                self.cmb_audio_track.setCurrentIndex(prev_idx)

    def _on_epg_updated_ui(self, source_id: int) -> None:
        # Kept current whichever tab is open (it used to be refreshed only while the EPG tab was
        # in front, so the tab showed a stale list when it was opened later).
        target = self._epg_target()
        if target is None or target.source_id != source_id:
            return
        if not self._epg_refresh_timer.isActive():
            self._epg_refresh_timer.start()

    def _on_signal_ui(self, sig: dict) -> None:
        if not self.engine.daemon_running:
            return  # a report that was still queued when the tuner was released
        locked = sig.get("locked", False)
        qual = sig.get("quality", 0)
        if locked:
            self.lbl_st_sig.setText(f"신호 LOCK ({qual}%)")
            self.lbl_st_sig.setStyleSheet("color: #7ee787; font-weight: 600;")
        else:
            self.lbl_st_sig.setText("신호 없음")
            self.lbl_st_sig.setStyleSheet("color: #f2cc60;")

    def _on_error_ui(self, msg: str) -> None:
        self.lbl_st_mode.setText(f"오류: {msg}")
        self.osd.show_banner("수신 오류", msg, ms=5000)

    def _schedule_failed(self, job: RecordingSchedule, reason: str) -> None:
        """A scheduled job could not start: free the scheduler slot and say why (no silent miss)."""
        self.scheduler.abort_active(job.id)
        self.refresh_schedule_table()
        self.tray.showMessage(__app_name__, f"예약 실행 실패: {job.title}\n{reason}", QSystemTrayIcon.Warning, 8000)
        self.lbl_st_mode.setText(f"예약 실행 실패: {job.title} — {reason}")

    def _on_schedule_start_ui(self, job: RecordingSchedule) -> None:
        if self._cleaned_up:
            return
        target = next((c for c in self.storage.channels if c.key == job.channel_key), None)
        if not target:
            self._schedule_failed(job, f"예약한 채널({job.channel_label})이 채널 목록에 없습니다.")
            return
        if self.engine.is_recording:
            # A scheduled job takes the single tuner over from a manual recording.
            was_stealth = self.engine.recording_stealth
            rec_path, subs = self.engine.stop_recording()
            self._after_recording_stopped(
                rec_path, subs, was_stealth=was_stealth, note="예약 시작으로 녹화 종료", handover=True
            )
        if job.mode == "watch" and self._background:
            # A viewing reminder is meant to be seen: bring the window back for it.
            self._background = False
            self.showNormal()
            self.activateWindow()
            self._sync_osd_geometry()
        # While the window is closed, a scheduled recording runs without picture and sound too.
        stealth = job.mode == "stealth" or self._background
        if not self.tune_to_channel(target, stealth=stealth):
            self._schedule_failed(job, "TV 카드를 열 수 없어 채널을 수신하지 못했습니다.")
            if self._background and not self.engine.is_recording:
                self._stop_stream()
            return
        self._sched_rec_path = ""
        if job.mode in ("record", "stealth"):
            path = self.engine.start_recording(custom_title=job.title, stealth=stealth)
            if not path:
                self._schedule_failed(job, "녹화 파일을 만들 수 없습니다 (저장 폴더/디스크 공간 확인).")
                if self._background:
                    self._stop_stream()
                return
            self._sched_rec_path = path
            self._update_rec_button_style(True)
            if stealth:
                self.lbl_st_mode.setText(f"[스텔스 녹화중] {os.path.basename(path)}")
            self.tray.showMessage(__app_name__, f"예약 녹화 시작: {job.title}\n{os.path.basename(path)}", QSystemTrayIcon.Information, 3500)
        self.refresh_schedule_table()

    def _on_schedule_stop_ui(self, job: RecordingSchedule, cancelled: bool = False) -> None:
        if self._cleaned_up:
            return
        # Only stop the file this job started; a manual recording begun later is left alone.
        if self.engine.is_recording and self._sched_rec_path and self.engine.recording_path == self._sched_rec_path:
            was_stealth = self.engine.recording_stealth
            rec_path, subs = self.engine.stop_recording()
            self._after_recording_stopped(rec_path, subs, was_stealth=was_stealth)
            title = "예약 녹화 취소됨" if cancelled else "예약 녹화 완료"
            self.tray.showMessage(__app_name__, f"{title}: {os.path.basename(rec_path) or job.title}", QSystemTrayIcon.Information, 3500)
        self._sched_rec_path = ""
        self.refresh_schedule_table()

        if cancelled:
            return  # deleted/disabled by the user: never run the post action (e.g. shutdown)
        if job.post_action == "close":
            self._quit_app()
        elif job.post_action in ("sleep", "hibernate", "shutdown"):
            # Let a running MP4/MKV remux finish first; _tick_ui executes the action afterwards.
            self._pending_power_action = job.post_action
            self._power_wait_ticks = 0

    def _on_recording_finished_ui(self, info: object) -> None:
        """The engine ended a recording by itself (timer, write error, tuner loss)."""
        if self._cleaned_up or not isinstance(info, dict):
            return
        reason = info.get("reason", "")
        note = {"timer": "지정 시간 녹화 완료", "error": "녹화 중단됨"}.get(reason, "")
        self._sched_rec_path = ""
        was_stealth = bool(info.get("stealth", False))
        self._after_recording_stopped(
            info.get("path", ""), info.get("subtitles", []), was_stealth=was_stealth, note=note
        )
        msg = info.get("message", "")
        if reason == "error" and msg:
            self.lbl_st_mode.setText(f"오류: {msg}")
            self.tray.showMessage(__app_name__, msg, QSystemTrayIcon.Warning, 8000)
        elif self._background and info.get("path"):
            self.tray.showMessage(
                __app_name__, f"녹화 저장 완료: {os.path.basename(info['path'])}", QSystemTrayIcon.Information, 3500
            )

    def _on_sleep_timer_due_ui(self) -> None:
        if self.engine.is_recording:
            rec_path, subs = self.engine.stop_recording()
            self._after_recording_stopped(rec_path, subs)
        self._pending_power_action = "hibernate"
        self._power_wait_ticks = 0

    # --- Periodic UI Status Tick ---
    def _tick_ui(self) -> None:
        # Video resolution & audio codec status
        try:
            w = self.mpv.width
            h = self.mpv.height
            fps = self.mpv.estimated_vf_fps or self.mpv.container_fps
            acodec = (self.mpv.audio_codec_name or "").upper()
            if w and h:
                fps_str = f" {fps:.2f}fps" if fps else ""
                aud_str = f" | {acodec}" if acodec else ""
                self.lbl_st_av.setText(f"{w}x{h}{fps_str}{aud_str}")
        except Exception:
            pass

        # A programme started or ended: move the "now" row and drop what is over.
        if self._epg_next_change and time.time() >= self._epg_next_change:
            self.refresh_epg_table()

        # Keep the PC awake during manual recordings as well (scheduled ones already do).
        self.scheduler.set_keep_awake(self.engine.is_recording or self.engine.pending_remux > 0)

        # Post action (sleep/hibernate/shutdown) waits for an unfinished remux, at most 30 minutes.
        if self._pending_power_action:
            self._power_wait_ticks += 1
            if self.engine.pending_remux == 0 or self._power_wait_ticks > 3600:
                action, self._pending_power_action = self._pending_power_action, ""
                if not self.engine.is_recording:
                    ScheduleController.execute_power_action(action)

        # Timeshift buffer limit reached: tell the user once instead of silently freezing at the end.
        if self.engine.timeshift_active and self.engine.timeshift_full and not self._timeshift_full_notified:
            self._timeshift_full_notified = True
            self.osd.show_banner(
                "타임시프트 버퍼 한도 도달",
                f"{self.storage.settings.timeshift_minutes}분 버퍼가 가득 찼습니다. [실시간 방송 복귀]를 누르십시오.",
                ms=6000,
            )

        # Recording live size & elapsed timer
        if self.engine.is_recording:
            el = int(time.time() - self.engine.recording_started_at)
            mb = self.engine.recording_bytes / (1024 * 1024)
            mm, ss = divmod(el, 60)
            hh, mm = divmod(mm, 60)
            rem_txt = ""
            if self.engine.recording_auto_stop_at:
                rem = max(0, int(self.engine.recording_auto_stop_at - time.time()))
                rem_txt = f" (-{rem // 60}m)"
            self.lbl_st_rec.setText(f"● REC {hh:02d}:{mm:02d}:{ss:02d} ({mb:,.1f} MB){rem_txt}  ")
        else:
            slp = self.scheduler.remaining_sleep_seconds()
            self.lbl_st_rec.setText(f"취침 {slp // 60}m{slp % 60:02d}s  " if slp is not None else "")

        # Seekbar update during Timeshift or File Playback
        if self.seek_panel.isVisible() and not self._seek_dragging:
            try:
                pos = self.mpv.time_pos or 0.0
                dur = self.mpv.duration or 0.0
                if dur > 0:
                    self.sld_seek.setValue(int((pos / dur) * 1000))
                self.lbl_seek_time.setText(f"{self._fmt_mmss(pos)} / {self._fmt_mmss(dur)}")
            except Exception:
                pass

    @staticmethod
    def _fmt_mmss(sec: float) -> str:
        s = max(0, int(sec))
        h, rem = divmod(s, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
