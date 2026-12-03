from alembic import context

from deeco.core.config import Settings
from deeco.core.database import Base, build_engine
from deeco.modules.billing import models as billing_models  # noqa: F401
from deeco.modules.channels import models as channels_models  # noqa: F401
from deeco.modules.directory import models as directory_models  # noqa: F401
from deeco.modules.offices import models as offices_models  # noqa: F401
from deeco.modules.parking import models as parking_models  # noqa: F401
from deeco.modules.platform import models as platform_models  # noqa: F401
from deeco.modules.users import models as user_models  # noqa: F401
from deeco.modules.workspaces import models as workspace_models  # noqa: F401

config = context.config
database_url = config.attributes.get("database_url") or Settings().database_url
target_metadata = Base.metadata

if context.is_offline_mode():
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = build_engine(database_url)
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection, target_metadata=target_metadata, compare_type=True
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
