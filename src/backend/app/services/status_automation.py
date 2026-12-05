"""Optional status automation driven by network scans.

When a device answers a probe, an administrator may want a status such as
`missing` or `inventory` to stop claiming the device is out of service. This
module holds that one rule: **Set to Available when online**.

It is configured on the Network Scan plugin's assignment for a device type
(`DeviceTypePlugin.configuration`), not anywhere global, so:

* it only exists where Network Scan is enabled — a type that is never scanned
  has nothing to drive it;
* it is off unless `auto_available` is explicitly `true`;
* the plugin's ordered rules and per-device overrides apply to it the same way
  they apply to every other plugin setting.

Two statuses are never changed by it. `available` is already the target, and
`checked_out` belongs to its holder: ending a checkout has its own rules
(holder or admin only, purpose and due date cleared, the holder told), and a
probe is none of those.

It fires on every scan that finds the device online, whether or not it was
online before: a reachable device given another status (for example
`inventory`) is moved back to `available` by the next scan. To keep a status
on a reachable device, limit the rule with `auto_available_statuses` or turn it
off for that device with a per-device override.
"""

from sqlalchemy.orm import Session

from ..models import Device
from .audit import log_action
from .device_schema import effective_field_map, get_allowed_plugins
from .hooks import emit_status_change
from .plugin_configuration import resolve_plugin_configuration

NETWORK_SCAN_PLUGIN_ID = "network-scan"
AUTO_AVAILABLE = "auto_available"
AUTO_AVAILABLE_STATUSES = "auto_available_statuses"
TARGET_STATUS = "available"
# Never moved by a probe; see the module docstring.
NEVER_AUTOMATED = frozenset({"available", "checked_out"})
AUDIT_ACTION = "device.status.auto_available"


def auto_available_policy(db: Session, device: Device) -> tuple[bool, list[str] | None]:
    """Whether the rule is on for this device, and which statuses it covers.

    `None` for the statuses means every status other than the two in
    `NEVER_AUTOMATED`, including ones an administrator adds later.
    """
    assignment = get_allowed_plugins(db, device.device_type_id).get(NETWORK_SCAN_PLUGIN_ID)
    if assignment is None:
        return False, None
    configuration, _source = resolve_plugin_configuration(assignment.configuration or {}, device)
    statuses = configuration.get(AUTO_AVAILABLE_STATUSES)
    return configuration.get(AUTO_AVAILABLE) is True, statuses if isinstance(statuses, list) else None


def apply_auto_available(
    db: Session, device: Device, *, online: bool, trigger: str,
) -> dict | None:
    """Move a device to Available if a scan found it online and the rule says so.

    Returns `{"old": ..., "new": "available"}` when the status changed, else
    None. Writes its own audit entry, attributed to no user, with the same
    `diff` shape as a manual edit so the device's changelog reads the same.
    The caller commits.
    """
    if not online:
        return None
    # A blank status reads as available everywhere else (filters, dashboard).
    current = device.status or TARGET_STATUS
    if current in NEVER_AUTOMATED:
        return None
    enabled, statuses = auto_available_policy(db, device)
    if not enabled or (statuses is not None and current not in statuses):
        return None
    # An installation may have taken `available` off the status options. The
    # rule then has nothing valid to set, and writing it anyway would store a
    # value the schema refuses on the device's next edit.
    status_field = effective_field_map(db, device.device_type_id).get("status")
    if status_field is not None and status_field.options and TARGET_STATUS not in status_field.options:
        return None
    device.status = TARGET_STATUS
    change = {"old": current, "new": TARGET_STATUS}
    detail: dict = {"diff": {"status": change}, "trigger": trigger}
    hook_failures = emit_status_change(db, device, current, TARGET_STATUS, None)
    if hook_failures:
        detail["hook_failures"] = hook_failures
    log_action(db, None, AUDIT_ACTION, "device", device.id, detail)
    return change
