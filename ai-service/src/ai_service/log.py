import logging

_QUIET = ("aiokafka", "httpx", "httpcore", "botocore", "aiobotocore", "faster_whisper", "urllib3")


def setup_logging(level: str) -> None:
    logging.basicConfig(level=level.upper(), format="%(asctime)s %(levelname)-5s %(name)s: %(message)s")
    for name in _QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)
