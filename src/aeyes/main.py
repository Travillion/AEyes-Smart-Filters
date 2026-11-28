import logging

from aeyes.config import AppConfig
from aeyes.logging_config import configure_logging

logger = logging.getLogger(__name__)


def main() -> None:
    """Start the AEyes Smart Filters application."""
    config = AppConfig()
    config.create_directories()
    configure_logging(config.logs_dir)

    logger.info("%s initialized.", config.app_name)
    print(f"{config.app_name} is ready.")


if __name__ == "__main__":
    main()
