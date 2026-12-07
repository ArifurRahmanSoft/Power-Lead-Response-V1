from dataclasses import dataclass


@dataclass(frozen=True)
class MenuDefinition:
    key: str
    label: str
    actions: tuple[str, ...]
    permission_keys: tuple[str, ...] | None = None

    def resolved_permission_keys(self) -> tuple[str, ...]:
        if self.permission_keys is not None:
            return self.permission_keys
        return tuple(f"{self.key}.{action}" for action in self.actions)


MENU_CATALOG: tuple[MenuDefinition, ...] = (
    MenuDefinition("overview", "Overview", ("view",)),
    MenuDefinition(
        "leads",
        "Leads",
        ("view", "create", "update", "delete", "export", "import", "assign", "status"),
    ),
    MenuDefinition(
        "all_leads",
        "All Leads",
        ("view",),
        ("leads.view",),
    ),
    # Follow-ups reuse the established Lead permissions. This registers a
    # navigation/menu surface without creating a parallel authorization model.
    MenuDefinition(
        "follow_ups",
        "Follow-ups",
        ("view", "create", "update", "assign"),
        ("leads.view", "leads.update", "leads.update", "leads.assign"),
    ),
    # Booking menu actions are the established Lead view/update/assign domain.
    MenuDefinition(
        "bookings",
        "Bookings",
        ("view", "create", "update", "assign"),
        ("leads.view", "leads.update", "leads.update", "leads.assign"),
    ),
    MenuDefinition("customers", "Customers", ("view", "create", "update", "convert")),
    # Clinic navigation label backed by the canonical Customer permission model.
    MenuDefinition(
        "patients",
        "Patients",
        ("view", "create", "update", "convert"),
        (
            "customers.view",
            "customers.create",
            "customers.update",
            "customers.convert",
        ),
    ),
    MenuDefinition(
        "workflows",
        "Workflows",
        ("view", "create", "update", "delete", "activate", "approve"),
    ),
    MenuDefinition("audits", "Audits", ("view", "create", "update", "delete", "export")),
    MenuDefinition(
        "templates",
        "Templates",
        ("view", "create", "update", "delete", "approve"),
    ),
    MenuDefinition("mail", "Mail", ("view", "manage", "test", "send", "cancel")),
    MenuDefinition("mail.templates", "Mail Templates", ("view", "manage", "approve")),
    MenuDefinition(
        "mail.receiver_accounts",
        "Receiver Accounts",
        ("view", "manage"),
        ("mail.receivers.view", "mail.receivers.manage"),
    ),
    MenuDefinition(
        "messages.receive_mail",
        "Receive Mail",
        ("view", "reply", "sync"),
        ("mail.inbox.view", "mail.inbox.reply", "mail.inbox.sync"),
    ),
    MenuDefinition("messages", "Messages", ("view", "send")),
    MenuDefinition("services", "Services", ("view", "create", "update", "delete")),
    MenuDefinition("reports", "Reports", ("view", "export")),
    MenuDefinition(
        "settings.roles",
        "Role Setup",
        ("view", "create", "update", "delete"),
    ),
    MenuDefinition(
        "settings.users",
        "User Setup",
        ("view", "create", "update", "delete", "reset_password"),
    ),
    MenuDefinition(
        "settings.menu_permissions",
        "Menu Permission",
        ("view", "update"),
    ),
    MenuDefinition(
        "settings.integrations",
        "Integration Settings",
        ("view", "update"),
    ),
)

MENU_PERMISSION_KEYS = frozenset(
    permission_key
    for menu in MENU_CATALOG
    for permission_key in menu.resolved_permission_keys()
)
PRIVILEGED_MANAGEMENT_KEYS = frozenset(
    key for key in MENU_PERMISSION_KEYS if key.startswith("settings.")
)
OWNER_REQUIRED_MANAGEMENT_KEYS = frozenset(
    key
    for key in MENU_PERMISSION_KEYS
    if key.startswith("settings.roles.")
    or key.startswith("settings.users.")
    or key.startswith("settings.menu_permissions.")
)
