from logging.config import fileConfig

from alembic import context

from app import (
    admin_commerce_models,  # noqa: F401
<<<<<<< HEAD
    ecom_canvas_models,  # noqa: F401
=======
    ecom_ref_models,  # noqa: F401
>>>>>>> feat/ecom-e4-reference
    ecom_video_models,  # noqa: F401
    gen_models,  # noqa: F401
    models,  # noqa: F401
    video_assistance_models,  # noqa: F401
    video_avatar_polish_models,  # noqa: F401
    video_cover_models,  # noqa: F401
    video_editing_models,  # noqa: F401
    video_editing_task_models,  # noqa: F401
    video_generation_models,  # noqa: F401
    video_persona_models,  # noqa: F401
    video_studio_models,  # noqa: F401
    video_voice_models,  # noqa: F401
    video_work_models,  # noqa: F401
    video_writing_models,  # noqa: F401
)
from app.config import Settings
from app.database import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = Settings()
config.set_main_option("sqlalchemy.url", settings.database_url)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import engine_from_config, pool

    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
