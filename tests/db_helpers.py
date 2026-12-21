from argparse import Namespace

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Connection


def migrate(
    connection: Connection,
    revision: str = "head",
    *options: str,
    downgrade: bool = False,
) -> None:
    config = Config("alembic.ini", cmd_opts=Namespace(x=["test", *options]))
    config.attributes["connection"] = connection
    if downgrade:
        command.downgrade(config, revision)
    else:
        command.upgrade(config, revision)
