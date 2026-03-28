"""
Upload API — REST endpoints for post creation.

Routes:
  POST /api/v1/upload          — Pre-signed URL flow (preferred)
  POST /api/v1/upload/direct   — Server-side upload (fallback)
  GET  /api/v1/upload/status/:post_id — Check processing status

This runs on the UPLOAD server fleet (separate from browse fleet).
"""

from dataclasses import dataclass
from typing import Optional


@dataclass
class APIResponse:
    status_code: int
    body: dict


class UploadAPI:
    """
    Upload API handler.

    In production, this would be a FastAPI/Flask app.
    Shown as a class for interview clarity.
    """

    def __init__(self, upload_service):
        self.upload_service = upload_service

    async def create_post(self, request_body: dict, user_id: int) -> APIResponse:
        """
        POST /api/v1/upload

        Request body:
        {
            "caption": "My photo",
            "tags": ["sunset", "beach"],
            "location": "San Francisco",
            "media_type": "image"
        }

        Response (202 Accepted):
        {
            "post_id": "uuid",
            "upload_url": "https://s3.../presigned",
            "status": "accepted"
        }

        Client then:
        1. PUTs image bytes to upload_url
        2. Polls GET /upload/status/{post_id} until status=active
        """
        from ...services.upload.upload_service import UploadRequest
        from ...models.post import MediaType

        req = UploadRequest(
            user_id=user_id,
            image_data=b"",  # Pre-signed flow: no image data in this request
            caption=request_body.get("caption"),
            tags=request_body.get("tags", []),
            location=request_body.get("location"),
            media_type=MediaType(request_body.get("media_type", "image")),
        )

        result = await self.upload_service.handle_upload(req)

        if result.status == "rejected":
            return APIResponse(status_code=429, body={
                "error": result.message,
            })

        return APIResponse(status_code=202, body={
            "post_id": result.post_id,
            "upload_url": result.upload_url,
            "status": result.status,
            "message": result.message,
        })

    async def get_upload_status(self, post_id: str) -> APIResponse:
        """
        GET /api/v1/upload/status/:post_id

        Response:
        {
            "post_id": "uuid",
            "status": "pending|processing|active|flagged"
        }
        """
        # Query post status from DB
        # In production, also check cache first
        return APIResponse(status_code=200, body={
            "post_id": post_id,
            "status": "active",  # Placeholder
        })
