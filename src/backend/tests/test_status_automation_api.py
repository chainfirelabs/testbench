"""Network Scan's "set to Available when online", end to end against PostgreSQL."""
from unittest.mock import patch

from test_device_schema_api import SchemaCase


class StatusAutomationTests(SchemaCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from app.db import SessionLocal
        from app.models import DeviceTypePlugin

        cls.router_id = cls.types()["router"]["id"]
        cls.switch_id = cls.types()["switch"]["id"]
        with SessionLocal() as db:
            db.add(DeviceTypePlugin(device_type_id=cls.router_id, plugin_id="network-scan",
                                    enabled=True, configuration={"auto_available": True}))
            # Enabled, but the option left at its default.
            db.add(DeviceTypePlugin(device_type_id=cls.switch_id, plugin_id="network-scan",
                                    enabled=True, configuration={}))
            db.commit()

    def a_device(self, unique_id, device_type, status):
        response = self.post("/api/v1/devices", {
            "unique_id": unique_id, "device_type": device_type, "status": status,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def scan(self, device_id, *, online=True):
        from app.db import SessionLocal
        from app.models import Device
        from app.services import scan

        with (SessionLocal() as db,
              patch.object(scan, "_device_targets", return_value=[("lan", "192.0.2.10")]),
              patch.object(scan, "_check_icmp", return_value=online),
              patch.object(scan, "_check_tcp", return_value=False)):
            result = scan.scan_device(db, db.get(Device, device_id), timeout=0.1)
            db.commit()
        return result

    def status_of(self, device_id):
        return self.get(f"/api/v1/devices/{device_id}").json()["status"]

    def test_a_missing_device_that_comes_back_online_is_set_available(self):
        device = self.a_device("auto-missing", "router", "missing")
        result = self.scan(device["id"])
        self.assertEqual(result["status_change"], {"old": "missing", "new": "available"})
        self.assertEqual(self.status_of(device["id"]), "available")
        newest = self.get(f"/api/v1/devices/{device['id']}/changelog").json()["items"][0]
        self.assertEqual(newest["action"], "device.status.auto_available")
        self.assertEqual(newest["changes"], [
            {"field": "status", "label": "Status", "old": "missing", "new": "available"},
        ])

    def test_it_stays_off_where_the_option_was_not_turned_on(self):
        device = self.a_device("auto-default-off", "switch", "missing")
        self.assertIsNone(self.scan(device["id"])["status_change"])
        self.assertEqual(self.status_of(device["id"]), "missing")

    def test_a_status_set_while_online_is_moved_back_by_the_next_scan(self):
        device = self.a_device("auto-inventory", "router", "missing")
        self.scan(device["id"])
        self.patch_(f"/api/v1/devices/{device['id']}", {"status": "inventory"})
        self.assertEqual(self.status_of(device["id"]), "inventory")
        result = self.scan(device["id"])
        self.assertEqual(result["status_change"], {"old": "inventory", "new": "available"})
        self.assertEqual(self.status_of(device["id"]), "available")

    def test_an_offline_scan_leaves_the_status_alone(self):
        device = self.a_device("auto-offline", "router", "missing")
        self.assertIsNone(self.scan(device["id"], online=False)["status_change"])
        self.assertEqual(self.status_of(device["id"]), "missing")

    def test_the_plugins_tab_lists_the_types_status_options(self):
        body = self.get(f"/api/v1/device-schema/types/{self.router_id}/plugins").json()
        self.assertIn("available", body["status_options"])
        self.assertIn("missing", body["status_options"])
        row = next(item for item in body["plugins"] if item["plugin_id"] == "network-scan")
        self.assertEqual(row["configuration"], {"auto_available": True})

    def test_saving_refuses_a_checkout_in_the_status_list(self):
        response = self.put(f"/api/v1/device-schema/types/{self.switch_id}/plugins", {"plugins": [{
            "plugin_id": "network-scan", "enabled": True,
            "configuration": {"auto_available": True, "auto_available_statuses": ["checked_out"]},
        }]})
        self.assertEqual(response.status_code, 422, response.text)
        self.assertIn("checked_out", response.json()["detail"])
