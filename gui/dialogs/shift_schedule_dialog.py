from datetime import date, timedelta
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QComboBox,
    QRadioButton, QDateEdit, QSpinBox, QLabel, QPushButton,
    QButtonGroup, QFrame, QMessageBox,
)
from PyQt6.QtCore import Qt, QDate

from core.config import _
from database import get_episodes_for_schedule_shift, shift_episodes_schedule


def _fmt_preview_date(d: date) -> str:
    """Короткий формат ДД.ММ для текущего года и ДД.ММ.ГГГГ для остальных."""
    return d.strftime("%d.%m") if d.year == date.today().year else d.strftime("%d.%m.%Y")


class ShiftScheduleDialog(QDialog):
    def __init__(self, parent=None, preselected_game_name: str | None = None):
        super().__init__(parent)
        self.setWindowTitle(_("title_shift_schedule"))
        self.setMinimumWidth(460)

        self.shifted_count = 0
        self._matching_episodes: list[dict] = []

        layout = QVBoxLayout(self)
        form = QFormLayout()

        # 1. Область (все эпизоды или конкретная игра)
        self.scope_combo = QComboBox()
        self.scope_combo.addItem(_("shift_scope_all"), None)
        self._populate_games(preselected_game_name)
        self.scope_combo.currentIndexChanged.connect(self._update_preview)
        form.addRow(_("lbl_shift_scope"), self.scope_combo)

        # 2. Точка отсчёта
        origin_layout = QVBoxLayout()
        self.origin_group = QButtonGroup(self)

        from_date_row = QHBoxLayout()
        self.rb_from_date = QRadioButton(_("shift_from_date"))
        self.rb_from_date.setChecked(True)
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_edit.setMinimumDate(QDate.currentDate())
        from_date_row.addWidget(self.rb_from_date)
        from_date_row.addWidget(self.date_edit)
        from_date_row.addStretch()

        self.rb_all_future = QRadioButton(_("shift_all_future"))

        self.origin_group.addButton(self.rb_from_date)
        self.origin_group.addButton(self.rb_all_future)

        origin_layout.addLayout(from_date_row)
        origin_layout.addWidget(self.rb_all_future)
        form.addRow(_("lbl_shift_origin"), origin_layout)

        self.rb_from_date.toggled.connect(self._on_origin_toggled)
        self.date_edit.dateChanged.connect(self._update_preview)

        # 3. Смещение в днях
        delta_layout = QVBoxLayout()
        self.days_spin = QSpinBox()
        self.days_spin.setRange(-365, 365)
        self.days_spin.setValue(0)
        self.days_spin.setSuffix(f" {_('shift_days_suffix')}")
        self.days_spin.valueChanged.connect(self._update_preview)

        self.limit_hint_lbl = QLabel()
        self.limit_hint_lbl.setStyleSheet("color: gray; font-size: 11px;")
        self.limit_hint_lbl.setWordWrap(True)

        delta_layout.addWidget(self.days_spin)
        delta_layout.addWidget(self.limit_hint_lbl)
        form.addRow(_("lbl_shift_days"), delta_layout)

        layout.addLayout(form)

        # Разделитель + блок превью
        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        layout.addWidget(line)

        self.preview_lbl = QLabel()
        self.preview_lbl.setWordWrap(True)
        self.preview_lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.preview_lbl.setStyleSheet("padding: 6px 2px; font-weight: bold;")
        layout.addWidget(self.preview_lbl)

        # Кнопки
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        self.apply_btn = QPushButton(_("btn_apply_shift"))
        self.apply_btn.clicked.connect(self._apply_shift)
        cancel_btn = QPushButton(_("btn_cancel"))
        cancel_btn.clicked.connect(self.reject)
        btn_layout.addWidget(self.apply_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        self._update_preview()

    def _populate_games(self, preselected_game_name: str | None) -> None:
        """Заполняет список игр, у которых есть будущие неопубликованные эпизоды с датой."""
        all_future = get_episodes_for_schedule_shift(game_id=None, start_date=None)
        games_map: dict[int, str] = {}
        for ep in all_future:
            g_id = ep["game_id"]
            if g_id is not None and g_id not in games_map:
                games_map[g_id] = ep["game_name"]

        sorted_games = sorted(games_map.items(), key=lambda pair: pair[1].lower())
        preselect_idx = 0
        for g_id, g_name in sorted_games:
            self.scope_combo.addItem(g_name, g_id)
            if preselected_game_name and g_name == preselected_game_name:
                preselect_idx = self.scope_combo.count() - 1

        self.scope_combo.setCurrentIndex(preselect_idx)

    def _get_filter_params(self) -> tuple[int | None, date | None]:
        game_id = self.scope_combo.currentData()
        if self.rb_from_date.isChecked():
            qd = self.date_edit.date()
            start_date = date(qd.year(), qd.month(), qd.day())
        else:
            start_date = None
        return game_id, start_date

    def _on_origin_toggled(self, checked: bool) -> None:
        self.date_edit.setEnabled(checked)
        self._update_preview()

    def _update_preview(self) -> None:
        game_id, start_date = self._get_filter_params()
        self._matching_episodes = get_episodes_for_schedule_shift(
            game_id=game_id,
            start_date=start_date,
        )

        if not self._matching_episodes:
            self.days_spin.blockSignals(True)
            self.days_spin.setMinimum(0)
            self.days_spin.setValue(0)
            self.days_spin.setEnabled(False)
            self.days_spin.blockSignals(False)

            self.limit_hint_lbl.setText("")
            self.preview_lbl.setText(_("shift_preview_empty"))
            self.apply_btn.setEnabled(False)
            return

        today = date.today()
        earliest = self._matching_episodes[0]["parsed_date"]
        latest = self._matching_episodes[-1]["parsed_date"]

        # Блокируем уход в прошлое через динамический минимум счётчика
        min_allowed_delta = max(-365, -(earliest - today).days)

        self.days_spin.blockSignals(True)
        self.days_spin.setEnabled(True)
        self.days_spin.setMinimum(min_allowed_delta)
        if self.days_spin.value() < min_allowed_delta:
            self.days_spin.setValue(min_allowed_delta)
        self.days_spin.blockSignals(False)

        if min_allowed_delta == 0:
            self.limit_hint_lbl.setText(_("shift_past_limit_today"))
        else:
            self.limit_hint_lbl.setText(
                _("shift_past_limit_days").format(days=abs(min_allowed_delta))
            )

        delta_days = self.days_spin.value()
        count = len(self._matching_episodes)

        if delta_days == 0:
            if earliest == latest:
                self.preview_lbl.setText(
                    _("shift_preview_zero_single").format(
                        count=count,
                        date=_fmt_preview_date(earliest),
                    )
                )
            else:
                self.preview_lbl.setText(
                    _("shift_preview_zero_range").format(
                        count=count,
                        start=_fmt_preview_date(earliest),
                        end=_fmt_preview_date(latest),
                    )
                )
            self.apply_btn.setEnabled(False)
            return

        new_earliest = earliest + timedelta(days=delta_days)
        new_latest = latest + timedelta(days=delta_days)

        if earliest == latest:
            self.preview_lbl.setText(
                _("shift_preview_single").format(
                    count=count,
                    old_date=_fmt_preview_date(earliest),
                    new_date=_fmt_preview_date(new_earliest),
                )
            )
        else:
            self.preview_lbl.setText(
                _("shift_preview_range").format(
                    count=count,
                    old_start=_fmt_preview_date(earliest),
                    old_end=_fmt_preview_date(latest),
                    new_start=_fmt_preview_date(new_earliest),
                    new_end=_fmt_preview_date(new_latest),
                )
            )
        self.apply_btn.setEnabled(True)

    def _apply_shift(self) -> None:
        delta_days = self.days_spin.value()
        if delta_days == 0 or not self._matching_episodes:
            return

        game_id, start_date = self._get_filter_params()
        try:
            self.shifted_count = shift_episodes_schedule(
                days_delta=delta_days,
                game_id=game_id,
                start_date=start_date,
            )
        except ValueError:
            QMessageBox.warning(self, _("title_shift_schedule"), _("msg_shift_past_error"))
            self._update_preview()
            return

        self.accept()