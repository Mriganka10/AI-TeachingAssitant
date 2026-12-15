import hashlib
import shutil
from pathlib import Path

from app.core.config import settings


def safe_part(value: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "-" for c in value).strip("-") or "item"


def safe_filename(value: str, max_length: int = 48) -> str:
    """Keep internal object keys short while preserving the user-facing artifact filename."""
    cleaned = safe_part(value)
    if len(cleaned) <= max_length:
        return cleaned
    suffix = Path(cleaned).suffix[:10]
    stem = Path(cleaned).stem
    digest = hashlib.sha256(cleaned.encode()).hexdigest()[:8]
    available = max(8, max_length - len(suffix) - len(digest) - 1)
    return f"{stem[:available]}-{digest}{suffix}"


class StorageService:
    def save(self, source: Path, *, tenant_id: str, category: str, object_id: str) -> str:
        filename = safe_filename(source.name)
        key = (
            f"{settings.s3_prefix.strip('/')}/tenants/{safe_part(tenant_id)}/"
            f"{safe_part(category)}/{safe_part(object_id)}/{filename}"
        )
        if settings.storage_provider.lower() == "s3":
            if not settings.s3_bucket:
                raise RuntimeError("S3_BUCKET is required when STORAGE_PROVIDER=s3.")
            import boto3

            extra = {"ServerSideEncryption": "AES256"}
            if settings.s3_kms_key_id:
                extra = {
                    "ServerSideEncryption": "aws:kms",
                    "SSEKMSKeyId": settings.s3_kms_key_id,
                }
            boto3.client("s3", region_name=settings.aws_region).upload_file(
                str(source), settings.s3_bucket, key, ExtraArgs=extra
            )
            return f"s3://{settings.s3_bucket}/{key}"
        destination = settings.data_dir / key
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        return str(destination.resolve())

    def delete(self, uri: str) -> None:
        """Remove a stored file (used when a user deletes something or their account)."""
        if not uri or uri == "pending":
            return
        if uri.startswith("s3://"):
            bucket, key = uri[5:].split("/", 1)
            import boto3

            boto3.client("s3", region_name=settings.aws_region).delete_object(Bucket=bucket, Key=key)
            return
        path = Path(uri)
        try:
            if path.resolve().is_relative_to(settings.data_dir.resolve()):
                path.unlink(missing_ok=True)
        except OSError:
            pass

    def materialize(self, uri: str) -> Path:
        if not uri.startswith("s3://"):
            return Path(uri)
        bucket, key = uri[5:].split("/", 1)
        destination = settings.data_dir / "downloads" / safe_part(Path(key).name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        import boto3

        boto3.client("s3", region_name=settings.aws_region).download_file(
            bucket, key, str(destination)
        )
        return destination


def checksum(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


storage = StorageService()
