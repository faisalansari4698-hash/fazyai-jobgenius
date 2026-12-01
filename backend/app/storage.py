import os
import re
import uuid
from pathlib import PurePosixPath

def _client():
    required = ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET"]
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise RuntimeError("Cloudflare R2 is not configured: " + ", ".join(missing))
    try:
        import boto3
        from botocore.config import Config
    except ModuleNotFoundError as exc:
        raise RuntimeError("Cloudflare R2 support requires the optional boto3 package") from exc

    endpoint = f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        region_name="auto",
        config=Config(signature_version="s3v4"),
    )

def _safe_filename(filename: str) -> str:
    name = PurePosixPath(filename.replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name[:140] or "resume"

def create_upload_url(user_id: str, filename: str, content_type: str):
    key = f"resumes/{user_id}/{uuid.uuid4().hex}-{_safe_filename(filename)}"
    try:
        url = _client().generate_presigned_url(
            "put_object",
            Params={
                "Bucket": os.environ["R2_BUCKET"],
                "Key": key,
                "ContentType": content_type,
            },
            ExpiresIn=300,
        )
    except Exception as exc:
        raise RuntimeError("Unable to create resume upload URL") from exc
    return {"object_key": key, "upload_url": url, "expires_in_seconds": 300}

def create_download_url(object_key: str):
    # Production code must verify this object belongs to the authenticated user.
    if not object_key.startswith("resumes/") or ".." in object_key:
        raise ValueError("Invalid resume object key")
    try:
        return _client().generate_presigned_url(
            "get_object",
            Params={"Bucket": os.environ["R2_BUCKET"], "Key": object_key},
            ExpiresIn=300,
        )
    except Exception as exc:
        raise RuntimeError("Unable to create resume download URL") from exc
