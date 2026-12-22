"""
/***************************************************************************
 QFieldSync
                              -------------------
        begin                : 2021-07-20
        git sha              : $Format:%H$
        copyright            : (C) 2021 by OPENGIS.ch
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

from pathlib import Path

from libqfieldsync.layer import LayerSource, SyncAction
from libqfieldsync.utils.file_utils import copy_attachments
from libqfieldsync.utils.qgis import get_qgis_files_within_dir, make_temp_qgis_file
from qgis.core import QgsMapLayer, QgsProject, QgsVirtualLayerDefinition
from qgis.PyQt.QtCore import QCoreApplication, QObject, QUrl, pyqtSignal
from qgis.utils import iface

from qfieldsync.core.errors import QFieldSyncError
from qfieldsync.core.preferences import Preferences
from qfieldsync.utils.qgis_utils import open_project


class CloudConverter(QObject):
    warning = pyqtSignal(str, str)
    total_progress_updated = pyqtSignal(int, int, str)

    def __init__(
        self,
        project: QgsProject,
        export_directory: str,
        convert_online_layers: bool = False,
    ):
        super().__init__(parent=None)
        self.project = project
        self.__layers = []

        # elipsis workaround
        self.trUtf8 = self.tr

        self.export_directory = Path(export_directory)
        self.convert_online_layers = convert_online_layers

    def convert(self) -> None:  # noqa: PLR0912, PLR0915
        """Convert the project to a cloud project."""
        original_project_filename = Path(self.project.fileName())
        converted_project_filename = self.export_directory.joinpath(
            f"{self.project.baseName()}_cloud.qgs"
        )
        backup_project_path = make_temp_qgis_file(self.project)
        is_converted = False

        try:
            if not self.export_directory.exists():
                self.export_directory.mkdir(parents=True, exist_ok=True)

            if get_qgis_files_within_dir(self.export_directory):
                raise QFieldSyncError(
                    self.tr("The destination folder already contains a project file")
                )

            self.total_progress_updated.emit(0, 100, self.trUtf8("Converting project…"))
            self.__layers = list(self.project.mapLayers().values())

            # Loop through all layers and copy them to the destination folder
            for current_layer_index, layer in enumerate(self.__layers):
                self.total_progress_updated.emit(
                    current_layer_index,
                    len(self.__layers),
                    self.trUtf8("Copying layers…"),
                )

                layer_source = LayerSource(layer)
                if not layer_source.is_supported:
                    self.project.removeMapLayer(layer)
                    continue

                if layer.dataProvider() is not None:
                    # layer stored in shared dataset path, skip
                    if layer_source.is_localized_path:
                        continue

                if layer.type() == QgsMapLayer.LayerType.VectorLayer:
                    if (
                        layer.dataProvider()
                        and layer.dataProvider().name() == "virtual"
                    ):
                        url = QUrl.fromEncoded(layer.source().encode("ascii"))
                        valid = url.isValid()
                        if valid:
                            definition = QgsVirtualLayerDefinition.fromUrl(url)
                            for source in definition.sourceLayers():
                                if not source.isReferenced():
                                    valid = False
                                    break

                        if not valid:
                            # virtual layers with non-referenced sources are not supported
                            self.warning.emit(
                                self.tr("Cloud Converter"),
                                self.tr(
                                    "The virtual layer '{}' is not valid or contains non-referenced source(s) and could not be converted and was therefore removed from the cloud project."
                                ).format(layer.name()),
                            )
                            self.project.removeMapLayer(layer)
                            continue
                    elif (not layer_source.is_file and self.convert_online_layers) or (
                        not layer.readOnly()
                        and layer_source.default_cloud_action == SyncAction.OFFLINE
                        and layer_source.pk_attr_name == ""
                    ):
                        if not layer_source.convert_to_gpkg(self.export_directory):
                            # something went wrong, remove layer and inform the user that layer will be missing
                            self.warning.emit(
                                self.tr("Cloud Converter"),
                                self.tr(
                                    "The layer '{}' could not be converted and was therefore removed from the cloud project."
                                ).format(layer.name()),
                            )
                            self.project.removeMapLayer(layer)
                            continue
                    else:
                        layer_source.copy(
                            original_project_filename.parent,
                            self.export_directory,
                            [],
                        )
                else:
                    layer_source.copy(
                        original_project_filename.parent,
                        self.export_directory,
                        [],
                    )

                layer.setCustomProperty(
                    "QFieldSync/cloud_action", layer_source.default_cloud_action
                )

            # save the offline project twice so that the offline plugin can "know" that it's a relative path
            if not self.project.write(str(converted_project_filename)):
                raise QFieldSyncError(
                    self.tr('Failed to save project to "{}".').format(
                        str(converted_project_filename)
                    )
                )

            # export the DCIM folder
            for attachment_dir in Preferences().value("attachmentDirs"):
                copy_attachments(
                    original_project_filename.parent,
                    converted_project_filename.parent,
                    attachment_dir,
                )

            title = self.project.title()
            title_suffix = self.tr("(QFieldCloud)")
            if not title.endswith(title_suffix):
                self.project.setTitle("{} {}".format(title, title_suffix))
            # Now we have a project state which can be saved as cloud project
            self.project.write(str(converted_project_filename))
            is_converted = True
        finally:
            # We need to let the app handle events before loading the next project or QGIS will crash with rasters
            QCoreApplication.processEvents()
            self.project.clear()
            QCoreApplication.processEvents()

            # TODO @suricactus: whatcha gonna do if QgsProject::read()/write() fails
            if is_converted:
                iface.addProject(str(converted_project_filename))
            else:
                open_project(str(original_project_filename), backup_project_path)

        self.total_progress_updated.emit(100, 100, self.tr("Finished"))
