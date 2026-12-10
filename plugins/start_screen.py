from datetime import date, datetime
import os

from PyQt6.QtCore import Qt, QPoint, QSize
from PyQt6.QtGui import QKeySequence, QPainter
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QKeySequenceEdit,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
    QSizePolicy,
    QMenu,
)


def _parse_date(date_str: str) -> date | None:
    raw = (date_str or "").strip()
    if not raw:
        return None
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


class _SummaryCard(QFrame):
    """Компактная интерактивная плашка-счётчик для верхней сводки."""

    def __init__(
        self,
        value_text: str,
        title_text: str,
        sub_text: str = "",
        accent: str = "#3498db",
        is_dark: bool = True,
        on_click: callable = None,
        tooltip: str = "",
    ):
        super().__init__()
        self._on_click = on_click

        bg = "#25262b" if is_dark else "#f4f6f8"
        hover_bg = "#2c2e33" if is_dark else "#ebeff3"
        border = "#373a40" if is_dark else "#dce1e7"
        sub_color = "#909296" if is_dark else "#6c757d"

        clickable = callable(on_click)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        if tooltip:
            self.setToolTip(tooltip)

        hover_css = (
            f"""
            _SummaryCard:hover {{
                background-color: {hover_bg};
                border-color: {accent};
            }}
            """
            if clickable
            else ""
        )

        self.setStyleSheet(
            f"""
            _SummaryCard {{
                background-color: {bg};
                border: 1px solid {border};
                border-left: 4px solid {accent};
                border-radius: 6px;
            }}
            {hover_css}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(2)

        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(6)

        val_lbl = QLabel(value_text)
        val_lbl.setStyleSheet("font-size: 20px; font-weight: bold;")
        top_row.addWidget(val_lbl)

        if sub_text:
            sub_lbl = QLabel(sub_text)
            sub_lbl.setStyleSheet(f"font-size: 12px; color: {accent}; font-weight: bold;")
            top_row.addWidget(sub_lbl, 0, Qt.AlignmentFlag.AlignBottom)

        top_row.addStretch()

        if clickable:
            arrow_lbl = QLabel("▾")
            arrow_lbl.setStyleSheet(f"font-size: 12px; color: {sub_color};")
            top_row.addWidget(arrow_lbl, 0, Qt.AlignmentFlag.AlignTop)

        layout.addLayout(top_row)

        title_lbl = QLabel(title_text)
        title_lbl.setStyleSheet(f"font-size: 12px; color: {sub_color};")
        layout.addWidget(title_lbl)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and callable(self._on_click):
            self._on_click(self)
            return
        super().mousePressEvent(event)


class _ElidedLabel(QLabel):
    """QLabel с обрезанием длинного текста многоточием без распирания строки."""

    def __init__(self, text: str = "", parent: QWidget | None = None):
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        elided = self.fontMetrics().elidedText(
            self.text(), Qt.TextElideMode.ElideRight, max(0, self.width())
        )
        painter.drawText(
            self.rect(),
            int(self.alignment() | Qt.AlignmentFlag.AlignVCenter),
            elided,
        )


class _DashboardBlock(QFrame):
    """Компактный блок со списком фиксированной высоты (4-5 строк + скролл)."""

    def __init__(self, title: str, subtitle: str, empty_text: str, is_dark: bool = True):
        super().__init__()
        self._empty_text = empty_text
        self._is_dark = is_dark

        bg = "#25262b" if is_dark else "#ffffff"
        border = "#373a40" if is_dark else "#dce1e7"
        sub_color = "#909296" if is_dark else "#6c757d"
        item_hover = "#2c2e33" if is_dark else "#f1f3f5"

        self.setStyleSheet(
            f"""
            _DashboardBlock {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 6px;
            }}
            QListWidget {{
                background: transparent;
                border: none;
                outline: none;
            }}
            QListWidget::item {{
                border-radius: 4px;
                padding: 1px 2px;
            }}
            QListWidget::item:hover {{
                background-color: {item_hover};
            }}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(4)

        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("font-size: 14px; font-weight: bold;")
        layout.addWidget(title_lbl)

        sub_lbl = QLabel(subtitle)
        sub_lbl.setStyleSheet(f"font-size: 11px; color: {sub_color};")
        sub_lbl.setWordWrap(True)
        layout.addWidget(sub_lbl)

        self.list_widget = QListWidget()
        self.list_widget.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.list_widget.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setFixedHeight(148)
        self.list_widget.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.list_widget)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        callback = item.data(Qt.ItemDataRole.UserRole)
        if callable(callback):
            callback()

    def add_row(
        self,
        main_text: str,
        hint_text: str = "",
        on_click: callable = None,
        actions: list[tuple[str, str, callable]] | None = None,
    ) -> None:
        item = QListWidgetItem(self.list_widget)
        item.setData(Qt.ItemDataRole.UserRole, on_click)

        row_widget = QWidget()
        if callable(on_click):
            row_widget.setCursor(Qt.CursorShape.PointingHandCursor)

        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(4, 3, 4, 3)
        row_layout.setSpacing(6)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        lbl = _ElidedLabel(main_text)
        lbl.setToolTip(main_text if not hint_text else f"{main_text}\n{hint_text}")
        text_col.addWidget(lbl)

        if hint_text:
            hint_color = "#e67e22" if self._is_dark else "#d35400"
            hint_lbl = _ElidedLabel(hint_text)
            hint_lbl.setStyleSheet(f"font-size: 11px; color: {hint_color};")
            text_col.addWidget(hint_lbl)

        row_layout.addLayout(text_col, 1)

        for btn_text, btn_tooltip, callback in actions or []:
            btn = QPushButton(btn_text)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            if btn_tooltip:
                btn.setToolTip(btn_tooltip)
            btn.setStyleSheet("padding: 1px 6px; font-size: 11px;")
            btn.clicked.connect(callback)
            row_layout.addWidget(btn)

        item.setSizeHint(QSize(0, row_widget.sizeHint().height()))
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, row_widget)

    def finalize(self) -> None:
        if self.list_widget.count() == 0:
            item = QListWidgetItem(self._empty_text)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list_widget.addItem(item)


class StartScreenDialog(QDialog):
    """Легковесное стартовое окно без системной шапки."""

    def __init__(self, plugin: "StartScreenPlugin"):
        super().__init__()
        self.plugin = plugin
        self.pending_navigation: tuple[int, int | None] | None = None
        self._drag_pos: QPoint | None = None

        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setModal(True)
        self.setFixedWidth(840)

        is_dark = self.plugin.ctx.config.get("theme", "dark") == "dark"
        bg = "#1a1b1e" if is_dark else "#f8f9fa"
        border = "#495057" if is_dark else "#ced4da"
        self.setObjectName("StartScreenRoot")
        self.setStyleSheet(
            f"""
            QDialog#StartScreenRoot {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 8px;
            }}
            """
        )

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(16, 16, 16, 14)
        root_layout.setSpacing(12)

        self.summary_layout = QHBoxLayout()
        self.summary_layout.setSpacing(10)
        root_layout.addLayout(self.summary_layout)

        self.grid_layout = QGridLayout()
        self.grid_layout.setSpacing(10)
        root_layout.addLayout(self.grid_layout)

        # Низ окна по центру: кнопка «Закрыть» и строго под ней флажок «Показывать при запуске»
        footer_layout = QVBoxLayout()
        footer_layout.setContentsMargins(0, 4, 0, 0)
        footer_layout.setSpacing(6)

        close_btn = QPushButton(self.plugin._t("btn_close", "Закрыть", "Close"))
        close_btn.setMinimumWidth(140)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.reject)
        footer_layout.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignHCenter)

        self.startup_cb = QCheckBox(
            self.plugin._t("plugin_start_show_on_startup", "Показывать при запуске", "Show on startup")
        )
        self.startup_cb.setChecked(bool(self.plugin.settings.get("show_on_startup", True)))
        self.startup_cb.toggled.connect(self._on_startup_toggled)
        footer_layout.addWidget(self.startup_cb, 0, Qt.AlignmentFlag.AlignHCenter)

        root_layout.addLayout(footer_layout)

        self.populate_data()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            center = parent.frameGeometry().center()
            rect = self.frameGeometry()
            rect.moveCenter(center)
            self.move(rect.topLeft())
        else:
            screen = QApplication.primaryScreen()
            if screen:
                rect = self.frameGeometry()
                rect.moveCenter(screen.availableGeometry().center())
                self.move(rect.topLeft())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def _on_startup_toggled(self, checked: bool) -> None:
        self.plugin.settings["show_on_startup"] = bool(checked)
        self.plugin.save_settings()

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def _request_navigate(self, game_id: int, episode_id: int | None = None) -> None:
        self.pending_navigation = (game_id, episode_id)
        self.accept()

    def _hide_stale_game(self, game_id: int) -> None:
        ignored = set(self.plugin.settings.get("ignored_stale_games", []))
        ignored.add(game_id)
        self.plugin.settings["ignored_stale_games"] = sorted(ignored)
        self.plugin.save_settings()
        self.populate_data()

    def populate_data(self) -> None:
        self._clear_layout(self.summary_layout)
        self._clear_layout(self.grid_layout)

        is_dark = self.plugin.ctx.config.get("theme", "dark") == "dark"
        today = date.today()
        t = self.plugin._t

        # 1. Счётчики статусов без выгрузки строк
        counts = self.plugin.ctx.db.get_episodes_count(only_active_games=True)
        ready_count = counts.get("ready", 0) + counts.get("uploaded", 0)
        in_work_count = counts.get("planned", 0) + counts.get("draft", 0)

        reserve_days = self.plugin.calculate_reserve_days(ready_count) if ready_count > 0 else None
        reserve_badge = (
            f"~{reserve_days} {t('plugin_start_days_short', 'дн.', 'd.')}"
            if reserve_days is not None
            else ""
        )

        # 2. Выборка эпизодов с датой выхода (активные игры)
        scheduled_eps = self.plugin.ctx.db.get_episodes_full(
            has_publish_date=True,
            only_active_games=True,
        )

        today_list = []
        attention_list = []
        upcoming_list = []

        check_desc = bool(self.plugin.settings.get("check_desc", True))
        check_preview = bool(self.plugin.settings.get("check_preview", True))
        check_tags = bool(self.plugin.settings.get("check_tags", False))

        for ep in scheduled_eps:
            status = ep.get("status") or "draft"
            if status == "archived":
                continue

            pub_date = _parse_date(ep.get("publish_date") or "")
            if pub_date is None:
                continue

            if pub_date == today:
                today_list.append((pub_date, ep))
            elif pub_date > today and status in ("ready", "uploaded"):
                upcoming_list.append((pub_date, ep))

            if status != "published" and not ep.get("sources_deleted"):
                missing = []
                if check_desc and not (ep.get("custom_desc") or "").strip():
                    missing.append(t("plugin_start_miss_desc", "описание", "description"))
                if check_preview and not self.plugin.has_episode_preview(ep):
                    missing.append(t("plugin_start_miss_preview", "превью", "preview"))
                if check_tags and not (ep.get("custom_tags") or "").strip():
                    missing.append(t("plugin_start_miss_tags", "теги", "tags"))
                if missing:
                    attention_list.append((pub_date, ep, missing))

        today_list.sort(key=lambda x: (x[1]["game_name"].lower(), x[1]["number"]))
        upcoming_list.sort(key=lambda x: (x[0], x[1]["game_name"].lower(), x[1]["number"]))
        attention_list.sort(key=lambda x: (x[0], x[1]["game_name"].lower(), x[1]["number"]))

        # 3. Игры, по которым давно не выходили серии
        stale_threshold = int(self.plugin.settings.get("stale_game_days", 14))
        ignored_games = set(self.plugin.settings.get("ignored_stale_games", []))
        stale_games = []

        for g in self.plugin.ctx.db.get_games_last_publish_dates():
            if g["id"] in ignored_games:
                continue
            last_dt = _parse_date(g.get("last_publish_date") or "")
            if last_dt is None:
                continue
            days_passed = (today - last_dt).days
            if days_passed >= stale_threshold:
                stale_games.append((days_passed, g))

        stale_games.sort(key=lambda x: (-x[0], x[1]["name"].lower()))

        # --- Верхняя строка-сводка ---
        click_hint = t("plugin_start_card_click_hint", "Нажмите, чтобы показать список серий", "Click to view episodes")

        today_popup_items = [
            (
                f"{ep['game_name']} — #{ep['number']}"
                + (f" {(ep.get('custom_title') or ep.get('title') or '').strip()}"
                   if (ep.get("custom_title") or ep.get("title") or "").strip() else ""),
                ep["game_id"],
                ep["id"],
            )
            for _dt, ep in today_list
        ]
        attention_popup_items = [
            (
                f"{ep['game_name']} #{ep['number']} ({pub_dt.strftime('%d.%m')}) — {', '.join(missing)}",
                ep["game_id"],
                ep["id"],
            )
            for pub_dt, ep, missing in attention_list
        ]

        self.summary_layout.addWidget(
            _SummaryCard(
                str(ready_count),
                t("plugin_start_card_ready", "Готово к выходу", "Ready to publish"),
                sub_text=reserve_badge,
                accent="#2ecc71",
                is_dark=is_dark,
                on_click=self._on_ready_card_clicked if ready_count > 0 else None,
                tooltip=click_hint if ready_count > 0 else "",
            )
        )
        self.summary_layout.addWidget(
            _SummaryCard(
                str(in_work_count),
                t("plugin_start_card_in_work", "В работе", "In progress"),
                accent="#3498db",
                is_dark=is_dark,
                on_click=self._on_in_work_card_clicked if in_work_count > 0 else None,
                tooltip=click_hint if in_work_count > 0 else "",
            )
        )
        self.summary_layout.addWidget(
            _SummaryCard(
                str(len(today_list)),
                t("plugin_start_card_today", "Выходит сегодня", "Releasing today"),
                accent="#9b59b6",
                is_dark=is_dark,
                on_click=(lambda c, items=today_popup_items: self._show_card_popup(c, items)) if today_popup_items else None,
                tooltip=click_hint if today_popup_items else "",
            )
        )
        self.summary_layout.addWidget(
            _SummaryCard(
                str(len(attention_list)),
                t("plugin_start_card_attention", "Требуют внимания", "Need attention"),
                accent="#e67e22" if attention_list else "#7f8c8d",
                is_dark=is_dark,
                on_click=(lambda c, items=attention_popup_items: self._show_card_popup(c, items)) if attention_popup_items else None,
                tooltip=click_hint if attention_popup_items else "",
            )
        )

        # --- Блок 1: Выходит сегодня ---
        blk_today = _DashboardBlock(
            t("plugin_start_blk_today_title", "Выходит сегодня", "Releasing today"),
            t("plugin_start_blk_today_sub", "Серии с датой публикации на сегодня", "Episodes scheduled for today"),
            t("plugin_start_blk_today_empty", "На сегодня релизов нет", "No releases scheduled for today"),
            is_dark=is_dark,
        )
        for _dt, ep in today_list:
            ep_title = (ep.get("custom_title") or ep.get("title") or "").strip()
            line = f"{ep['game_name']} — #{ep['number']}" + (f" {ep_title}" if ep_title else "")
            blk_today.add_row(
                line,
                on_click=lambda gid=ep["game_id"], eid=ep["id"]: self._request_navigate(gid, eid),
            )
        blk_today.finalize()

        # --- Блок 2: Требуют внимания ---
        blk_attention = _DashboardBlock(
            t("plugin_start_blk_att_title", "Требуют внимания", "Need attention"),
            t("plugin_start_blk_att_sub", "Запланирована дата, но не заполнены данные", "Date is set, but metadata is incomplete"),
            t("plugin_start_blk_att_empty", "Все запланированные серии заполнены", "All scheduled episodes are complete"),
            is_dark=is_dark,
        )
        miss_prefix = t("plugin_start_missing_prefix", "Нет:", "Missing:")
        for pub_dt, ep, missing in attention_list:
            line = f"{ep['game_name']} #{ep['number']} ({pub_dt.strftime('%d.%m')})"
            hint = f"{miss_prefix} {', '.join(missing)}"
            blk_attention.add_row(
                line,
                hint_text=hint,
                on_click=lambda gid=ep["game_id"], eid=ep["id"]: self._request_navigate(gid, eid),
            )
        blk_attention.finalize()

        # --- Блок 3: Ближайшие к выходу ---
        blk_upcoming = _DashboardBlock(
            t("plugin_start_blk_up_title", "Ближайшие к выходу", "Upcoming releases"),
            t("plugin_start_blk_up_sub", "Готовые серии в ближайшем расписании", "Ready episodes in upcoming schedule"),
            t("plugin_start_blk_up_empty", "Ближайших готовых серий нет", "No upcoming ready episodes"),
            is_dark=is_dark,
        )
        for pub_dt, ep in upcoming_list[:15]:
            ep_title = (ep.get("custom_title") or ep.get("title") or "").strip()
            line = f"{pub_dt.strftime('%d.%m')} · {ep['game_name']} — #{ep['number']}" + (f" {ep_title}" if ep_title else "")
            blk_upcoming.add_row(
                line,
                on_click=lambda gid=ep["game_id"], eid=ep["id"]: self._request_navigate(gid, eid),
            )
        blk_upcoming.finalize()

        # --- Блок 4: Давно без серий ---
        blk_stale = _DashboardBlock(
            t("plugin_start_blk_stale_title", "Давно без серий", "Long without episodes"),
            t(
                "plugin_start_blk_stale_sub",
                f"Игры без новых релизов более {stale_threshold} дн.",
                f"Games without new releases for over {stale_threshold} d.",
            ),
            t("plugin_start_blk_stale_empty", "По всем активным играм серии выходят регулярно", "All active games have recent releases"),
            is_dark=is_dark,
        )
        hide_tip = t("plugin_start_tip_hide_game", "Скрыть игру из напоминаний", "Hide game from reminders")
        days_word = t("plugin_start_days_short", "дн.", "d.")
        for days_passed, g in stale_games:
            line = f"{g['name']} — {days_passed} {days_word}"
            blk_stale.add_row(
                line,
                on_click=lambda gid=g["id"]: self._request_navigate(gid, None),
                actions=[
                    ("✕", hide_tip, lambda _=False, gid=g["id"]: self._hide_stale_game(gid)),
                ],
            )
        blk_stale.finalize()

        self.grid_layout.addWidget(blk_today, 0, 0)
        self.grid_layout.addWidget(blk_attention, 0, 1)
        self.grid_layout.addWidget(blk_upcoming, 1, 0)
        self.grid_layout.addWidget(blk_stale, 1, 1)

    def _show_card_popup(self, card: QWidget, items: list[tuple[str, int, int]]) -> None:
        if not items:
            return
        menu = QMenu(self)
        max_items = 25
        for label, game_id, ep_id in items[:max_items]:
            act = menu.addAction(label)
            act.triggered.connect(
                lambda _=False, gid=game_id, eid=ep_id: self._request_navigate(gid, eid)
            )
        if len(items) > max_items:
            menu.addSeparator()
            more_act = menu.addAction(
                f"... +{len(items) - max_items}"
            )
            more_act.setEnabled(False)

        menu.exec(card.mapToGlobal(QPoint(0, card.height() + 4)))

    def _on_ready_card_clicked(self, card: QWidget) -> None:
        t = self.plugin._t
        eps = self.plugin.ctx.db.get_episodes_full(
            statuses=("ready", "uploaded"),
            only_active_games=True,
        )
        uploaded_tag = t("plugin_start_tag_uploaded", "загружено", "uploaded")
        items = []
        for ep in eps:
            ep_title = (ep.get("custom_title") or ep.get("title") or "").strip()
            line = f"{ep['game_name']} — #{ep['number']}" + (f" {ep_title}" if ep_title else "")
            if ep.get("status") == "uploaded":
                line += f" [{uploaded_tag}]"
            items.append((line, ep["game_id"], ep["id"]))
        self._show_card_popup(card, items)

    def _on_in_work_card_clicked(self, card: QWidget) -> None:
        t = self.plugin._t
        eps = self.plugin.ctx.db.get_episodes_full(
            statuses=("planned", "draft"),
            only_active_games=True,
        )
        st_planned = t("plugin_start_tag_planned", "запланирован", "planned")
        st_draft = t("plugin_start_tag_draft", "черновик", "draft")
        items = []
        for ep in eps:
            ep_title = (ep.get("custom_title") or ep.get("title") or "").strip()
            st_label = st_planned if ep.get("status") == "planned" else st_draft
            line = f"{ep['game_name']} — #{ep['number']}" + (f" {ep_title}" if ep_title else "")
            line += f" ({st_label})"
            items.append((line, ep["game_id"], ep["id"]))
        self._show_card_popup(card, items)


class StartScreenPlugin(BasePlugin):
    plugin_id = "start_screen"
    version = "1.0.0"
    has_settings = True
    supported_modes = None

    TOOLBAR_ACTION_ID = "start_screen.open"
    SHORTCUT_ACTION_ID = "start_screen.toggle"

    def __init__(self, ctx):
        super().__init__(ctx)
        self.name = self._t("plugin_start_name", "Стартовый экран", "Start Screen")
        self.description = self._t(
            "plugin_start_desc",
            "Лёгкая сводка при запуске: запас готовых серий, релизы на сегодня и серии без метаданных.",
            "Lightweight startup summary: ready episode reserve, today's releases, and incomplete episodes.",
        )

    def _t(self, key: str, ru_text: str, en_text: str) -> str:
        translated = self.ctx.translate(key)
        if translated != key:
            return translated
        lang = self.ctx.config.get("language", "ru_ru")
        return ru_text if lang == "ru_ru" else en_text

    def on_enable(self) -> None:
        btn_label = f"📊 {self._t('plugin_start_btn_toolbar', 'Сводка', 'Summary')}"
        self.ctx.ui.add_toolbar_action(self.TOOLBAR_ACTION_ID, btn_label, self.show_start_screen)

        shortcut_seq = self.settings.get("shortcut", "Ctrl+D")
        if shortcut_seq:
            self.ctx.ui.register_shortcut(
                self.SHORTCUT_ACTION_ID,
                shortcut_seq,
                self.show_start_screen,
                label=self._t("plugin_start_hk_open", "Открыть стартовый экран", "Open start screen"),
                source=self.name,
            )
            
    def on_disable(self) -> None:
        self.ctx.ui.remove_toolbar_action(self.TOOLBAR_ACTION_ID)
        self.ctx.ui.unregister_shortcut(self.SHORTCUT_ACTION_ID)

    def on_app_ready(self) -> None:
        if self.settings.get("show_on_startup", True):
            self.show_start_screen()

    def show_start_screen(self) -> None:
        dlg = StartScreenDialog(self)
        self.ctx.ui.show_dialog(dlg)
        if dlg.pending_navigation is not None:
            game_id, ep_id = dlg.pending_navigation
            self.ctx.ui.navigate_to_game(game_id, ep_id)

    def has_episode_preview(self, ep: dict) -> bool:
        prev_name = self.ctx.config.get("preview_name", "preview.jpg")
        ep_folder = (ep.get("folder_path") or "").strip()
        if not ep_folder:
            game_folder = (ep.get("game_folder") or "").strip()
            if game_folder:
                ep_folder = os.path.join(game_folder, f"ep{ep['number']}")
        if not ep_folder:
            return False

        prev_path = os.path.join(ep_folder, prev_name)
        try:
            return self.ctx.fs.exists(prev_path)
        except PermissionError:
            return False

    def calculate_reserve_days(self, ready_count: int) -> int | None:
        mode = self.settings.get("schedule_mode", "interval")
        if mode == "frequency":
            count = int(self.settings.get("freq_count", 0))
            if count <= 0:
                return None
            period = self.settings.get("freq_period", "week")
            period_days = {"day": 1, "week": 7, "month": 30}.get(period, 7)
            return int((ready_count / count) * period_days)

        interval = int(self.settings.get("interval_days", 2))
        if interval <= 0:
            return None
        return int(ready_count * interval)

    def open_settings(self, parent=None) -> None:
        t = self._t
        dlg = QDialog(parent)
        title_prefix = t("btn_plugin_settings", "Настройки", "Settings")
        dlg.setWindowTitle(f"{title_prefix} — {self.name}")
        dlg.setMinimumWidth(460)

        layout = QVBoxLayout(dlg)
        layout.setSpacing(10)

        # 1. Автозапуск и горячая клавиша
        startup_cb = QCheckBox(t("plugin_start_show_on_startup", "Показывать при запуске", "Show on startup"))
        startup_cb.setChecked(bool(self.settings.get("show_on_startup", True)))
        layout.addWidget(startup_cb)

        hk_row = QHBoxLayout()
        hk_row.addWidget(QLabel(t("plugin_start_lbl_shortcut", "Горячая клавиша вызова:", "Open shortcut:")))
        hk_edit = QKeySequenceEdit(QKeySequence(self.settings.get("shortcut", "Ctrl+D")))
        hk_clear_btn = QPushButton("✕")
        hk_clear_btn.setFixedWidth(28)
        hk_clear_btn.setToolTip(t("plugin_start_tip_clear_shortcut", "Отключить клавишу", "Clear shortcut"))
        hk_clear_btn.clicked.connect(hk_edit.clear)
        hk_row.addWidget(hk_edit)
        hk_row.addWidget(hk_clear_btn)
        layout.addLayout(hk_row)

        # 2. Периодичность выхода (два взаимоисключающих режима)
        layout.addWidget(QLabel(f"<b>{t('plugin_start_sec_cadence', 'Периодичность выхода роликов:', 'Release schedule:')}</b>"))

        mode_group = QButtonGroup(dlg)
        rb_interval = QRadioButton(t("plugin_start_mode_interval", "Интервал (в днях):", "Interval (in days):"))
        rb_freq = QRadioButton(t("plugin_start_mode_freq", "Частота за период:", "Frequency per period:"))
        mode_group.addButton(rb_interval)
        mode_group.addButton(rb_freq)

        current_mode = self.settings.get("schedule_mode", "interval")
        rb_freq.setChecked(current_mode == "frequency")
        rb_interval.setChecked(current_mode != "frequency")

        row_interval = QHBoxLayout()
        row_interval.addWidget(rb_interval)
        row_interval.addWidget(QLabel(t("plugin_start_lbl_every", "каждые", "every")))
        spin_interval = QSpinBox()
        spin_interval.setRange(0, 365)
        spin_interval.setValue(int(self.settings.get("interval_days", 2)))
        spin_interval.setSpecialValueText(f"0 ({t('plugin_start_off', 'не считать', 'off')})")
        row_interval.addWidget(spin_interval)
        row_interval.addWidget(QLabel(t("plugin_start_days_short", "дн.", "d.")))
        row_interval.addStretch()
        layout.addLayout(row_interval)

        row_freq = QHBoxLayout()
        row_freq.addWidget(rb_freq)
        spin_freq = QSpinBox()
        spin_freq.setRange(0, 100)
        spin_freq.setValue(int(self.settings.get("freq_count", 0)))
        spin_freq.setSpecialValueText(f"0 ({t('plugin_start_off', 'не считать', 'off')})")
        combo_period = QComboBox()
        combo_period.addItem(t("plugin_start_per_day", "видео в день", "videos / day"), "day")
        combo_period.addItem(t("plugin_start_per_week", "видео в неделю", "videos / week"), "week")
        combo_period.addItem(t("plugin_start_per_month", "видео в месяц", "videos / month"), "month")
        saved_period = self.settings.get("freq_period", "week")
        idx = combo_period.findData(saved_period)
        if idx >= 0:
            combo_period.setCurrentIndex(idx)
        row_freq.addWidget(spin_freq)
        row_freq.addWidget(combo_period)
        row_freq.addStretch()
        layout.addLayout(row_freq)

        def _sync_cadence_inputs() -> None:
            is_int = rb_interval.isChecked()
            spin_interval.setEnabled(is_int)
            spin_freq.setEnabled(not is_int)
            combo_period.setEnabled(not is_int)

        rb_interval.toggled.connect(_sync_cadence_inputs)
        _sync_cadence_inputs()

        # 3. Напоминание о старых играх
        stale_row = QHBoxLayout()
        stale_row.addWidget(QLabel(t("plugin_start_lbl_stale", "Напоминать об игре, если нет серий более:", "Remind about game after:")))
        spin_stale = QSpinBox()
        spin_stale.setRange(1, 365)
        spin_stale.setValue(int(self.settings.get("stale_game_days", 14)))
        stale_row.addWidget(spin_stale)
        stale_row.addWidget(QLabel(t("plugin_start_days_short", "дн.", "d.")))
        stale_row.addStretch()
        layout.addLayout(stale_row)

        ignored = list(self.settings.get("ignored_stale_games", []))
        reset_hidden_btn = QPushButton(
            f"{t('plugin_start_btn_reset_hidden', 'Вернуть скрытые игры', 'Restore hidden games')} ({len(ignored)})"
        )
        reset_hidden_btn.setEnabled(len(ignored) > 0)

        def _reset_hidden() -> None:
            self.settings["ignored_stale_games"] = []
            reset_hidden_btn.setText(f"{t('plugin_start_btn_reset_hidden', 'Вернуть скрытые игры', 'Restore hidden games')} (0)")
            reset_hidden_btn.setEnabled(False)

        reset_hidden_btn.clicked.connect(_reset_hidden)
        layout.addWidget(reset_hidden_btn)

        # 4. Критерии «Требуют внимания»
        layout.addWidget(QLabel(f"<b>{t('plugin_start_sec_attention', 'Проверять в блоке «Требуют внимания»:', 'Check in «Need attention»:')}</b>"))
        cb_desc = QCheckBox(t("plugin_start_chk_desc", "Отсутствует описание серии", "Missing episode description"))
        cb_desc.setChecked(bool(self.settings.get("check_desc", True)))
        cb_prev = QCheckBox(t("plugin_start_chk_preview", "Отсутствует файл превью", "Missing preview file"))
        cb_prev.setChecked(bool(self.settings.get("check_preview", True)))
        cb_tags = QCheckBox(t("plugin_start_chk_tags", "Не заполнены теги серии", "Missing episode tags"))
        cb_tags.setChecked(bool(self.settings.get("check_tags", False)))

        layout.addWidget(cb_desc)
        layout.addWidget(cb_prev)
        layout.addWidget(cb_tags)

        # Кнопки сохранения
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        save_btn = QPushButton(t("btn_save", "Сохранить", "Save"))
        cancel_btn = QPushButton(t("btn_cancel", "Отмена", "Cancel"))
        cancel_btn.clicked.connect(dlg.reject)

        def _on_save() -> None:
            new_seq = hk_edit.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
            if new_seq:
                conflict = self.ctx.ui.find_shortcut_conflict(new_seq, exclude_id=self.SHORTCUT_ACTION_ID)
                if conflict:
                    QMessageBox.warning(
                        dlg,
                        self.name,
                        f"{t('plugin_start_shortcut_conflict', 'Сочетание клавиш уже занято:', 'Shortcut is already in use:')} {new_seq} ({conflict})",
                    )
                    return

            self.settings["show_on_startup"] = startup_cb.isChecked()
            self.settings["shortcut"] = new_seq
            self.settings["schedule_mode"] = "frequency" if rb_freq.isChecked() else "interval"
            self.settings["interval_days"] = spin_interval.value()
            self.settings["freq_count"] = spin_freq.value()
            self.settings["freq_period"] = combo_period.currentData()
            self.settings["stale_game_days"] = spin_stale.value()
            self.settings["check_desc"] = cb_desc.isChecked()
            self.settings["check_preview"] = cb_prev.isChecked()
            self.settings["check_tags"] = cb_tags.isChecked()
            self.save_settings()

            if self.is_enabled:
                self.ctx.ui.register_shortcut(
                    self.SHORTCUT_ACTION_ID,
                    new_seq,
                    self.show_start_screen,
                    label=t("plugin_start_hk_open", "Открыть стартовый экран", "Open start screen"),
                    source=self.name,
                )

            dlg.accept()

        save_btn.clicked.connect(_on_save)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        dlg.exec()