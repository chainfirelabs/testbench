import re
from datetime import date, datetime, timezone
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .models.vendor_device import VENDOR_SUPPORT_STATUSES
from .services.permissions import PERMISSION_KEYS

T = TypeVar("T")


# Long enough that a password is not trivially guessable, short enough that it
# does not read as a policy nobody can satisfy. The ceiling is a sanity bound,
# not a security one: bcrypt hashes at most 72 bytes and `core.security` slices
# to that, so characters past it never reach the hash either way.
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128


# A role slug's shape. Which slugs *exist* is a question for the database —
# roles are rows now, and an installation can define its own — so the endpoints
# check that; this only refuses something that could never be one.
ROLE_SLUG_RE = re.compile(r"^[a-z][a-z0-9_-]{0,49}$")


def _validate_role(v: str) -> str:
    if not ROLE_SLUG_RE.fullmatch(v or ""):
        raise ValueError(
            "role must be a slug: lower-case letters, digits, hyphen or "
            "underscore, starting with a letter"
        )
    return v


def _validate_username(v: str) -> str:
    """Trim, then insist something is left.

    A username with a leading space would be a different row from the one the
    admin thinks they made, and login does not trim what is typed into it.
    """
    v = str(v).strip()
    if not v:
        raise ValueError("username must not be blank")
    return v


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


# ---------- Devices ----------

class DeviceBase(BaseModel):
    """The structural envelope every device carries.

    Identity, type, ownership and timestamps are structural and stay here. The
    inventory attributes are installation-defined and live in `data`; the named
    fields below are a flattened projection of that same document, kept so
    existing clients, exports and grid code keep working while everything moves
    onto the envelope.
    """

    unique_id: str
    device_type_id: str | None = None
    status: str = "available"
    location: str | None = None
    make: str | None = None
    model: str | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    architecture: str | None = None
    wan_ip: str | None = None
    lan_ip: str | None = None
    online_status: bool = False
    last_seen_online: datetime | None = None
    last_scanned_at: datetime | None = None
    # Why the device is out, and the day it is due back. Both are written by
    # hand and both are required to check a device out; both are cleared by the
    # API when it is checked back in, alongside checked_out_by/checked_out_at.
    checkout_purpose: str | None = None
    checkout_due: date | None = None
    misc_data: dict = Field(default_factory=dict)
    # The whole installation-defined document. Values here win over the
    # flattened compatibility fields above.
    data: dict = Field(default_factory=dict)


class DeviceCreate(DeviceBase):
    # Unknown keys are the point: an installation defines its own fields, and a
    # client that sends `imei` flattened must not be rejected by a model that
    # was written before that field existed. Everything lands in the document
    # and is checked against the published schema there.
    model_config = ConfigDict(extra="allow")

    # Imports and API clients address a type by its stable key; the UI sends
    # the id. Both are accepted, and both resolve to the same row.
    device_type: str | None = None


class DeviceUpdate(BaseModel):
    model_config = ConfigDict(extra="allow")

    device_type: str | None = None
    data: dict | None = None
    unique_id: str | None = None
    device_type_id: str | None = None
    status: str | None = None
    location: str | None = None
    make: str | None = None
    model: str | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    architecture: str | None = None
    wan_ip: str | None = None
    lan_ip: str | None = None
    online_status: bool | None = None
    last_seen_online: datetime | None = None
    checkout_purpose: str | None = None
    checkout_due: date | None = None
    misc_data: dict | None = None
    # Absent leaves the device's link overrides alone; an object replaces them
    # all. See services/device_schema.normalize_link_overrides for the shape.
    link_overrides: dict | None = None


class DeviceOut(DeviceBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    link_overrides: dict = {}
    device_type_key: str | None = None
    device_type_label: str | None = None
    checked_out_by: str | None = None
    checked_out_by_username: str | None = None
    checked_out_at: date | None = None
    created_at: datetime
    updated_at: datetime | None = None


class DeviceOverdueOut(DeviceOut):
    """A device past its return date, with how far past.

    `days_overdue` is derived at read time from the same `today()` the sweep
    uses, so the number in the list and the number in the notification agree.
    """

    days_overdue: int


class DeviceDetail(DeviceOut):
    verified_tests: list["TestOut"] = []
    all_tests: list["TestOut"] = []


class DeviceTypeBase(BaseModel):
    key: str
    label: str
    description: str | None = None
    enabled: bool = True
    position: int = 0


class DeviceTypeCreate(DeviceTypeBase):
    pass


class DeviceTypeUpdate(BaseModel):
    label: str | None = None
    description: str | None = None
    enabled: bool | None = None
    position: int | None = None


class DeviceTypeOut(DeviceTypeBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    device_count: int = 0
    # Which side owns the row. The GUI marks a YAML-owned type read-only rather
    # than letting somebody edit something a reconciler will revert.
    configuration_source: str = "gui"
    field_count: int = 0
    required_field_keys: list[str] = Field(default_factory=list)
    plugin_ids: list[str] = Field(default_factory=list)


# ---------- Software ----------

class SoftwareBundleComponentIn(BaseModel):
    id: str | None = None
    name: str | None = None
    version: str | None = None
    required: bool = True
    position: int = 0


class SoftwareBundleComponentOut(BaseModel):
    id: str
    name: str
    version: str = ""
    required: bool = True
    position: int = 0


class SoftwareBase(BaseModel):
    name: str
    # Never None: the (name, version) unique constraint cannot see NULLs.
    # An unversioned software carries an empty string.
    version: str = ""
    misc_data: dict = Field(default_factory=dict)

    @field_validator("version", mode="before")
    def _blank_version(cls, v):
        return "" if v is None else v


class SoftwareCreate(SoftwareBase):
    bundle_components: list[SoftwareBundleComponentIn] | None = None


class SoftwareUpdate(BaseModel):
    @field_validator("version", mode="before")
    def _blank_version(cls, v):
        return "" if v is None else v

    # A rename moves every version of the software: rows sharing a name are one
    # software, and renaming a single row would split it in two.
    name: str | None = None
    version: str | None = None
    misc_data: dict | None = None
    bundle_components: list[SoftwareBundleComponentIn] | None = None


class SoftwareOut(SoftwareBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    vendor_device_count: int = 0
    # How many versions share this row's name, and whether this is the newest.
    version_count: int = 1
    is_latest: bool = True
    bundle_components: list[SoftwareBundleComponentOut] = Field(default_factory=list)
    bundle_parent_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None


class SoftwareSearchOut(SoftwareOut):
    matching_components: list[SoftwareBundleComponentOut] = Field(default_factory=list)


class TestedComponentSummary(BaseModel):
    test_id: str
    name: str
    version: str
    software_name: str
    software_version: str
    outcome: str


class DeviceSearchOut(DeviceOut):
    tested_components: list[TestedComponentSummary] = Field(default_factory=list)


class SoftwareVersionCreate(BaseModel):
    """Add a version to an existing software, starting from another version."""

    version: str
    # The version to copy vendor devices from. Defaults to the one being
    # branched from; set copy_vendor_devices=False to start empty.
    copy_vendor_devices: bool = True
    misc_data: dict | None = None


class SoftwareTestedDeviceOut(BaseModel):
    """A device this software has actually been tested against (from tests)."""

    device: DeviceOut
    test_count: int
    last_test_at: datetime | None = None
    outcomes: dict = Field(default_factory=dict)  # e.g. {"pass": 3, "fail": 1}
    component: SoftwareBundleComponentOut | None = None


class SoftwareTestedDevicesOut(BaseModel):
    software_id: str
    devices: list[SoftwareTestedDeviceOut]
    # Server-paged, so the window has to say how big the whole list is. The
    # grid reading this uses an infinite row model, which only stops asking for
    # the next block once it has been told where the end is — without `total`
    # it pages on past the data forever.
    total: int = 0
    page: int = 1
    page_size: int = 100


class DeviceRelatedCountsOut(BaseModel):
    """Independent totals shown on a device detail's related-data tabs."""

    vendor_claims: int
    tests: int
    changelog: int = 0


class ChangelogChange(BaseModel):
    """One field a changelog entry reports as having changed."""

    field: str
    # The device type's own label for the field, resolved when the entry is
    # read — so a renamed field reads by its current name rather than by
    # whatever it was called on the day it changed.
    label: str
    old: Any = None
    new: Any = None


class ChangelogEntry(BaseModel):
    """One thing that happened to one device.

    A projection of an audit row, not the row: `detail` and `ip_address` are
    the auditor's view and are filled in only for an admin (see
    services/changelog.py for why the rest is built from a whitelist).
    """

    id: int
    timestamp: datetime
    username: str
    action: str
    summary: str
    changes: list[ChangelogChange] = []
    ip_address: str | None = None
    detail: dict | None = None


class DeviceCompatibleSoftwareOut(BaseModel):
    """One software version the vendor claims runs on a given device."""

    software: SoftwareOut
    # The best status among the matching claims: a "supported" row outranks a
    # "partial" one describing the same device.
    support_status: str
    # Device fields the claims actually pinned down, e.g. ["make", "model"].
    # A short list means a broad claim ("any Cisco"), not a weak one.
    matched_on: list[str] = Field(default_factory=list)
    vendor_devices: list["VendorDeviceOut"] = Field(default_factory=list)
    # The claim fields this software version lists, in its order: the
    # Schema → Vendor Claims layout with the version's own "Customize fields"
    # override applied. The device page draws the claims with these columns.
    fields: list[dict] = Field(default_factory=list)


class DeviceCompatibilityOut(BaseModel):
    device_id: str
    items: list[DeviceCompatibleSoftwareOut]


# ---------- Vendor devices ----------
# Hardware a vendor claims their software works against. Not inventory: these never
# reference a row in `devices`.

def _validate_support_status(v: str | None) -> str | None:
    if v is not None and v not in VENDOR_SUPPORT_STATUSES:
        raise ValueError(f"support_status must be one of {VENDOR_SUPPORT_STATUSES}")
    return v


class VendorComponentSupportIn(BaseModel):
    component_id: str | None = None
    component_name: str | None = None
    component_version: str | None = None
    support_status: str

    @field_validator("support_status")
    @classmethod
    def _check_support_status(cls, value):
        return _validate_support_status(value)


class VendorComponentSupportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    component_id: str
    component_name: str
    component_version: str
    support_status: str


class VendorComponentMatchOut(VendorComponentSupportOut):
    inherited: bool


class VendorDeviceBase(BaseModel):
    make: str | None = None
    model: str | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    architecture: str | None = None
    support_status: str = "supported"
    source: str | None = None
    notes: str | None = None
    misc_data: dict = Field(default_factory=dict)
    component_support: list[VendorComponentSupportIn] = Field(default_factory=list)


class VendorDeviceCreate(VendorDeviceBase):
    @field_validator("support_status")
    def _check_support_status(cls, v):
        return _validate_support_status(v)


class VendorDeviceUpdate(BaseModel):
    @field_validator("support_status")
    def _check_support_status(cls, v):
        return _validate_support_status(v)

    make: str | None = None
    model: str | None = None
    firmware_version: str | None = None
    hardware_version: str | None = None
    architecture: str | None = None
    support_status: str | None = None
    source: str | None = None
    notes: str | None = None
    misc_data: dict | None = None
    component_support: list[VendorComponentSupportIn] | None = None


class VendorDeviceOut(VendorDeviceBase):
    inventory_match_count: int | None = None
    # The first few matching devices' unique IDs, for the list column; the
    # count says how many more there are.
    inventory_devices: list[str] = Field(default_factory=list)
    model_config = ConfigDict(from_attributes=True)

    id: str
    software_id: str
    component_support: list[VendorComponentSupportOut] = Field(default_factory=list)
    matching_components: list[VendorComponentMatchOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime | None = None


class VendorDeviceCatalogCreate(VendorDeviceCreate):
    """A claim created from the catalogue, which has no software of its own.

    On a software version's own page the software is the page. Here it is not,
    so the row has to name the version it is a claim by — and it is required,
    because a vendor device that belongs to no version is not a claim about
    anything. The version is matched exactly; blank means the unversioned row.
    """

    software_name: str
    software_version: str = ""


class VendorDeviceCatalogOut(VendorDeviceOut):
    """A vendor claim seen from outside the software version that holds it.

    A vendor device is scoped to one software version, so on that version's own
    page the software is the page and does not need saying. Searching the whole
    catalog inverts that: the answer to "who claims to support a Cisco ISR?" is
    a list of software, and a row that cannot say which one is not an answer.
    """

    # Filled in by the endpoint from the joined software row rather than read
    # off the vendor device: reading it through the relationship would be one
    # query per row, on the page where there are most rows.
    software_name: str = ""
    software_version: str = ""
    software_is_latest: bool = True


# ---------- Tests ----------

class TestCreate(BaseModel):
    software_id: str
    component_id: str | None = None
    component_name: str | None = None
    component_version: str | None = None
    device_id: str
    # The software build the run exercised. Left unset, the API snapshots the
    # software's current version rather than leaving the run unattributed.
    software_version: str | None = None
    outcome: str
    tag: str = "adhoc"
    misc_data: dict = Field(default_factory=dict)
    notes: str | None = None
    run_at: date | None = None
    # The test run (pipeline execution) this test belongs to, if any.
    test_run_id: str | None = None


class TestImportRow(BaseModel):
    """One row of an imported test file.

    Import files are filled in by hand from a template, so a row may name its
    software and device instead of quoting their UUIDs. Exactly one of each pair
    has to be present; the API resolves the names before creating the row.
    """

    id: str | None = None
    software_id: str | None = None
    software_name: str | None = None
    device_id: str | None = None
    device_unique_id: str | None = None
    software_version: str | None = None
    component_id: str | None = None
    component_name: str | None = None
    component_version: str | None = None
    outcome: str
    tag: str = "adhoc"
    misc_data: dict = Field(default_factory=dict)
    notes: str | None = None
    run_at: date | None = None

    @field_validator("run_at", mode="before")
    @classmethod
    def _import_run_at(cls, value):
        """Accept spreadsheet-friendly DD/MM/YY as well as ISO dates."""
        if isinstance(value, str) and "/" in value:
            try:
                return datetime.strptime(value.strip(), "%d/%m/%y").date()
            except ValueError as exc:
                raise ValueError("run_at must be YYYY-MM-DD or DD/MM/YY") from exc
        return value


class TestUpdate(BaseModel):
    component_id: str | None = None
    # Sent as null, takes the test out of its run.
    test_run_id: str | None = None
    software_version: str | None = None
    outcome: str | None = None
    tag: str | None = None
    misc_data: dict | None = None
    notes: str | None = None
    run_at: date | None = None


class TestOut(BaseModel):
    artifact_count: int = 0
    output_filename: str | None = None
    output_size_bytes: int | None = None
    model_config = ConfigDict(from_attributes=True)

    id: str
    software_id: str
    software_name: str | None = None
    software_version: str | None = None
    component_id: str | None = None
    component_name: str | None = None
    component_version: str | None = None
    device_id: str
    device_unique_id: str | None = None
    device_make: str | None = None
    device_model: str | None = None
    outcome: str
    tag: str
    misc_data: dict
    notes: str | None = None
    run_at: date | None = None
    created_at: datetime
    updated_at: datetime | None = None
    created_by_username: str | None = None
    test_run_id: str | None = None
    test_run_name: str | None = None
    test_run_artifact_count: int = 0


# ---------- Test runs ----------

def _web_url(value: str | None) -> str | None:
    """A run's link is shown as a link, so only web addresses are accepted."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not value.lower().startswith(("http://", "https://")):
        raise ValueError("url must start with http:// or https://")
    return value


def _utc(value: datetime | None) -> datetime | None:
    """Stored without a zone, so a time given with one is converted to UTC first
    rather than having its offset silently dropped."""
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc)
    return value


class TestRunCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    external_id: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=2048)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    notes: str | None = None

    _url = field_validator("url")(classmethod(lambda cls, value: _web_url(value)))
    _times = field_validator("started_at", "finished_at")(classmethod(lambda cls, value: _utc(value)))


class TestRunUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    external_id: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=2048)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    notes: str | None = None

    _url = field_validator("url")(classmethod(lambda cls, value: _web_url(value)))
    _times = field_validator("started_at", "finished_at")(classmethod(lambda cls, value: _utc(value)))


class TestRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    external_id: str | None = None
    url: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    notes: str | None = None
    test_count: int = 0
    pass_count: int = 0
    fail_count: int = 0
    warn_count: int = 0
    artifact_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None
    created_by_username: str | None = None


# ---------- Notifications ----------

class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    title: str
    body: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    created_at: datetime
    read_at: datetime | None = None


class UnreadCountOut(BaseModel):
    unread: int


# ---------- Saved filters ----------

class SavedFilterBase(BaseModel):
    name: str
    entity: str
    # The screen shape this view was built for. Views are listed and defaulted
    # per platform, so a phone never opens a desktop's fourteen-column view.
    platform: str = "desktop"
    # AG Grid state: filters are a dict, sort/column state are lists
    filter_state: dict | list = Field(default_factory=dict)
    sort_state: dict | list = Field(default_factory=list)
    column_state: dict | list = Field(default_factory=list)
    page_size: int = Field(default=100, ge=1, le=500)
    quick_filter: str | None = None
    is_default: bool = False


class SavedFilterCreate(SavedFilterBase):
    pass


class SavedFilterUpdate(BaseModel):
    name: str | None = None
    platform: str | None = None
    filter_state: dict | list | None = None
    sort_state: dict | list | None = None
    column_state: dict | list | None = None
    page_size: int | None = Field(default=None, ge=1, le=500)
    quick_filter: str | None = None
    is_default: bool | None = None


class SavedFilterOut(SavedFilterBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    created_at: datetime
    updated_at: datetime | None = None


# ---------- Audit ----------

class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    timestamp: datetime
    username: str
    action: str
    entity_type: str | None = None
    entity_id: str | None = None
    detail: dict
    ip_address: str | None = None


# ---------- Users ----------

class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str | None = None
    auth_provider: str
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None = None
    # True while the user's most recent login is still within the token TTL
    # (stateless JWTs: a login is "current" until its tokens expire).
    is_online: bool = False
    # What the role grants, resolved at read time. Sent with the signed-in
    # user's own record so the UI can hide what the API would refuse, rather
    # than guessing from the role's name — which stops being a reliable guess
    # the moment an installation defines a role of its own.
    permissions: list[str] = Field(default_factory=list)


class UserCreate(BaseModel):
    """A local account, made by an admin on the Users page.

    SSO users never come through here — Authentik provisions those on first
    login — so `auth_provider` is not a field: anything created this way is
    local by definition.
    """

    username: str = Field(min_length=1, max_length=150)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)
    role: str = "readonly"
    email: str | None = None

    @field_validator("username")
    def _clean_username(cls, v):
        return _validate_username(v)

    @field_validator("role")
    def _check_role(cls, v):
        return _validate_role(v)


class UserUpdate(BaseModel):
    is_active: bool | None = None
    email: str | None = None
    # Only meaningful for a local account. An SSO user's role is re-resolved
    # from their Authentik groups on every login, so a value written here would
    # be overwritten at their next sign-in; the endpoint rejects it outright
    # rather than accepting an edit that silently will not stick.
    role: str | None = None

    @field_validator("role")
    def _check_role(cls, v):
        return v if v is None else _validate_role(v)


# ---------- Roles ----------

class PermissionOut(BaseModel):
    """One thing a role can grant, as the role editor lists it."""

    key: str
    label: str
    description: str
    group: str


class RoleBase(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = None
    permissions: list[str] = Field(default_factory=list)

    @field_validator("permissions")
    @classmethod
    def _known_permissions(cls, v: list[str]) -> list[str]:
        unknown = sorted(set(v or []) - set(PERMISSION_KEYS))
        if unknown:
            raise ValueError(f"unknown permissions: {', '.join(unknown)}")
        return list(v or [])


class RoleCreate(RoleBase):
    slug: str

    @field_validator("slug")
    def _check_slug(cls, v):
        return _validate_role(v)


class RoleUpdate(BaseModel):
    """Everything about a role except its slug.

    The slug is what users and API keys carry, so renaming one would silently
    strip the role from everybody holding it. A role that needs a different
    slug is a new role.
    """

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = None
    permissions: list[str] | None = None

    @field_validator("permissions")
    @classmethod
    def _known_permissions(cls, v):
        return None if v is None else RoleBase._known_permissions(v)


class RoleOut(RoleBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    slug: str
    is_builtin: bool
    # How many accounts hold it, so deleting one says what it would affect.
    user_count: int = 0
    created_at: datetime
    updated_at: datetime | None = None


class PasswordReset(BaseModel):
    """An admin setting another local account's password.

    Deliberately does not ask for the admin's own password: they already hold an
    admin session, which is the thing being trusted here.
    """

    password: str = Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH)


# ---------- API keys ----------

class ApiKeyCreate(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    # Defaults to the least privilege that exists. A key that can only read is
    # the right default for the thing most keys are for (scripts, the MCP
    # server); anything more has to be asked for deliberately.
    role: str = "readonly"
    # None means "does not expire". Capped at ten years so a typo cannot mint
    # something that outlives the deployment.
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)

    @field_validator("role")
    @classmethod
    def _role_known(cls, v: str) -> str:
        # Shape only. Whether the role exists, and whether this user may put it
        # on a key, are both decided in `api/auth.py` against the role table.
        return _validate_role(v)

    @field_validator("label")
    @classmethod
    def _label_stripped(cls, v: str) -> str:
        label = v.strip()
        if not label:
            raise ValueError("label must not be blank")
        return label


class ApiKeyOut(BaseModel):
    """A key as listed. Never carries the secret — it does not exist any more."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    label: str
    prefix: str
    role: str
    created_at: datetime
    expires_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None
    # Computed rather than stored: "expired" is a function of the clock, and a
    # row that quietly went stale should not need a write to say so.
    is_active: bool = True


class ApiKeyCreated(BaseModel):
    """The create response, and the only time the plaintext is ever returned."""

    key: ApiKeyOut
    plaintext: str


# ---------- Auth ----------

class LoginIn(BaseModel):
    username: str
    password: str


class LoginOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# ---------- Scan ----------

class DeviceScanProbe(BaseModel):
    """One address the scan tried, and what answered there."""

    role: str  # "wan" | "lan"
    ip: str
    online: bool
    services: list[str] = Field(default_factory=list)  # e.g. ["icmp", "ssh"]


class DeviceScanResult(BaseModel):
    device: DeviceOut
    online: bool
    checks: dict = Field(default_factory=dict)  # {ip: {icmp: bool, http: bool, ...}}
    # Per-address outcome. Empty means the device had no address to probe,
    # which is not the same as offline.
    probes: list[DeviceScanProbe] = Field(default_factory=list)
    error: str | None = None
    # Set when this scan found the device online and its type's Network
    # Scan settings moved it to Available: {"old": "missing", "new": "available"}.
    status_change: dict | None = None


class DeviceScanState(BaseModel):
    """A device's online state, and nothing else.

    What the fleet view needs to paint its online dots while a large scan is
    in flight, without pulling every column of every device every couple of
    seconds — and without a poll overwriting cells the user is part-way
    through editing.
    """

    model_config = ConfigDict(from_attributes=True)

    id: str
    online_status: bool = False
    last_seen_online: datetime | None = None
    last_scanned_at: datetime | None = None


class ScanStatusOut(BaseModel):
    running: bool
    scanned: int = 0
    total: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    interval_minutes: int = 0


class DeviceInfoConfigOut(BaseModel):
    enabled: bool
    required_fields: list[str] = Field(default_factory=list)
    url_field: str


class DeviceInfoLaunchOut(BaseModel):
    container_id: str


# ---------- Global search ----------

class SearchResults(BaseModel):
    devices: list[DeviceSearchOut]
    software: list[SoftwareSearchOut]
    tests: list[TestOut]
    vendor_devices: list["VendorDeviceCatalogOut"] = Field(default_factory=list)
    # Totals ignoring the per-group limit, so the UI can say "showing 50 of 132".
    devices_total: int = 0
    software_total: int = 0
    tests_total: int = 0
    vendor_devices_total: int = 0


# ---------- Suggestions ----------

class SuggestionsOut(BaseModel):
    """Values a free-text field already holds, commonest first."""

    values: list[str]


# ---------- Bulk / import ----------

class BulkIds(BaseModel):
    """The body of a multi-select delete. Typed rather than a bare dict so a
    malformed payload is a 422 instead of an iteration over a string's
    characters."""

    ids: list[str] = Field(default_factory=list)


class BulkPayload(BaseModel):
    upserts: list[dict] = Field(default_factory=list)
    delete_ids: list[str] = Field(default_factory=list)


class ImportResult(BaseModel):
    created: int
    updated: int
    errors: list[dict]


DeviceDetail.model_rebuild()


class TestArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    test_id: str
    filename: str
    content_type: str
    size_bytes: int
    created_at: datetime


class TestRunArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    test_run_id: str
    filename: str
    content_type: str
    size_bytes: int
    created_at: datetime
