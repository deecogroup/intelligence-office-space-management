"""Fixed ids for the fictional seed data, shared by every module's seed.

uuid5 ids keep seeds repeatable and let one module's seed refer to another's rows.
"""

import uuid

NAMESPACE = uuid.UUID("6f1d3c2a-28a0-4c55-9a51-0d7f2b8e2828")
BEBEE_TENANT_ID = uuid.uuid5(NAMESPACE, "tenant:bebee")
OTHER_TENANT_ID = uuid.uuid5(NAMESPACE, "tenant:other")
TENANTS = (BEBEE_TENANT_ID, OTHER_TENANT_ID)


def seed_id(tenant_id: uuid.UUID, key: str) -> uuid.UUID:
    return uuid.uuid5(NAMESPACE, f"{tenant_id}:{key}")
