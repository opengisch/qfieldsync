import tempfile
from unittest.mock import Mock

from qgis.testing import start_app, unittest

from qfieldsync.core.cloud_project import CloudProject
from qfieldsync.core.cloud_transferrer import CloudTransferrer

# Cleaning up the application is turned off to avoid segfaults upon exiting tests
start_app(cleanup=False)


class CloudTransferrerTest(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)

        self.local_dir = tmp_dir.name
        self.network_manager = Mock()
        self.cloud_project = CloudProject(
            {
                "id": "p1",
                "local_dir": self.local_dir,
            }
        )

    def test_only_rejected_files_do_not_abort_the_upload(self):
        transferrer = CloudTransferrer(self.network_manager, self.cloud_project)
        uploader = transferrer.throttled_uploader = Mock()
        uploader.transfers = {
            "rejected.txt": Mock(is_rejected=True),
            "failed.txt": Mock(is_rejected=False),
        }

        on_error = transferrer._on_throttled_upload_error  # noqa: SLF001

        on_error("rejected.txt", "")
        uploader.abort.assert_not_called()

        on_error("failed.txt", "")
        uploader.abort.assert_called_once()
