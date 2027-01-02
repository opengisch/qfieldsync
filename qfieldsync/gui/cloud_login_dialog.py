"""
/***************************************************************************
 QFieldCloudDialog
                                 A QGIS plugin
 Sync your projects to QField
                             -------------------
        begin                : 2020-08-01
        git sha              : $Format:%H$
        copyright            : (C) 2020 by OPENGIS.ch
        email                : info@opengis.ch
 ***************************************************************************/

/***************************************************************************
 *                                                                         *
 *   This program is free software; you can redistribute it and/or modify  *
 *   it under the terms of the GNU General Public License as published by  *
 *   the Free Software Foundation; either version 2 of the License, or     *
 *   (at your option) any later version.                                   *
 *                                                                         *
 ***************************************************************************/
"""

import os
from functools import partial
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from qgis.core import Qgis
from qgis.PyQt.QtCore import QEvent, QObject, Qt, QTimer
from qgis.PyQt.QtGui import QCursor, QIcon, QMovie, QPainter, QPalette, QPixmap
from qgis.PyQt.QtNetwork import QNetworkReply
from qgis.PyQt.QtSvg import QSvgRenderer
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QWidget,
)
from qgis.PyQt.uic import loadUiType

from qfieldsync.core.cloud_api import (
    OAUTH2_CONFIG_REQUEST_TIMEOUT_SECONDS,
    CloudAuthMethod,
    CloudNetworkAccessManager,
    QfcError,
    build_oauth2_auth_config,
)
from qfieldsync.core.preferences import Preferences
from qfieldsync.gui.utils import extract_theme_from_qgis_settings

FETCH_AUTH_METHODS_TIMER_INTERVAL = 750

QGIS_MIN_VERSION_FOR_OAUTH2_EXTRA_TOKENS = 34400  # QGIS 3.44

CloudLoginDialogUi, _ = loadUiType(
    os.path.join(os.path.dirname(__file__), "../ui/cloud_login_dialog.ui")
)


class CloudLoginDialog(QDialog, CloudLoginDialogUi):
    instance = None

    # timer used to avoid spamming QFC server,
    # when fetching server's auth providers.
    _fetch_auth_methods_timer: QTimer = QTimer()

    @staticmethod
    def show_auth_dialog(
        network_manager: CloudNetworkAccessManager,
        accepted_cb: Optional[Callable] = None,
        rejected_cb: Optional[Callable] = None,
        parent: Optional[QWidget] = None,
    ):
        if not CloudLoginDialog.instance:
            CloudLoginDialog.instance = CloudLoginDialog(network_manager, parent)
            CloudLoginDialog.instance.authenticate()

            if accepted_cb:
                CloudLoginDialog.instance.accepted.connect(accepted_cb)

            if rejected_cb:
                CloudLoginDialog.instance.rejected.connect(rejected_cb)

            def on_finished(_result):
                if CloudLoginDialog.instance:
                    CloudLoginDialog.instance.deleteLater()
                    CloudLoginDialog.instance = None

            CloudLoginDialog.instance.finished.connect(on_finished)
        elif parent:
            CloudLoginDialog.setParent(parent)

        CloudLoginDialog.instance.show()
        CloudLoginDialog.instance.raise_()
        CloudLoginDialog.instance.activateWindow()

        return CloudLoginDialog.instance

    def __init__(  # noqa: PLR0915
        self,
        network_manager: CloudNetworkAccessManager,
        parent: Optional[QWidget] = None,
    ) -> None:
        """Constructor."""
        super().__init__(parent=parent)

        self.setupUi(self)
        self.setModal(True)

        self.preferences = Preferences()
        self.network_manager = network_manager

        self.qfieldCloudIntro.setMargin(10)

        self.buttonBox.setEnabled(False)
        self.buttonBox.hide()

        self._fetch_auth_methods_timer.setInterval(FETCH_AUTH_METHODS_TIMER_INTERVAL)
        self._fetch_auth_methods_timer.setSingleShot(True)
        self._fetch_auth_methods_timer.timeout.connect(
            self.fetch_server_auth_capabilities
        )

        self.signInUsernameButton.clicked.connect(
            self.on_credentials_login_button_clicked
        )

        self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).setText(
            self.tr("Sign In")
        )
        self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).clicked.connect(
            self.on_credentials_login_button_clicked
        )
        self.buttonBox.button(QDialogButtonBox.StandardButton.Cancel).clicked.connect(
            self.on_cancel_button_clicked
        )

        self.signInUsernameGroupBox.setEnabled(False)

        self.serverUrlLineEdit.setPlaceholderText(
            f"{self.network_manager.default_server_url()} ({self.tr('default')})"
        )
        self.on_server_url_focus_changed(False)

        self.serverUrlButton.clicked.connect(self.on_server_url_button_clicked)

        self.switchServerButton.setAutoRaise(True)
        self.switchServerButton.clicked.connect(self.on_switch_server_button_clicked)

        cfg = self.network_manager.auth()
        current_server = cfg.uri() or self.network_manager.url
        if current_server != self.network_manager.default_server_url():
            self.serverUrlLineEdit.setText(cfg.uri() or self.network_manager.url)
            self.serverUrlLineEdit.setVisible(True)
            self.serverUrlButton.setVisible(True)
            self.switchServerButton.setVisible(False)
        else:
            self.serverUrlLineEdit.setText("")
            self.serverUrlLineEdit.setVisible(False)
            self.serverUrlButton.setVisible(False)
            self.switchServerButton.setVisible(True)

        self.serverUrlLineEdit.installEventFilter(self)
        self.serverUrlLineEdit.textChanged.connect(self.on_server_url_text_changed)

        if self.network_manager == CloudAuthMethod.CREDENTIALS:
            self.usernameLineEdit.setText(cfg.config("username"))
            self.passwordLineEdit.setText(cfg.config("password"))

        remember_me = self.preferences.value("qfieldCloudRememberMe")
        self.rememberMeCheckBox.setChecked(remember_me)

        self.network_manager.login_finished.connect(self.on_login_finished)

        self.qfieldCloudIcon.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.qfieldCloudIcon.setPixmap(
            QPixmap(
                os.path.join(
                    os.path.dirname(__file__), "../resources/qfieldcloud_logo.png"
                )
            )
        )
        self.qfieldCloudIcon.setMinimumSize(175, 180)
        self.rejected.connect(self.on_rejected)
        self.hide()

        self._sso_login_buttons: list[QPushButton] = []

        self.ssoCancelLoginButton.setIcon(
            self.buttonBox.button(QDialogButtonBox.StandardButton.Cancel).icon()
        )
        self.ssoCancelLoginButton.clicked.connect(
            self.on_cancel_sso_login_button_clicked
        )

        self.sso_timer = QTimer()
        self.sso_timer.setInterval(1000)
        self.sso_timer.timeout.connect(self.on_sso_timer_tick)

        self.sso_ongoing_spinner = QMovie(":/images/themes/default/mIconLoading.gif")
        self.ssoSpinnerLabel.setMovie(self.sso_ongoing_spinner)
        self.ssoSpinnerLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.ssoLoginOngoingGroupBox.show()

        self.fetch_server_auth_capabilities()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj == self.serverUrlLineEdit:
            if event.type() == QEvent.Type.FocusIn:
                self.on_server_url_focus_changed(True)
            elif event.type() == QEvent.Type.FocusOut:
                self.on_server_url_focus_changed(False)

        return super().eventFilter(obj, event)

    def on_rejected(self) -> None:
        QApplication.restoreOverrideCursor()
        if self.parent():
            self.parent().setEnabled(True)
            self.setEnabled(True)

    def clear_login_widgets(self) -> None:
        # disable credentials inputs
        self.usernameLineEdit.setEnabled(False)
        self.passwordLineEdit.setEnabled(False)
        self.signInUsernameButton.setEnabled(False)

        self.signInUsernameGroupBox.setEnabled(False)
        self.authenticationDivider.setVisible(False)

        for push_button in self._sso_login_buttons:
            push_button.deleteLater()

        self._sso_login_buttons = []

    def fetch_server_auth_capabilities(self) -> None:
        """Fetches the provided server authentication method capabilities."""
        self.clear_login_widgets()
        self.switchServerButton.setEnabled(False)
        self.network_manager.set_url(self.current_server_url())
        self.auth_methods_reply = self.network_manager.get_auth_capabilities()
        self.auth_methods_reply.finished.connect(self.on_fetch_auth_methods_finished)

    def on_fetch_auth_methods_finished(self) -> None:
        try:
            auth_methods = self.network_manager.json_array(self.auth_methods_reply)
        except QfcError:
            self.signInUsernameGroupBox.setEnabled(True)
            self.usernameLineEdit.setFocus()
            return

        self.signInUsernameGroupBox.setEnabled(True)
        self.ssoLoginOngoingGroupBox.hide()

        self.clear_login_widgets()
        self.switchServerButton.setEnabled(True)

        has_credentials = False

        if len(auth_methods) > 0:
            self.signInUsernameGroupBox.setEnabled(True)

        for auth_method in auth_methods:
            if auth_method["id"] == "credentials":
                self.usernameLineEdit.setEnabled(True)
                self.passwordLineEdit.setEnabled(True)
                self.signInUsernameButton.setEnabled(True)
                has_credentials = True
                continue

            # Mirror the web login page: show an "Or" divider between the credentials
            # form and the SSO provider buttons only when both are present.
            if has_credentials and not self._sso_login_buttons:
                self.authenticationDivider.setVisible(True)

            login_button = QPushButton(auth_method["name"])
            login_button.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))

            self.set_sso_provider_button_style(auth_method.get("styles"), login_button)

            login_button.clicked.connect(
                partial(self.on_login_with_sso_provider_button_clicked, auth_method)
            )
            self.signInUsernameGroupBox.layout().addRow(login_button)
            self._sso_login_buttons.append(login_button)

        self.usernameLineEdit.setFocus()

    def set_sso_provider_button_style(
        self, style_data: dict[str, str], button: QPushButton
    ) -> None:
        """
        Apply style to a SSO provider login button.

        Args:
            style_data: style JSON for the provider, served by QFieldCloud.
            button: button to apply the style to.

        """
        theme = style_data.get(extract_theme_from_qgis_settings(), {})
        button.setStyleSheet(
            """
            background-color: {color_fill};
            border-color: {color_stroke};
            color: {color_text};
            """.format(
                # NOTE Ideally we want to escape the values before we inject them into CSS
                color_fill=theme.get("color_fill", "#ffffff"),
                color_stroke=theme.get("color_stroke", "#747775"),
                color_text=theme.get("color_text", "#1F1F1F"),
            )
        )

        # download svg logo and apply it to button
        icon_url = theme.get("logo")
        if icon_url:
            icon_reply = self.network_manager.get_remote_resource(icon_url)
            icon_reply.finished.connect(
                partial(self.on_get_svg_logo_reply_finished, icon_reply, button)
            )

    def on_get_svg_logo_reply_finished(self, reply, button: QPushButton) -> None:
        if reply.error() != QNetworkReply.NetworkError.NoError:
            return

        svg_data = reply.readAll()
        renderer = QSvgRenderer(svg_data)

        pixmap = QPixmap(32, 32)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        renderer.render(painter)
        painter.end()

        button.setIcon(QIcon(pixmap))

    def authenticate(self) -> None:
        self.usernameLineEdit.setEnabled(True)
        self.passwordLineEdit.setEnabled(True)
        self.rememberMeCheckBox.setEnabled(True)
        self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)

        if self.parent() and not isinstance(self.parent(), QMainWindow):
            self.parent().setEnabled(False)
            self.setEnabled(True)

        cfg = self.network_manager.auth()

        auth_method = self.network_manager.auth_method

        if auth_method == CloudAuthMethod.CREDENTIALS:
            self.usernameLineEdit.setEnabled(False)
            self.passwordLineEdit.setEnabled(False)
            self.rememberMeCheckBox.setEnabled(False)
            self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)

            self.network_manager.set_url(cfg.uri())
            self.network_manager.set_auth(self.network_manager.url, token="")  # nosec B106
            # don't trust the password, just login once again
            self.network_manager.login_with_credentials(
                cfg.config("username"), cfg.config("password")
            )

        elif auth_method == CloudAuthMethod.SSO:
            self.network_manager.set_url(cfg.uri())
            self.network_manager.login_with_sso()

        elif not cfg.config("token") or not self.parent():
            self.show()
            self.raise_()
            self.activateWindow()

    def current_server_url(self) -> None:
        if (
            self.serverUrlLineEdit.text()
            and self.serverUrlLineEdit.text()
            != self.network_manager.default_server_url()
        ):
            return self.serverUrlLineEdit.text()

        return self.network_manager.default_server_url()

    def on_server_url_text_changed(self) -> None:
        """
        Triggers an upcoming fetch of QFC auth capabilities, in the near future.
        Using a timer, doing nothing if the timer is already programmed.
        Called when server URL text changed event happens.
        """
        server_url = self.current_server_url()
        result = urlparse(server_url)
        if all([result.scheme, result.netloc]):
            if self._fetch_auth_methods_timer.isActive():
                return

            self._fetch_auth_methods_timer.start()

    def on_server_url_focus_changed(self, focused: bool) -> None:
        palette = self.usernameLineEdit.palette()
        if not focused:
            palette.setColor(
                QPalette.ColorRole.PlaceholderText,
                palette.color(QPalette.ColorRole.Text),
            )

        self.serverUrlLineEdit.setPalette(palette)

    def on_switch_server_button_clicked(self) -> None:
        self.serverUrlLineEdit.setVisible(True)
        self.serverUrlButton.setVisible(True)
        self.serverUrlLineEdit.setFocus()
        self.switchServerButton.setVisible(False)

    def on_server_url_button_clicked(self) -> None:
        menu = QMenu(self.serverUrlButton)

        action = QAction(
            f"{self.network_manager.default_server_url()} ({self.tr('default')})", menu
        )
        action.triggered.connect(lambda: self.on_server_url_button_action_triggered(""))
        menu.addAction(action)

        history_urls = self.preferences.value("qfieldCloudServerUrlsHistory") or []

        if self.network_manager.default_server_url() in history_urls:
            history_urls.remove(self.network_manager.default_server_url())

        if history_urls:
            menu.addSeparator()

            for url in history_urls:
                action = QAction(url, menu)
                action.triggered.connect(
                    lambda checked, server_url=url: (  # noqa: ARG005
                        self.on_server_url_button_action_triggered(server_url)
                    )
                )
                menu.addAction(action)

        menu.addSeparator()
        action = QAction(self.tr("Clear History"), menu)
        action.setEnabled(len(history_urls) > 0)
        action.triggered.connect(
            lambda: self.preferences.set_value("qfieldCloudServerUrlsHistory", [])
        )
        menu.addAction(action)

        menu.popup(self.serverUrlButton.pos())

    def on_server_url_button_action_triggered(self, action_url: str) -> None:
        self.serverUrlLineEdit.setText(action_url)
        self._fetch_auth_methods_timer.stop()
        self.fetch_server_auth_capabilities()

    def on_credentials_login_button_clicked(self) -> None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)

        self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.rememberMeCheckBox.setEnabled(False)

        server_url = self.current_server_url()
        username = self.usernameLineEdit.text()
        password = self.passwordLineEdit.text()
        remember_me = self.rememberMeCheckBox.isChecked()

        self.network_manager.set_url(server_url)
        self.network_manager.set_auth_method(CloudAuthMethod.CREDENTIALS)
        self.network_manager.set_auth(server_url, username=username, password=password)
        self.network_manager.login_with_credentials(username, password)

        self.preferences.set_value("qfieldCloudRememberMe", remember_me)

    def on_login_finished(self) -> None:
        QApplication.restoreOverrideCursor()
        if self.parent():
            self.parent().setEnabled(True)
            self.setEnabled(True)

        if not self.network_manager.is_authenticated():
            self.loginFeedbackLabel.setText(self.network_manager.get_last_login_error())
            self.loginFeedbackLabel.setVisible(True)
            self.usernameLineEdit.setEnabled(True)
            self.passwordLineEdit.setEnabled(True)
            self.rememberMeCheckBox.setEnabled(True)
            self.buttonBox.button(QDialogButtonBox.StandardButton.Ok).setEnabled(True)
            return

        current_url = self.current_server_url()
        if current_url:
            history = self.preferences.value("qfieldCloudServerUrlsHistory") or []
            if current_url not in history:
                history.append(current_url)
                self.preferences.set_value("qfieldCloudServerUrlsHistory", history)

        self.usernameLineEdit.setEnabled(False)
        self.passwordLineEdit.setEnabled(False)
        self.rememberMeCheckBox.setEnabled(False)
        self.done(QDialog.DialogCode.Accepted)

    def on_login_with_sso_provider_button_clicked(
        self, provider_data: dict[str, Any]
    ) -> None:
        # If QFieldCloud is providing OAuth2 IDPs and QGIS has version < 3.44,
        # OAuth2 extra_tokens are not supported.
        if Qgis.versionInt() < QGIS_MIN_VERSION_FOR_OAUTH2_EXTRA_TOKENS:
            QMessageBox.warning(
                None,
                "QFieldSync",
                self.tr(
                    "QFieldCloud SSO login requires QGIS 3.44 or newer, please upgrade QGIS."
                ),
            )
            return

        server_url = self.current_server_url()
        auth_config = build_oauth2_auth_config(
            provider_data,
            server_url,
            should_persist_token=self.rememberMeCheckBox.isChecked(),
        )

        self.network_manager.set_url(server_url)
        self.network_manager.set_auth_method(CloudAuthMethod.SSO)
        self.network_manager.set_sso_auth_config(auth_config)

        self.signInUsernameGroupBox.setEnabled(False)
        self.ssoLoginOngoingGroupBox.show()
        self.sso_ongoing_spinner.start()

        self.sso_timer_remaining = OAUTH2_CONFIG_REQUEST_TIMEOUT_SECONDS * 1000
        self.sso_timer.start()
        self.network_manager.login_finished.connect(self.sso_timer.stop)

        self.network_manager.login_with_sso()

    def cancel_sso_login(self) -> None:
        self.signInUsernameGroupBox.setEnabled(True)
        self.ssoLoginOngoingGroupBox.hide()

        self.sso_ongoing_spinner.stop()

        self.network_manager.cancel_sso_login()

    def on_cancel_sso_login_button_clicked(self) -> None:
        self.cancel_sso_login()
        self.sso_timer.stop()

    def on_sso_timer_tick(self) -> None:
        self.sso_timer_remaining -= 1000
        self.ssoCancelLoginButton.setText(
            self.tr("Cancel Sign In ({seconds})").format(
                seconds=self.sso_timer_remaining // 1000
            )
        )

        if self.sso_timer_remaining < 0:
            self.cancel_sso_login()
            self.sso_timer.stop()

    def on_cancel_button_clicked(self):
        self.reject()
