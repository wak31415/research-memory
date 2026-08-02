"""Gated live Zotero-WebDAV round trip with exact per-run cleanup."""

import os
import secrets
import time
import zipfile
from io import BytesIO

import pytest

from mem_zotero.webdav import ZoteroWebDAV

_REQUIRED = (
    "ZOTERO_WEBDAV_URL",
    "ZOTERO_WEBDAV_USERNAME",
    "ZOTERO_WEBDAV_PASSWORD",
)

pytestmark = pytest.mark.skipif(
    not all(os.environ.get(name) for name in _REQUIRED),
    reason="Zotero WebDAV environment variables not set; live test skipped",
)


def test_live_webdav_upload_read_delete_round_trip():
    # Zotero item keys are eight uppercase alphanumeric characters. This key
    # is random and used only for the two objects deleted in finally.
    content = b"%PDF-1.4\n% disposable mem-zotero WebDAV connection test\n"
    with ZoteroWebDAV(
        os.environ["ZOTERO_WEBDAV_URL"],
        os.environ["ZOTERO_WEBDAV_USERNAME"],
        os.environ["ZOTERO_WEBDAV_PASSWORD"],
        auth=os.environ.get("ZOTERO_WEBDAV_AUTH", "basic"),
    ) as store:
        for _ in range(10):
            attachment_key = "".join(
                secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789") for _ in range(8))
            if not store.exists(attachment_key):
                break
        else:
            pytest.fail("could not allocate an unused disposable WebDAV key")
        upload_attempted = False
        try:
            upload_attempted = True
            store.upload(
                attachment_key, content, "connection-test.pdf",
                mtime=time.time_ns() // 1_000_000,
            )
            zipped, properties = store.read(attachment_key)
            with zipfile.ZipFile(BytesIO(zipped)) as archive:
                assert archive.read("connection-test.pdf") == content
            assert b"<properties version=\"1\">" in properties
        finally:
            if upload_attempted:
                store.delete(attachment_key)
                assert not store.exists(attachment_key)
