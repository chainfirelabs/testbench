"""Validate and resolve plugin settings at configuration boundaries."""

from typing import Any


DEVICE_INFO_DISCOVERY_ROLES = {
    "discovery_hardware", "discovery_firmware",
    "discovery_lan_mac", "discovery_wan_mac",
}


def validate_plugin_configuration(plugin_id: str, configuration: dict) -> None:
    if not isinstance(configuration, dict):
        raise ValueError("Plugin configuration must be an object")
    rules = configuration.get("_rules", [])
    overrides = configuration.get("_device_overrides", {})
    if not isinstance(rules, list) or not isinstance(overrides, dict):
        raise ValueError("Plugin rules and device overrides must be collections")
    for rule in rules:
        if not isinstance(rule, dict) or not isinstance(rule.get("field_key"), str):
            raise ValueError("Each plugin rule must name a field")
        if rule.get("operator", "equals") not in {"equals", "contains", "starts_with"}:
            raise ValueError("Plugin rule operator must be equals, contains, or starts_with")
        if not isinstance(rule.get("configuration", {}), dict):
            raise ValueError("Each plugin rule configuration must be an object")
        if any(str(key).startswith("_") for key in rule.get("configuration", {})):
            raise ValueError("Plugin rules cannot contain nested rules or device overrides")
        validate_plugin_configuration(plugin_id, rule.get("configuration", {}))
    for override in overrides.values():
        if not isinstance(override, dict):
            raise ValueError("Each device override must be an object")
        if any(str(key).startswith("_") for key in override):
            raise ValueError("Device overrides cannot contain rules or other device overrides")
        validate_plugin_configuration(plugin_id, override)
    port_keys = {
        "device-reboot": ("ssh_port",),
        "device-info-agent": ("http_port", "https_port", "ssh_port"),
    }.get(plugin_id, ())
    for key in port_keys:
        port = configuration.get(key)
        if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
            raise ValueError(f"{key.replace('_', ' ').title()} must be an integer from 1 to 65535 or null to inherit")
    if plugin_id in {"device-reboot", "device-info-agent"}:
        for key in ("ai_profile_id", "ai_model", "ai_repeat_model"):
            value = configuration.get(key)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"{key.replace('_', ' ').title()} must be a nonempty string or null to inherit")
    if plugin_id == "device-info-agent":
        if configuration.get("method") not in (None, "browser", "ssh", "auto"):
            raise ValueError("Device Info method must be browser, ssh, auto, or null to inherit")
        if configuration.get("ssh_host_key_policy") not in (None, "accept-new", "strict"):
            raise ValueError("SSH host key policy must be accept-new, strict, or null to inherit")
        for key in ("ssh_connect_timeout", "ssh_command_timeout"):
            value = configuration.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 300):
                raise ValueError(f"{key.replace('_', ' ').title()} must be an integer from 1 to 300 or null to inherit")
        commands = configuration.get("ssh_commands")
        if commands is not None:
            if not isinstance(commands, list) or not commands:
                raise ValueError("SSH commands must be a nonempty list or null to inherit")
            for item in commands:
                if not isinstance(item, dict) or not isinstance(item.get("command"), str) or not item["command"].strip():
                    raise ValueError("Each SSH command must be an object with a nonempty command")
                if len(item["command"]) > 2000 or "\n" in item["command"] or "\r" in item["command"]:
                    raise ValueError("SSH commands must be single-line strings no longer than 2000 characters")
                yields = item.get("yields")
                if not isinstance(yields, list) or not yields or not all(isinstance(role, str) for role in yields):
                    raise ValueError("Each SSH command must declare one or more yielded discovery roles")
                unknown = sorted(set(yields) - DEVICE_INFO_DISCOVERY_ROLES)
                if unknown:
                    raise ValueError("Unknown SSH command discovery roles: " + ", ".join(unknown))
        roles = configuration.get("discovery_roles")
        if roles is not None:
            if not isinstance(roles, list) or not roles or not all(isinstance(role, str) for role in roles):
                raise ValueError("Discovery roles must be a nonempty list or null to inherit")
            unknown = sorted(set(roles) - DEVICE_INFO_DISCOVERY_ROLES)
            if unknown:
                raise ValueError("Unknown discovery roles: " + ", ".join(unknown))
            if len(roles) != len(set(roles)):
                raise ValueError("Discovery roles cannot contain duplicates")
        addendum = configuration.get("prompt_addendum")
        if addendum is not None and (
            not isinstance(addendum, str) or not addendum.strip() or len(addendum) > 8000
        ):
            raise ValueError("Prompt addendum must be 1 to 8000 characters or null to inherit")
    if plugin_id == "network-scan":
        _validate_network_scan(configuration)
    if plugin_id != "device-reboot":
        return
    if configuration.get("method") not in (None, "ssh", "ai"):
        raise ValueError("Reboot method must be ssh, ai, or null to inherit")
    command = configuration.get("ssh_command")
    if command is not None and (not isinstance(command, str) or not command.strip()):
        raise ValueError("Reboot SSH command must not be empty; use null to inherit")


# Statuses the "when online" rule never moves; see services/status_automation.py.
# Duplicated rather than imported: that module imports this one.
_NEVER_AUTOMATED_STATUSES = {"available", "checked_out"}


def _validate_network_scan(configuration: dict) -> None:
    enabled = configuration.get("auto_available")
    if enabled is not None and not isinstance(enabled, bool):
        raise ValueError("Set to Available when online must be true, false, or null to inherit")
    statuses = configuration.get("auto_available_statuses")
    if statuses is None:
        return
    if not isinstance(statuses, list) or not all(isinstance(item, str) and item.strip() for item in statuses):
        raise ValueError("Statuses set to Available must be a list of status values, or null for all")
    if len(statuses) != len(set(statuses)):
        raise ValueError("Statuses set to Available cannot contain duplicates")
    excluded = sorted(_NEVER_AUTOMATED_STATUSES & set(statuses))
    if excluded:
        raise ValueError(
            "Statuses set to Available cannot include " + " or ".join(excluded)
            + ": available is already the target, and a checkout is ended only by its holder or an admin"
        )


def _merge(base: dict, override: dict) -> dict:
    """Apply explicit values while null continues to mean inherit."""
    return {**base, **{key: value for key, value in override.items()
                     if not key.startswith("_") and value is not None}}


def resolve_plugin_configuration(configuration: dict, device: Any) -> tuple[dict, str]:
    """Resolve type, first matching ordered rule, then device configuration."""
    base = {key: value for key, value in (configuration or {}).items() if not key.startswith("_")}
    resolved = base
    source = "device type" if any(value is not None for value in base.values()) else "global"
    document = getattr(device, "data", None) or getattr(device, "_data", {}) or {}
    for rule in (configuration or {}).get("_rules", []):
        actual = document.get(rule.get("field_key"))
        expected = rule.get("value")
        left = str(actual or "")
        right = str(expected or "")
        if not rule.get("case_sensitive", False):
            left, right = left.casefold(), right.casefold()
        operator = rule.get("operator", "equals")
        matches = (left == right if operator == "equals" else
                   right in left if operator == "contains" else left.startswith(right))
        if matches:
            resolved = _merge(resolved, rule.get("configuration", {}))
            source = f"rule:{rule.get('id') or rule.get('field_key')}"
            break
    direct = (configuration or {}).get("_device_overrides", {}).get(device.id)
    if direct:
        resolved = _merge(resolved, direct)
        source = "device"
    return resolved, source
