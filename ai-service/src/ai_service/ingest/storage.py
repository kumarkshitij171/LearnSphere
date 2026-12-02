from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from aiobotocore.config import AioConfig
from aiobotocore.session import get_session

from ai_service.config import Settings

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client

LOCALSTACK_CREDENTIAL = "test"


@asynccontextmanager
async def s3_client(settings: Settings) -> AsyncIterator["S3Client"]:
    """S3 like the other services: LocalStack when LOCAL_STACK_DATA_SOURCE is true, else real AWS."""
    local = settings.local_stack_data_source
    async with get_session().create_client(
        "s3",
        region_name=settings.aws_region,
        endpoint_url=settings.localstack_endpoint if local else None,
        aws_access_key_id=LOCALSTACK_CREDENTIAL if local else None,
        aws_secret_access_key=LOCALSTACK_CREDENTIAL if local else None,
        config=AioConfig(s3={"addressing_style": "path"}) if local else None,
    ) as client:
        yield client
