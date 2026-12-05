"""Network Scan's "set to Available when online" rule, without a database."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import pytest

from app.models import Device
from app.services import scan, status_automation as automation
from app.services.plugin_configuration import validate_plugin_configuration


def device(status="missing", online=False, device_type_id="router", **data):
    item = Device(id="device-1", unique_id="dev-1", device_type_id=device_type_id)
    item._data = {"status": status, "online_status": online, **data}
    return item


def assignment(**configuration):
    return {"network-scan": NS(configuration=configuration)}


def run(item, plugins, *, online=True, status_options=("available", "checked_out", "inventory", "missing", "broken")):
    status_field = NS(options=tuple(status_options))
    with (patch.object(automation, "get_allowed_plugins", return_value=plugins),
          patch.object(automation, "effective_field_map", return_value={"status": status_field}),
          patch.object(automation, "emit_status_change", return_value={}) as hooks,
          patch.object(automation, "log_action") as audit):
        change = automation.apply_auto_available(Mock(), item, online=online, trigger="scan")
    return change, hooks, audit


def test_off_by_default_when_network_scan_has_no_setting():
    item = device()
    change, hooks, audit = run(item, assignment())
    assert change is None and item.status == "missing"
    hooks.assert_not_called()
    audit.assert_not_called()


def test_does_nothing_when_network_scan_is_not_enabled_for_the_type():
    item = device()
    change, _, _ = run(item, {})
    assert change is None and item.status == "missing"


def test_coming_back_online_sets_available_and_records_who_and_why():
    item = device("missing")
    change, hooks, audit = run(item, assignment(auto_available=True))
    assert change == {"old": "missing", "new": "available"}
    assert item.status == "available"
    hooks.assert_called_once()
    assert hooks.call_args.args[2:] == ("missing", "available", None)
    args = audit.call_args.args
    assert args[1] is None and args[2] == "device.status.auto_available" and args[4] == "device-1"
    assert args[5]["diff"] == {"status": {"old": "missing", "new": "available"}}
    assert args[5]["trigger"] == "scan"


@pytest.mark.parametrize("status", ["available", "checked_out"])
def test_never_touches_available_or_a_checkout(status):
    item = device(status)
    change, _, audit = run(item, assignment(auto_available=True))
    assert change is None and item.status == status
    audit.assert_not_called()


def test_a_device_that_was_already_online_is_moved_too():
    """A reachable device set to inventory goes back to available at the next scan."""
    item = device("inventory", online=True)
    change, _, _ = run(item, assignment(auto_available=True))
    assert change == {"old": "inventory", "new": "available"}
    assert item.status == "available"


def test_an_offline_result_changes_nothing():
    item = device("missing")
    change, _, _ = run(item, assignment(auto_available=True), online=False)
    assert change is None and item.status == "missing"


def test_a_status_list_limits_which_statuses_move():
    plugins = assignment(auto_available=True, auto_available_statuses=["missing"])
    moved, kept = device("missing"), device("broken")
    assert run(moved, plugins)[0] is not None
    assert run(kept, plugins)[0] is None
    assert kept.status == "broken"


def test_null_statuses_cover_custom_options_too():
    item = device("on_loan")
    options = ("available", "checked_out", "on_loan")
    change, _, _ = run(item, assignment(auto_available=True, auto_available_statuses=None), status_options=options)
    assert change == {"old": "on_loan", "new": "available"}


def test_refuses_when_available_is_not_a_status_option():
    item = device("missing")
    change, _, audit = run(item, assignment(auto_available=True), status_options=("missing", "broken"))
    assert change is None and item.status == "missing"
    audit.assert_not_called()


def test_a_device_override_can_turn_it_off_for_one_device():
    plugins = assignment(auto_available=True, _device_overrides={"device-1": {"auto_available": False}})
    item = device("missing")
    assert run(item, plugins)[0] is None


def test_a_rule_can_turn_it_on_for_matching_devices():
    plugins = assignment(_rules=[{
        "field_key": "make", "operator": "equals", "value": "Acme",
        "configuration": {"auto_available": True},
    }])
    assert run(device("missing", make="Acme"), plugins)[0] is not None
    assert run(device("missing", make="Other"), plugins)[0] is None


def test_hook_failures_are_kept_in_the_audit_entry():
    item = device("missing")
    status_field = NS(options=("available", "missing"))
    with (patch.object(automation, "get_allowed_plugins", return_value=assignment(auto_available=True)),
          patch.object(automation, "effective_field_map", return_value={"status": status_field}),
          patch.object(automation, "emit_status_change", return_value={"pager": "boom"}),
          patch.object(automation, "log_action") as audit):
        automation.apply_auto_available(Mock(), item, online=True, trigger="scan")
    assert audit.call_args.args[5]["hook_failures"] == {"pager": "boom"}


def test_scan_device_passes_the_scan_result():
    item = device("missing", online=False)
    with (patch.object(scan, "_device_targets", return_value=[("lan", "192.0.2.1")]),
          patch.object(scan, "_check_icmp", return_value=True),
          patch.object(scan, "_check_tcp", return_value=False),
          patch.object(automation, "apply_auto_available", return_value={"old": "missing", "new": "available"}) as rule):
        result = scan.scan_device(Mock(), item, timeout=0.1)
    assert rule.call_args.kwargs == {"online": True, "trigger": "scan"}
    assert result["status_change"] == {"old": "missing", "new": "available"}
    assert item.online_status is True


def test_scan_device_without_an_address_never_runs_the_rule():
    item = device("missing")
    with (patch.object(scan, "_device_targets", return_value=[]),
          patch.object(automation, "apply_auto_available") as rule):
        result = scan.scan_device(Mock(), item, timeout=0.1)
    rule.assert_not_called()
    assert "status_change" not in result


@pytest.mark.parametrize("configuration", [
    {},
    {"auto_available": True},
    {"auto_available": False, "auto_available_statuses": None},
    {"auto_available": True, "auto_available_statuses": ["missing", "broken"]},
    {"_rules": [{"field_key": "make", "configuration": {"auto_available": True}}]},
    {"_device_overrides": {"device-1": {"auto_available": False}}},
])
def test_valid_network_scan_configuration(configuration):
    validate_plugin_configuration("network-scan", configuration)


@pytest.mark.parametrize("configuration,message", [
    ({"auto_available": "yes"}, "true, false"),
    ({"auto_available_statuses": "missing"}, "list"),
    ({"auto_available_statuses": [""]}, "list"),
    ({"auto_available_statuses": ["missing", "missing"]}, "duplicates"),
    ({"auto_available_statuses": ["available"]}, "cannot include available"),
    ({"auto_available_statuses": ["missing", "checked_out"]}, "cannot include checked_out"),
    ({"_rules": [{"field_key": "make", "configuration": {"auto_available": 1}}]}, "true, false"),
])
def test_invalid_network_scan_configuration(configuration, message):
    with pytest.raises(ValueError, match=message):
        validate_plugin_configuration("network-scan", configuration)


def _yaml_with_network_scan_config(config_lines: list[str]) -> str:
    """The shared valid document, with Network Scan given these config lines."""
    import re
    from test_device_schema_yaml import VALID
    found = re.search(r"\n( *)- id: network-scan\n( *)enabled: true\n", VALID)
    assert found, "the fixture no longer enables network-scan"
    indent = found.group(2)
    config = indent + "config:\n" + "".join(indent + "  " + line + "\n" for line in config_lines)
    return VALID[:found.end()] + config + VALID[found.end():]


def test_yaml_accepts_the_documented_network_scan_settings():
    from app.services.device_schema_yaml import parse_document
    parse_document(_yaml_with_network_scan_config(
        ["auto_available: true", "auto_available_statuses: [missing]"]))


def test_yaml_rejects_a_checkout_in_the_status_list():
    from app.services.device_schema_yaml import DocumentError, parse_document
    with pytest.raises(DocumentError, match="checked_out"):
        parse_document(_yaml_with_network_scan_config(
            ["auto_available: true", "auto_available_statuses: [checked_out]"]))
