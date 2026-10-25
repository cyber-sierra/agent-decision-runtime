import asyncio

from app.upload_handler import UploadService


def test_upload_accepted():
    async def scenario():
        service = UploadService()
        response = await service.handle_upload(b"hello world")
        assert response.status == 202
        assert service.status(response.body["upload_id"]) in ("accepted", "processing")

    asyncio.run(scenario())
