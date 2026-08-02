import hashlib
import zipfile
from io import BytesIO

import httpx

from mem_zotero.webdav import ZoteroWebDAV


def test_upload_writes_zotero_zip_and_property_metadata():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(201)

    content = b"%PDF-webdav"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    store = ZoteroWebDAV(
        "https://dav.example/files/william", "user", "password", client=client)

    store.upload("ATT123", content, "paper.pdf", mtime=1234567890000)

    assert [r.url.path for r in requests] == [
        "/files/william/zotero/ATT123.zip",
        "/files/william/zotero/ATT123.prop",
    ]
    assert all(r.method == "PUT" for r in requests)
    assert requests[0].headers["Content-Type"] == "application/zip"
    with zipfile.ZipFile(BytesIO(requests[0].content)) as archive:
        assert archive.namelist() == ["paper.pdf"]
        assert archive.read("paper.pdf") == content
    md5 = hashlib.md5(content, usedforsecurity=False).hexdigest()
    assert requests[1].content == (
        f'<properties version="1"><mtime>1234567890000</mtime>'
        f"<hash>{md5}</hash></properties>"
    ).encode()


def test_url_already_ending_in_zotero_is_not_duplicated():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        return httpx.Response(204)

    store = ZoteroWebDAV(
        "https://dav.example/root/zotero/", "u", "p",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    store.upload("KEY", b"pdf", "paper.pdf", mtime=1)
    assert paths == ["/root/zotero/KEY.zip", "/root/zotero/KEY.prop"]


def test_digest_auth_can_be_selected_without_putting_credentials_in_url():
    store = ZoteroWebDAV(
        "https://dav.example/root", "u", "p", auth="digest",
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(204))),
    )
    assert isinstance(store._client.auth, httpx.DigestAuth)
    assert store.root_url == "https://dav.example/root/zotero"


def test_read_and_delete_are_scoped_to_one_attachment_key():
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, content=request.url.path.encode())
        return httpx.Response(204)

    store = ZoteroWebDAV(
        "https://dav.example/root", "u", "p",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert store.read("RUNKEY") == (
        b"/root/zotero/RUNKEY.zip", b"/root/zotero/RUNKEY.prop")
    store.delete("RUNKEY")
    assert requests == [
        ("GET", "/root/zotero/RUNKEY.zip"),
        ("GET", "/root/zotero/RUNKEY.prop"),
        ("DELETE", "/root/zotero/RUNKEY.zip"),
        ("DELETE", "/root/zotero/RUNKEY.prop"),
    ]


def test_delete_accepts_already_missing_objects():
    store = ZoteroWebDAV(
        "https://dav.example/root", "u", "p",
        client=httpx.Client(
            transport=httpx.MockTransport(lambda request: httpx.Response(404))),
    )
    store.delete("MISSING")


def test_exists_checks_both_objects_without_downloading_them():
    def handler(request):
        assert request.method == "HEAD"
        status = 200 if request.url.path.endswith(".prop") else 404
        return httpx.Response(status)

    store = ZoteroWebDAV(
        "https://dav.example/root", "u", "p",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert store.exists("KEY")
