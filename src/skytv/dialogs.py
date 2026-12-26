"""
Dialogs for SKYTV HD RED Studio:
- ChannelScanDialog (Cable 1~135 / Air 2~69 / Partial fast scan / Modulation)
- ChannelEditDialog (Manual channel add & channel edit)
- ScheduleEditDialog (Once / Daily / Weekly / Stealth / Post-recording power action)
- SettingsDialog (Recording folder, format, caption style/offset, timeshift, padding)
- DriverManagerDialog (Windows 11 x64 driver status, HVCI check, Install/Backup/Repair)
"""
from __future__ import annotations

from datetime import datetime, timedelta
import threading
from typing import List, Optional

from PySide6.QtCore import QDateTime, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateTimeEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .driver_manager import diagnose_driver, open_core_isolation_settings, run_driver_action
from .engine import BroadcastEngine
from .psip import AudioTrackInfo, VirtualChannel
from .scheduler import RecordingSchedule
from .storage import StorageManager
from .theme import apply_dark_titlebar


class BaseDarkDialog(QDialog):
    def showEvent(self, event) -> None:
        super().showEvent(event)
        apply_dark_titlebar(self)


class ChannelScanDialog(BaseDarkDialog):
    progress_sig = Signal(int, int, int, str)
    done_sig = Signal(object)

    def __init__(self, engine: BroadcastEngine, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.engine = engine
        self.setWindowTitle("디지털 TV 채널 검색 (SKYTV HD RED)")
        self.resize(520, 420)

        lay = QVBoxLayout(self)
        grp = QGroupBox("검색 조건")
        form = QFormLayout(grp)

        self.cmb_input = QComboBox()
        self.cmb_input.addItem("케이블 유선 / 공청 DTV (Cable 1~135)", "cable")
        self.cmb_input.addItem("안테나 공중파 DTV (Air UHF/VHF 2~69)", "air")
        self.cmb_input.currentIndexChanged.connect(self._on_mode_changed)

        self.cmb_mod = QComboBox()
        self.cmb_mod.addItem("8VSB (대한민국 공중파 / 8VSB 공청·케이블 표준)", "8vsb")
        self.cmb_mod.addItem("QAM256 (디지털 케이블 ClearQAM 256)", "qam256")
        self.cmb_mod.addItem("QAM64 (디지털 케이블 ClearQAM 64)", "qam64")

        range_row = QHBoxLayout()
        self.spn_start = QSpinBox(); self.spn_start.setRange(1, 135); self.spn_start.setValue(14)
        self.spn_end = QSpinBox(); self.spn_end.setRange(1, 135); self.spn_end.setValue(30)
        btn_full = QPushButton("전체 대역")
        btn_fast = QPushButton("국내 지상파 주력(14~30)")
        btn_full.clicked.connect(self._set_full_range)
        btn_fast.clicked.connect(lambda: (self.spn_start.setValue(14), self.spn_end.setValue(30)))
        range_row.addWidget(self.spn_start)
        range_row.addWidget(QLabel("~"))
        range_row.addWidget(self.spn_end)
        range_row.addWidget(btn_fast)
        range_row.addWidget(btn_full)

        self.chk_preserve = QCheckBox("기존에 편집한 채널 이름 및 즐겨찾기 유지")
        self.chk_preserve.setChecked(True)
        self.chk_replace = QCheckBox("선택한 입력 모드의 기존 채널 목록을 초기화하고 새로 구성")
        self.chk_replace.setChecked(False)

        form.addRow("신호 입력:", self.cmb_input)
        form.addRow("변조 방식:", self.cmb_mod)
        form.addRow("물리 채널 범위:", range_row)
        form.addRow("", self.chk_preserve)
        form.addRow("", self.chk_replace)
        lay.addWidget(grp)

        self.prog = QProgressBar()
        self.lbl_status = QLabel("대기 중 — 부분 범위(예: 14~30)로 검색하면 약 15~25초 내에 완료됩니다.")
        self.lbl_status.setObjectName("SecondaryLabel")
        self.log_list = QListWidget()
        lay.addWidget(self.prog)
        lay.addWidget(self.lbl_status)
        lay.addWidget(self.log_list, 1)

        btns = QHBoxLayout()
        btns.addStretch()
        self.btn_start = QPushButton("채널 검색 시작")
        self.btn_start.setObjectName("PrimaryButton")
        self.btn_cancel = QPushButton("중지")
        self.btn_cancel.setEnabled(False)
        self.btn_close = QPushButton("닫기")
        btns.addWidget(self.btn_start)
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_close)
        lay.addLayout(btns)

        self._scanning = False
        self._close_when_done = False
        self.btn_start.clicked.connect(self._start_scan)
        self.btn_cancel.clicked.connect(self.engine.cancel_scan)
        self.btn_close.clicked.connect(self.accept)
        self.progress_sig.connect(self._on_progress)
        self.done_sig.connect(self._on_done)

    def _request_close_during_scan(self) -> bool:
        """X / Esc during a scan: cancel it and close only after the scan thread has finished."""
        if not self._scanning:
            return False
        self._close_when_done = True
        self.engine.cancel_scan()
        self.lbl_status.setText("검색을 중지하는 중입니다...")
        return True

    def reject(self) -> None:
        if not self._request_close_during_scan():
            super().reject()

    def closeEvent(self, event) -> None:
        if self._request_close_during_scan():
            event.ignore()
        else:
            super().closeEvent(event)

    def _on_mode_changed(self) -> None:
        self._set_full_range()

    def _set_full_range(self) -> None:
        if self.cmb_input.currentData() == "air":
            self.spn_start.setValue(2)
            self.spn_end.setValue(69)
        else:
            self.spn_start.setValue(1)
            self.spn_end.setValue(135)

    def _start_scan(self) -> None:
        s = min(self.spn_start.value(), self.spn_end.value())
        e = max(self.spn_start.value(), self.spn_end.value())
        self.log_list.clear()
        self.btn_start.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.btn_close.setEnabled(False)
        self._scanning = True
        self._close_when_done = False
        self.engine.scan_channels(
            input_type=self.cmb_input.currentData(),
            ch_start=s,
            ch_end=e,
            modulation=self.cmb_mod.currentData(),
            replace_existing_mode=self.chk_replace.isChecked(),
            preserve_names=self.chk_preserve.isChecked(),
            on_progress=lambda idx, tot, ch, msg: self.progress_sig.emit(idx, tot, ch, msg),
            on_done=lambda found: self.done_sig.emit(found),
        )

    def _on_progress(self, idx: int, tot: int, phys: int, msg: str) -> None:
        self.prog.setMaximum(tot)
        self.prog.setValue(idx)
        self.lbl_status.setText(msg)
        if msg.startswith("발견:"):
            self.log_list.addItem(f"[RF {phys}] {msg}")
            self.log_list.scrollToBottom()

    def _on_done(self, found: list) -> None:
        self._scanning = False
        self.btn_start.setEnabled(True)
        self.btn_cancel.setEnabled(False)
        self.btn_close.setEnabled(True)
        self.lbl_status.setText(f"채널 검색 완료: 총 {len(found)}개 가상 채널 수신 확인")
        if self._close_when_done:
            self.accept()


class ChannelEditDialog(BaseDarkDialog):
    def __init__(self, ch: Optional[VirtualChannel] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._orig = ch
        self.setWindowTitle("채널 편집" if ch else "수동 채널 추가")
        self.resize(400, 320)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.cmb_input = QComboBox()
        self.cmb_input.addItem("케이블 (Cable)", "cable")
        self.cmb_input.addItem("안테나 (Air)", "air")
        if ch and ch.input_type == "air":
            self.cmb_input.setCurrentIndex(1)

        self.spn_phys = QSpinBox(); self.spn_phys.setRange(1, 135); self.spn_phys.setValue(ch.phys_channel if ch else 14)
        # ATSC major/minor are 10-bit numbers (0..1023); a narrower range would silently
        # change an existing channel's number when the dialog is saved.
        self.spn_major = QSpinBox(); self.spn_major.setRange(0, 1023); self.spn_major.setValue(ch.major if ch else 14)
        self.spn_minor = QSpinBox(); self.spn_minor.setRange(0, 1023); self.spn_minor.setValue(ch.minor if ch else 1)
        self.cmb_mod = QComboBox()
        self.cmb_mod.addItem("8VSB", "8vsb")
        self.cmb_mod.addItem("QAM256", "qam256")
        self.cmb_mod.addItem("QAM64", "qam64")
        idx_mod = self.cmb_mod.findData((ch.modulation if ch else "8vsb") or "8vsb")
        if idx_mod >= 0:
            self.cmb_mod.setCurrentIndex(idx_mod)
        self.edt_name = QLineEdit(ch.name if ch else "")
        self.spn_vpid = QSpinBox(); self.spn_vpid.setRange(16, 8190); self.spn_vpid.setValue(ch.video_pid if ch else 17)
        self.spn_apid = QSpinBox(); self.spn_apid.setRange(16, 8190)
        self.spn_apid.setValue(ch.audio_tracks[0].pid if (ch and ch.audio_tracks) else 20)
        self.chk_fav = QCheckBox("즐겨찾기 채널 지정")
        self.chk_fav.setChecked(ch.favorite if ch else False)

        form.addRow("신호 입력:", self.cmb_input)
        form.addRow("물리 RF 채널:", self.spn_phys)
        form.addRow("변조 방식:", self.cmb_mod)
        form.addRow("가상 주 채널(Major):", self.spn_major)
        form.addRow("가상 부 채널(Minor):", self.spn_minor)
        form.addRow("채널 이름:", self.edt_name)
        form.addRow("비디오 PID (10진수):", self.spn_vpid)
        form.addRow("주음성 PID (10진수):", self.spn_apid)
        form.addRow("", self.chk_fav)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        ok = QPushButton("저장"); ok.setObjectName("PrimaryButton")
        cancel = QPushButton("취소")
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        lay.addLayout(btns)

    def result_channel(self) -> VirtualChannel:
        name = self.edt_name.text().strip() or f"CH {self.spn_phys.value()}"
        if self._orig:
            tracks = list(self._orig.audio_tracks)
            if tracks:
                tracks[0].pid = self.spn_apid.value()
            else:
                tracks = [AudioTrackInfo(pid=self.spn_apid.value())]
            self._orig.input_type = self.cmb_input.currentData()
            self._orig.phys_channel = self.spn_phys.value()
            self._orig.major = self.spn_major.value()
            self._orig.minor = self.spn_minor.value()
            self._orig.name = name
            if self._orig.video_pid != self.spn_vpid.value():
                if self._orig.pcr_pid == self._orig.video_pid:
                    self._orig.pcr_pid = self.spn_vpid.value()
                self._orig.video_pid = self.spn_vpid.value()
            self._orig.audio_tracks = tracks
            self._orig.modulation = self.cmb_mod.currentData()
            self._orig.favorite = self.chk_fav.isChecked()
            return self._orig
        return VirtualChannel(
            input_type=self.cmb_input.currentData(),
            phys_channel=self.spn_phys.value(),
            major=self.spn_major.value(),
            minor=self.spn_minor.value(),
            name=name,
            program_number=1 if self.spn_vpid.value() < 0x20 else 2,
            video_pid=self.spn_vpid.value(),
            pcr_pid=self.spn_vpid.value(),
            audio_tracks=[AudioTrackInfo(pid=self.spn_apid.value())],
            modulation=self.cmb_mod.currentData(),
            favorite=self.chk_fav.isChecked(),
        )


class ScheduleEditDialog(BaseDarkDialog):
    WEEKDAY_NAMES = ["월", "화", "수", "목", "금", "토", "일"]

    def __init__(
        self,
        channels: List[VirtualChannel],
        sched: Optional[RecordingSchedule] = None,
        default_channel: Optional[VirtualChannel] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._channels = channels
        self._orig = sched
        self.setWindowTitle("예약 녹화 편집" if sched else "새 예약 녹화 등록")
        self.resize(460, 400)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.edt_title = QLineEdit(sched.title if sched else "예약 녹화")
        self.cmb_channel = QComboBox()
        sel_idx = 0
        target_key = sched.channel_key if sched else (default_channel.key if default_channel else "")
        for idx, c in enumerate(channels):
            self.cmb_channel.addItem(f"{c.channel_number_str} {c.name} (RF {c.phys_channel})", c.key)
            if c.key == target_key:
                sel_idx = idx
        self.cmb_channel.setCurrentIndex(sel_idx)

        now = datetime.now().replace(second=0, microsecond=0)
        st = sched.start_dt if sched else (now + timedelta(minutes=5))
        et = sched.end_dt if sched else (now + timedelta(minutes=65))

        self.dt_start = QDateTimeEdit(QDateTime(st.year, st.month, st.day, st.hour, st.minute, st.second))
        self.dt_start.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_start.setCalendarPopup(True)

        self.dt_end = QDateTimeEdit(QDateTime(et.year, et.month, et.day, et.hour, et.minute, et.second))
        self.dt_end.setDisplayFormat("yyyy-MM-dd HH:mm:ss")
        self.dt_end.setCalendarPopup(True)

        self.cmb_repeat = QComboBox()
        self.cmb_repeat.addItem("1회 실행", "once")
        self.cmb_repeat.addItem("매일 반복", "daily")
        self.cmb_repeat.addItem("매주 지정 요일 반복", "weekly")
        if sched:
            idx_r = self.cmb_repeat.findData(sched.repeat)
            if idx_r >= 0:
                self.cmb_repeat.setCurrentIndex(idx_r)

        wk_row = QHBoxLayout()
        self.wk_checks: List[QCheckBox] = []
        active_wks = set(sched.weekdays) if (sched and sched.weekdays) else {st.weekday()}
        for i, wname in enumerate(self.WEEKDAY_NAMES):
            cb = QCheckBox(wname)
            cb.setChecked(i in active_wks)
            self.wk_checks.append(cb)
            wk_row.addWidget(cb)

        self.cmb_mode = QComboBox()
        self.cmb_mode.addItem("일반 녹화 (화면·음성 재생 + 저장)", "record")
        self.cmb_mode.addItem("스텔스 녹화 (화면·소리 출력 없이 백그라운드 저장)", "stealth")
        self.cmb_mode.addItem("예약 시청 (녹화 없이 해당 채널로 자동 전환)", "watch")
        if sched:
            idx_m = self.cmb_mode.findData(sched.mode)
            if idx_m >= 0:
                self.cmb_mode.setCurrentIndex(idx_m)

        self.cmb_post = QComboBox()
        self.cmb_post.addItem("현상태 유지", "none")
        self.cmb_post.addItem("프로그램 종료", "close")
        self.cmb_post.addItem("절전 모드 전환", "sleep")
        self.cmb_post.addItem("최대절전 모드 전환", "hibernate")
        self.cmb_post.addItem("PC 시스템 종료", "shutdown")
        if sched:
            idx_p = self.cmb_post.findData(sched.post_action)
            if idx_p >= 0:
                self.cmb_post.setCurrentIndex(idx_p)

        form.addRow("프로그램 제목:", self.edt_title)
        form.addRow("대상 채널:", self.cmb_channel)
        form.addRow("시작 시각:", self.dt_start)
        form.addRow("종료 시각:", self.dt_end)
        form.addRow("반복 주기:", self.cmb_repeat)
        form.addRow("요일 (매주):", wk_row)
        form.addRow("시작 시 동작:", self.cmb_mode)
        form.addRow("종료 후 동작:", self.cmb_post)
        lay.addLayout(form)

        note = QLabel("※ PC가 절전/최대절전 상태여도 Windows 하드웨어 기상 타이머로 40초 전 자동 복귀하여 녹화합니다.")
        note.setWordWrap(True)
        note.setObjectName("SecondaryLabel")
        lay.addWidget(note)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_ok = QPushButton("예약 저장"); btn_ok.setObjectName("PrimaryButton")
        btn_cancel = QPushButton("취소")
        btn_ok.clicked.connect(self._validate_and_accept)
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_ok)
        btns.addWidget(btn_cancel)
        lay.addLayout(btns)

    def _validate_and_accept(self) -> None:
        if self.cmb_channel.count() == 0:
            QMessageBox.warning(self, "채널 없음", "먼저 채널 검색으로 수신 채널을 등록하십시오.")
            return
        if not self.cmb_channel.currentData():
            QMessageBox.warning(self, "채널 선택", "예약할 채널이 없습니다. 먼저 채널 검색으로 채널을 등록하십시오.")
            return
        if self.dt_end.dateTime() <= self.dt_start.dateTime():
            QMessageBox.warning(self, "시간 오류", "종료 시각은 시작 시각보다 뒤여야 합니다.")
            return
        repeat = self.cmb_repeat.currentData()
        if repeat == "weekly" and not any(cb.isChecked() for cb in self.wk_checks):
            QMessageBox.warning(self, "요일 선택", "매주 반복 예약은 요일을 하나 이상 선택해야 합니다.")
            return
        if repeat == "once" and self.dt_end.dateTime().toPython() <= datetime.now():
            QMessageBox.warning(self, "시간 오류", "종료 시각이 이미 지났습니다. 1회 예약은 앞으로의 시각이어야 합니다.")
            return
        if repeat != "once" and self.dt_start.dateTime().secsTo(self.dt_end.dateTime()) >= 24 * 3600:
            QMessageBox.warning(self, "시간 오류", "반복 예약의 녹화 길이는 24시간보다 짧아야 합니다.")
            return
        self.accept()

    def result_schedule(self) -> RecordingSchedule:
        ch_key = self.cmb_channel.currentData() or ""
        ch_lbl = self.cmb_channel.currentText().split(" (RF")[0]
        st_iso = self.dt_start.dateTime().toPython().replace(microsecond=0).isoformat()
        et_iso = self.dt_end.dateTime().toPython().replace(microsecond=0).isoformat()
        wks = [i for i, cb in enumerate(self.wk_checks) if cb.isChecked()]
        item = RecordingSchedule(
            title=self.edt_title.text().strip() or "예약 녹화",
            channel_key=ch_key,
            channel_label=ch_lbl,
            start_iso=st_iso,
            end_iso=et_iso,
            repeat=self.cmb_repeat.currentData(),
            weekdays=wks,
            mode=self.cmb_mode.currentData(),
            post_action=self.cmb_post.currentData(),
            enabled=True,
        )
        if self._orig:
            item.id = self._orig.id
        return item


class SettingsDialog(BaseDarkDialog):
    def __init__(self, storage: StorageManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.storage = storage
        s = storage.settings
        self.setWindowTitle("환경설정")
        self.resize(520, 480)

        lay = QVBoxLayout(self)

        grp_rec = QGroupBox("녹화 및 타임시프트")
        f_rec = QFormLayout(grp_rec)
        rec_row = QHBoxLayout()
        self.edt_rec_dir = QLineEdit(s.recording_dir)
        btn_rec = QPushButton("폴더 선택")
        btn_rec.clicked.connect(lambda: self._pick_dir(self.edt_rec_dir))
        rec_row.addWidget(self.edt_rec_dir, 1); rec_row.addWidget(btn_rec)

        ts_row = QHBoxLayout()
        self.edt_ts_dir = QLineEdit(s.timeshift_dir)
        btn_ts = QPushButton("폴더 선택")
        btn_ts.clicked.connect(lambda: self._pick_dir(self.edt_ts_dir))
        ts_row.addWidget(self.edt_ts_dir, 1); ts_row.addWidget(btn_ts)

        self.cmb_fmt = QComboBox()
        self.cmb_fmt.addItem("원본 무손실 TS (.ts — 화질 무손실·다중음성·폐쇄자막 보존, 권장)", "ts")
        self.cmb_fmt.addItem("TS 녹화 후 MP4 무손실 리먹싱 (.mp4, FFmpeg)", "mp4")
        self.cmb_fmt.addItem("TS 녹화 후 MKV 무손실 리먹싱 (.mkv, FFmpeg)", "mkv")
        idx_f = self.cmb_fmt.findData(s.remux_format)
        if idx_f >= 0:
            self.cmb_fmt.setCurrentIndex(idx_f)

        self.spn_ts_min = QSpinBox(); self.spn_ts_min.setRange(5, 240); self.spn_ts_min.setValue(s.timeshift_minutes); self.spn_ts_min.setSuffix(" 분")
        self.spn_pre = QSpinBox(); self.spn_pre.setRange(0, 600); self.spn_pre.setValue(s.pre_padding_sec); self.spn_pre.setSuffix(" 초 전")
        self.spn_post = QSpinBox(); self.spn_post.setRange(0, 900); self.spn_post.setValue(s.post_padding_sec); self.spn_post.setSuffix(" 초 후")
        self.chk_sub_sidecar = QCheckBox("녹화 시 수신된 한글 자막을 .srt 및 .smi 파일로 자동 추출 저장")
        self.chk_sub_sidecar.setChecked(s.save_caption_sidecar)

        f_rec.addRow("녹화 저장 위치:", rec_row)
        f_rec.addRow("녹화 컨테이너:", self.cmb_fmt)
        f_rec.addRow("타임시프트 폴더:", ts_row)
        f_rec.addRow("타임시프트 버퍼:", self.spn_ts_min)
        f_rec.addRow("예약 사전 여유:", self.spn_pre)
        f_rec.addRow("예약 사후 여유:", self.spn_post)
        f_rec.addRow("", self.chk_sub_sidecar)
        lay.addWidget(grp_rec)

        grp_cc = QGroupBox("대한민국 DTV 폐쇄자막 (KS X 5005-1 / CEA-708) 및 화면")
        f_cc = QFormLayout(grp_cc)
        self.spn_cc_font = QSpinBox(); self.spn_cc_font.setRange(12, 48); self.spn_cc_font.setValue(s.caption_font_size); self.spn_cc_font.setSuffix(" pt")
        self.spn_cc_x = QSpinBox(); self.spn_cc_x.setRange(-300, 300); self.spn_cc_x.setValue(s.caption_offset_x); self.spn_cc_x.setSuffix(" px")
        self.spn_cc_y = QSpinBox(); self.spn_cc_y.setRange(-300, 300); self.spn_cc_y.setValue(s.caption_offset_y); self.spn_cc_y.setSuffix(" px")
        self.spn_cc_bg = QSpinBox(); self.spn_cc_bg.setRange(0, 255); self.spn_cc_bg.setValue(s.caption_bg_opacity)
        self.cmb_snap = QComboBox(); self.cmb_snap.addItems(["png", "jpg"]); self.cmb_snap.setCurrentText(s.snapshot_format)
        self.chk_tray = QCheckBox("예약 녹화가 남아 있으면 창을 닫아도 트레이에서 대기 (TV 수신은 중지)")
        self.chk_tray.setToolTip(
            "녹화 중에 창을 닫으면 이 설정과 관계없이 화면·소리 없이(스텔스) 계속 녹화합니다.\n"
            "녹화를 끝내고 프로그램을 종료하려면 트레이 메뉴의 '완전 종료'를 선택하십시오."
        )
        self.chk_tray.setChecked(s.minimize_to_tray)

        f_cc.addRow("자막 글꼴 크기:", self.spn_cc_font)
        f_cc.addRow("자막 가로 위치(X):", self.spn_cc_x)
        f_cc.addRow("자막 세로 위치(Y):", self.spn_cc_y)
        f_cc.addRow("자막 반투명 배경(0~255):", self.spn_cc_bg)
        f_cc.addRow("정지영상 포맷:", self.cmb_snap)
        f_cc.addRow("", self.chk_tray)
        lay.addWidget(grp_cc)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_ok = QPushButton("적용"); btn_ok.setObjectName("PrimaryButton")
        btn_cancel = QPushButton("취소")
        btn_ok.clicked.connect(self._save_and_accept)
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(btn_ok)
        btns.addWidget(btn_cancel)
        lay.addLayout(btns)

    def _pick_dir(self, target: QLineEdit) -> None:
        d = QFileDialog.getExistingDirectory(self, "폴더 선택", target.text())
        if d:
            target.setText(d)

    def _save_and_accept(self) -> None:
        s = self.storage.settings
        s.recording_dir = self.edt_rec_dir.text().strip() or s.recording_dir
        s.timeshift_dir = self.edt_ts_dir.text().strip() or s.timeshift_dir
        s.remux_format = self.cmb_fmt.currentData()
        s.timeshift_minutes = self.spn_ts_min.value()
        s.pre_padding_sec = self.spn_pre.value()
        s.post_padding_sec = self.spn_post.value()
        s.save_caption_sidecar = self.chk_sub_sidecar.isChecked()
        s.caption_font_size = self.spn_cc_font.value()
        s.caption_offset_x = self.spn_cc_x.value()
        s.caption_offset_y = self.spn_cc_y.value()
        s.caption_bg_opacity = self.spn_cc_bg.value()
        s.snapshot_format = self.cmb_snap.currentText()
        s.minimize_to_tray = self.chk_tray.isChecked()
        self.storage.save_settings()
        self.accept()


class DriverManagerDialog(BaseDarkDialog):
    # Diagnosis and installation run PowerShell for several seconds (installation up to minutes,
    # with a UAC prompt); doing that on the UI thread froze the whole application.
    status_ready = Signal(object, object)
    action_done = Signal(str, bool, str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._busy = False
        self.setWindowTitle("SKYTV HD RED - Windows 11 64-bit 드라이버 관리자")
        self.resize(560, 410)

        lay = QVBoxLayout(self)
        grp = QGroupBox("시스템 및 드라이버 진단")
        self.form = QFormLayout(grp)
        self.lbl_os = QLabel("-")
        self.lbl_pkg = QLabel("-")
        self.lbl_hvci = QLabel("-")
        self.lbl_hw = QLabel("-")
        self.lbl_bda = QLabel("-")
        self.form.addRow("운영체제:", self.lbl_os)
        self.form.addRow("내장 드라이버 패키지:", self.lbl_pkg)
        self.form.addRow("메모리 무결성(HVCI):", self.lbl_hvci)
        self.form.addRow("PCIe 하드웨어 상태:", self.lbl_hw)
        self.form.addRow("BDA 튜너 인터페이스:", self.lbl_bda)
        lay.addWidget(grp)

        info = QLabel(
            "• 본 프로그램에는 스카이디지털이 서명한 Windows x64 드라이버(v6.0.103.2, 2010년 제조사 교차 서명 — WHQL 인증은 아님)가 무수정 보존되어 있습니다. 설치 중 Windows 보안 확인 창이 나타나면 [설치]를 선택하십시오.\n"
            "• 현재 드라이버가 이미 정상 동작 중(OK)이라면 재설치할 필요가 없습니다.\n"
            "• 새 Windows 11 PC에 설치할 때 '메모리 무결성(HVCI)'이 켜져 있으면 드라이버 로드가 차단(코드 39)될 수 있습니다."
        )
        info.setWordWrap(True)
        info.setObjectName("SecondaryLabel")
        lay.addWidget(info)

        row1 = QHBoxLayout()
        btn_refresh = QPushButton("상태 새로고침")
        btn_install = QPushButton("Windows 11 드라이버 설치/복구 (관리자 권한)")
        btn_install.setObjectName("PrimaryButton")
        btn_backup = QPushButton("드라이버 파일 백업 내보내기")
        row1.addWidget(btn_refresh)
        row1.addWidget(btn_install)
        row1.addWidget(btn_backup)
        lay.addLayout(row1)

        row2 = QHBoxLayout()
        btn_hvci = QPushButton("Windows 보안 '코어 격리(메모리 무결성)' 설정 열기")
        btn_close = QPushButton("닫기")
        row2.addWidget(btn_hvci)
        row2.addStretch()
        row2.addWidget(btn_close)
        lay.addLayout(row2)

        self._action_buttons = (btn_refresh, btn_install, btn_backup)
        btn_refresh.clicked.connect(self.refresh_status)
        btn_install.clicked.connect(self._do_install)
        btn_backup.clicked.connect(self._do_backup)
        btn_hvci.clicked.connect(self._open_hvci_settings)
        btn_close.clicked.connect(self.accept)
        self.status_ready.connect(self._apply_status)
        self.action_done.connect(self._on_action_done)

        self.refresh_status()

    def _open_hvci_settings(self) -> None:
        try:
            open_core_isolation_settings()
        except (OSError, AttributeError) as exc:
            QMessageBox.warning(self, "설정 열기 실패", str(exc))

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        for b in self._action_buttons:
            b.setEnabled(not busy)

    def _run_async(self, fn) -> None:
        def worker() -> None:
            try:
                fn()
            except RuntimeError:
                pass  # the dialog was closed and destroyed while the work was running

        threading.Thread(target=worker, daemon=True).start()

    def refresh_status(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        for lbl in (self.lbl_os, self.lbl_pkg, self.lbl_hvci, self.lbl_hw, self.lbl_bda):
            lbl.setText("확인 중...")
            lbl.setStyleSheet("")
        self._run_async(lambda: self.status_ready.emit(diagnose_driver(), BroadcastEngine.enumerate_hardware()))

    def _apply_status(self, d: object, bda: object) -> None:
        self._set_busy(False)
        if not isinstance(d, dict):
            d = {}
        if not isinstance(bda, dict):
            bda = {}
        if d.get("OsVersion"):
            self.lbl_os.setText(f"{d.get('OsVersion')} ({'64-bit' if d.get('Is64Bit') else '32-bit'})")
        else:
            self.lbl_os.setText("확인 불가")
        if d.get("PackageValid"):
            self.lbl_pkg.setText("정상 (제조사 서명 유효 — v6.0.103.2)")
            self.lbl_pkg.setStyleSheet("color: #7ee787; font-weight: 600;")
        else:
            self.lbl_pkg.setText(f"오류: {d.get('Error', '확인 불가')}")
            self.lbl_pkg.setStyleSheet("color: #ff7b72;")

        if "HvciEnabled" not in d:
            self.lbl_hvci.setText("확인 불가")
            self.lbl_hvci.setStyleSheet("color: #f2cc60;")
        elif d.get("HvciEnabled"):
            self.lbl_hvci.setText("활성화됨 (드라이버 차단 시 코어 격리에서 '메모리 무결성' 해제 필요)")
            self.lbl_hvci.setStyleSheet("color: #f2cc60; font-weight: 600;")
        else:
            self.lbl_hvci.setText("비활성화 (AVStream 커널 드라이버 호환 완료)")
            self.lbl_hvci.setStyleSheet("color: #7ee787;")

        if d.get("HardwarePresent"):
            st = d.get("DeviceStatus", "")
            self.lbl_hw.setText(f"{d.get('DeviceName')} [{st}]")
            self.lbl_hw.setStyleSheet("color: #7ee787; font-weight: 600;" if st == "OK" else "color: #f2cc60;")
        else:
            self.lbl_hw.setText("장치가 감지되지 않음 (미장착 또는 드라이버 미설치)")
            self.lbl_hw.setStyleSheet("color: #f2cc60;")

        tuners = [t.get("name", "") for t in bda.get("tuners", []) if isinstance(t, dict)]
        self.lbl_bda.setText(", ".join(tuners) if tuners else "등록된 BDA 튜너 없음")

    def _do_install(self) -> None:
        if self._busy:
            return
        self._set_busy(True)
        self.lbl_pkg.setText("설치 중... (관리자 권한 확인 창이 뜨면 허용하십시오)")
        self._run_async(lambda: self.action_done.emit("Install", *run_driver_action("Install")))

    def _do_backup(self) -> None:
        if self._busy:
            return
        dest = QFileDialog.getExistingDirectory(self, "드라이버 백업 저장 폴더 선택")
        if not dest:
            return
        self._set_busy(True)
        self._run_async(lambda: self.action_done.emit("Backup", *run_driver_action("Backup", backup_dir=dest)))

    def _on_action_done(self, action: str, ok: bool, msg: str) -> None:
        self._set_busy(False)
        if action == "Install":
            self.refresh_status()
            if ok:
                QMessageBox.information(self, "드라이버 설치 완료", f"Windows DriverStore 등록 및 설치가 완료되었습니다.\n\n{msg}")
            else:
                QMessageBox.warning(self, "드라이버 설치 실패", msg)
        elif ok:
            QMessageBox.information(self, "백업 완료", msg)
        else:
            QMessageBox.warning(self, "백업 실패", msg)
