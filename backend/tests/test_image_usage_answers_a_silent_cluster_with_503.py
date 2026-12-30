"""An image's usage and its delete answer 503 or 504 when the cluster goes silent halfway.

Both read the instances first and then which store each project uses. A cluster that stops
answering between the two reads, or a full worker pool, is an outage to retry: never a 500, never
a 400, and never a delete.
"""

import pytest

from app.core.blocking import BlockingPoolFull, BlockingTimeout
from tests.test_image_delete import FP, HOST, _FakeImage, _VM, _client, _service

SILENT = [BlockingTimeout("read", 20.0), BlockingPoolFull("read", 8)]


@pytest.fixture
def silent_store_read(monkeypatch, request):
    from app.routers import images

    real = images.run_blocking

    async def run(fn, *args, label="", **kwargs):
        if "image_stores" in label:
            raise request.param
        return await real(fn, *args, label=label, **kwargs)

    monkeypatch.setattr(images, "run_blocking", run)


@pytest.mark.parametrize("silent_store_read", SILENT, indirect=True, ids=["silent", "busy"])
def test_usage_is_503_when_the_store_read_does_not_finish(silent_store_read):
    client = _client(_service(_FakeImage(), vms=[_VM("web-01")]))

    r = client.get(f"/images/{FP}/usage", params={"host": HOST})

    assert r.status_code == 503, r.text


@pytest.mark.parametrize("silent_store_read", SILENT, indirect=True, ids=["silent", "busy"])
def test_a_delete_is_503_and_deletes_nothing(silent_store_read):
    image = _FakeImage()

    r = _client(_service(image, vms=[_VM("web-01")])).delete(
        f"/images/{FP}", params={"host": HOST, "force": "true"}
    )

    assert r.status_code == 503, r.text
    assert image.deleted is False


def test_usage_is_503_when_the_store_cannot_be_resolved(monkeypatch):
    """The project config read failed on the wire, before any instance was read."""
    import requests

    svc = _service(_FakeImage(), vms=[_VM("web-01")])

    def silent(host, project):
        raise requests.exceptions.ConnectionError("no answer")

    monkeypatch.setattr(svc, "image_store_of", silent)

    r = _client(svc).get(f"/images/{FP}/usage", params={"host": HOST})

    assert r.status_code == 503, r.text
