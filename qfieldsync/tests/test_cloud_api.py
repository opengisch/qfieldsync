"""
/***************************************************************************
 QFieldSync
                              -------------------
        begin                : 2026
        copyright            : (C) 2026 by OPENGIS.ch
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

from qgis.testing import start_app, unittest

from qfieldsync.core.cloud_api import CloudAuthMethod, CloudNetworkAccessManager

# Cleaning up the application is turned off to avoid segfaults upon exiting tests
start_app(cleanup=False)


class CloudNetworkAccessManagerTest(unittest.TestCase):
    def setUp(self):
        self.network_manager = CloudNetworkAccessManager()
        self.network_manager.auth_method = CloudAuthMethod.SSO
        self.network_manager.current_username = "ninja"

    def test_display_name_is_the_full_name(self):
        self.network_manager.user_details = {"full_name": "Ninja Turtle"}

        self.assertEqual(self.network_manager.get_display_name(), "Ninja Turtle")

    def test_display_name_falls_back_to_the_username(self):
        for user_details in ({}, {"full_name": ""}, {"full_name": None}):
            with self.subTest(user_details=user_details):
                self.network_manager.user_details = user_details

                self.assertEqual(self.network_manager.get_display_name(), "ninja")


if __name__ == "__main__":
    unittest.main()
