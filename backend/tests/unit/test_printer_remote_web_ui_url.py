"""The remote web-interface link is opened by the browser, so it must be a plain http(s) URL."""

import pytest
from pydantic import ValidationError

from backend.app.schemas.printer import PrinterCreate, PrinterUpdate


def _create(url):
    return PrinterCreate(name="K", serial_number="S1", ip_address="10.0.0.5", access_code="x", remote_web_ui_url=url)


@pytest.mark.parametrize("url", ["https://fluidd.example.com", " http://host:8080/ui "])
def test_http_urls_accepted(url):
    assert _create(url).remote_web_ui_url == url.strip()


@pytest.mark.parametrize("url", ["", "   ", None])
def test_blank_means_unset(url):
    assert _create(url).remote_web_ui_url is None


@pytest.mark.parametrize("url", ["javascript:alert(1)", "ftp://host", "https://user:pw@host", "//host", "example.com"])
def test_other_urls_refused(url):
    with pytest.raises(ValidationError):
        _create(url)
    with pytest.raises(ValidationError):
        PrinterUpdate(remote_web_ui_url=url)


def test_update_can_clear():
    assert PrinterUpdate(remote_web_ui_url="").model_dump(exclude_unset=True) == {"remote_web_ui_url": None}
