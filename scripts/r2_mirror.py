"""Publish verified plugin ZIPs to an optional Cloudflare R2 bucket."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from plugin_market import MarketError, MarketMirror, Package, fetch_bytes


@dataclass(frozen=True)
class R2Config:
    account_id: str
    bucket: str
    public_url: str
    access_key_id: str = field(repr=False)
    secret_key: str = field(repr=False)

    @classmethod
    def from_env(cls) -> R2Config | None:
        names = ("ACCOUNT_ID", "BUCKET", "PUBLIC_URL", "ACCESS_KEY_ID", "SECRET_ACCESS_KEY")
        values = [os.environ.get(f"MARKET_R2_{name}", "").strip() for name in names]
        if not any(values):
            return None
        if not all(values):
            raise MarketError("R2 镜像配置不完整，请将账户、桶、公网地址和凭证配齐。")
        account_id, bucket, public_url, access_key_id, secret_key = values
        if not re.fullmatch(r"[a-fA-F0-9]{32}", account_id):
            raise MarketError("R2 账户 ID 格式无效。")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise MarketError("R2 桶名格式无效。")
        if not re.fullmatch(r"https://[A-Za-z0-9.-]+/?", public_url) or not urllib.parse.urlsplit(public_url).hostname:
            raise MarketError("R2 公网地址必须是 HTTPS 域名，不能附带路径、查询或凭证。")
        return cls(account_id, bucket, public_url.rstrip("/"), access_key_id, secret_key)

    def for_package(self, package: Package) -> MarketMirror:
        plugin = package.manifest
        key = f"plugins/{plugin['id']}/{plugin['versionCode']}/{package.sha256}.zip"
        url = f"{self.public_url}/{key}"
        return MarketMirror(url, lambda: self.upload_and_verify(key, url, package))

    def upload_and_verify(self, key: str, url: str, package: Package) -> None:
        payload = package.payload
        if payload is None or len(payload) != package.size or hashlib.sha256(payload).hexdigest() != package.sha256:
            raise MarketError("没有通过校验的插件 ZIP 可供镜像。")

        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "plugin.zip"
            bundle.write_bytes(payload)
            self.put_object(key, bundle)

        try:
            mirrored = fetch_bytes(url, package.size)
        except MarketError:
            raise MarketError("无法从 R2 公网地址读取插件 ZIP，市场索引未更新。") from None
        if len(mirrored) != package.size or hashlib.sha256(mirrored).hexdigest() != package.sha256:
            raise MarketError("R2 公网 ZIP 的大小或 SHA-256 不匹配，市场索引未更新。")

    def put_object(self, key: str, bundle: Path) -> None:
        env = {
            name: value for name, value in os.environ.items()
            if not name.startswith(("AWS_", "MARKET_")) and name not in ("GH_TOKEN", "GITHUB_TOKEN", "FEEDBACK_ADMIN_TOKEN")
        }
        env.update({
            "AWS_ACCESS_KEY_ID": self.access_key_id,
            "AWS_SECRET_ACCESS_KEY": self.secret_key,
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_EC2_METADATA_DISABLED": "true",
            "AWS_REQUEST_CHECKSUM_CALCULATION": "when_required",
            "AWS_RETRY_MODE": "standard",
            "AWS_MAX_ATTEMPTS": "2",
        })
        command = [
            "aws", "--endpoint-url", f"https://{self.account_id}.r2.cloudflarestorage.com",
            "--region", "auto", "--no-cli-pager", "s3api", "put-object",
            "--bucket", self.bucket, "--key", key, "--body", str(bundle),
            "--content-type", "application/zip", "--cache-control", "public,max-age=31536000,immutable",
            "--if-none-match", "*",
        ]
        try:
            result = subprocess.run(command, env=env, capture_output=True, timeout=90)
        except (OSError, subprocess.TimeoutExpired):
            raise MarketError("运行 R2 上传失败，请检查 AWS CLI 和网络，市场索引未更新。") from None
        if result.returncode and b"(PreconditionFailed)" not in result.stderr and b"(412)" not in result.stderr:
            raise MarketError("R2 拒绝上传，请检查桶和凭证权限，市场索引未更新。")
