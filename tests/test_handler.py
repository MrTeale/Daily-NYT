"""Handler tests: exercise the NYT fetch/fallback behaviour and the S3 cache with
mocked HTTP and a fake S3 client.

No poppler is needed on the test host — render_jpeg is mocked."""
from unittest import mock
import requests
import pytest
from botocore.exceptions import ClientError

import handler

XML_403 = b'<?xml version="1.0" encoding="UTF-8"?><Error><Code>AccessDenied</Code><Message>Access Denied</Message></Error>'
FAKE_PDF = b'%PDF-1.5\n%fake\n'
FAKE_JPEG = b'\xff\xd8JPEGDATA'


def mk(status, body, ctype, content_length=True):
    r = requests.Response()
    r.status_code = status
    r._content = body
    r.headers['Content-Type'] = ctype
    if content_length:
        r.headers['Content-Length'] = str(len(body))
    return r


def router(table):
    calls = []
    def _get(url, timeout=None, **kw):
        assert timeout == handler.REQUEST_TIMEOUT
        calls.append(url)
        for frag, resp in table.items():
            if frag in url:
                return resp() if callable(resp) else resp
        raise AssertionError(f'unexpected url {url}')
    _get.calls = calls
    return _get


def dates(get):
    return [u.split('/images/')[1][:10] for u in get.calls]


@pytest.fixture(autouse=True)
def fixed_now(monkeypatch):
    from datetime import datetime
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 8, 21, 0, 30, tzinfo=tz)   # 00:30 ET: today's scan not yet published
    monkeypatch.setattr(handler, 'datetime', FakeDT)


@pytest.fixture
def render(monkeypatch):
    m = mock.Mock(return_value=FAKE_JPEG)
    monkeypatch.setattr(handler, 'render_jpeg', m)
    return m


BUCKET = 'test-bucket'


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.puts = 0

    def _get(self, Bucket, Key):
        assert Bucket == BUCKET
        if Key not in self.objects:
            raise ClientError({'Error': {'Code': '404', 'Message': 'Not Found'}}, 'HeadObject')
        return self.objects[Key]

    def head_object(self, Bucket, Key):
        return {'Metadata': self._get(Bucket, Key)['Metadata']}

    def put_object(self, Bucket, Key, **kwargs):
        assert Bucket == BUCKET
        self.puts += 1
        self.objects[Key] = kwargs


@pytest.fixture
def fake_s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(handler, 's3', fake)
    monkeypatch.setattr(handler, 'CACHE_BUCKET', BUCKET)
    return fake


def seed(fake_s3, date, body=b'\xff\xd8CACHED'):
    fake_s3.objects[handler.CACHE_KEY] = {'Body': body, 'Metadata': {handler.DATE_META: date}}


def stored_date(fake_s3):
    return fake_s3.objects[handler.CACHE_KEY]['Metadata'][handler.DATE_META]


# --- fetching the scan --------------------------------------------------------

def test_403_today_falls_back_to_yesterday(monkeypatch, render, fake_s3):
    get = router({'2026/08/21': mk(403, XML_403, 'application/xml'),
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    handler.refresh({}, None)
    assert dates(get) == ['2026/08/21', '2026/08/20']
    render.assert_called_once_with(FAKE_PDF)          # poppler only ever sees a real PDF
    assert stored_date(fake_s3) == '2026-08-20'


def test_404_is_also_handled(monkeypatch, render, fake_s3):
    get = router({'2026/08/21': mk(404, b'not found', 'text/html'),
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    handler.refresh({}, None)
    assert stored_date(fake_s3) == '2026-08-20'


def test_200_with_non_pdf_body_is_skipped(monkeypatch, render, fake_s3):
    get = router({'2026/08/21': mk(200, b'<html>edge error page</html>', 'text/html'),
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    handler.refresh({}, None)
    render.assert_called_once_with(FAKE_PDF)
    assert stored_date(fake_s3) == '2026-08-20'


def test_truncated_download_is_skipped(monkeypatch, render, fake_s3):
    short = mk(200, FAKE_PDF[:8], 'application/pdf', content_length=False)
    short.headers['Content-Length'] = '3239833'
    get = router({'2026/08/21': short,
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    handler.refresh({}, None)
    assert stored_date(fake_s3) == '2026-08-20'


def test_all_days_unavailable_raises_and_caches_nothing(monkeypatch, render, fake_s3):
    get = router({'2026/08/': mk(403, XML_403, 'application/xml')})
    monkeypatch.setattr(handler.requests, 'get', get)
    with pytest.raises(handler.ScanNotAvailable):
        handler.refresh({}, None)
    render.assert_not_called()
    assert len(get.calls) == handler.MAX_LOOKBACK_DAYS + 1
    assert fake_s3.puts == 0


def test_network_timeout_falls_back(monkeypatch, render, fake_s3):
    def boom():
        raise requests.ConnectTimeout('boom')
    get = router({'2026/08/21': boom,
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    handler.refresh({}, None)
    assert dates(get) == ['2026/08/21', '2026/08/20']
    assert stored_date(fake_s3) == '2026-08-20'


def test_fetch_budget_stops_looping(monkeypatch, render, fake_s3):
    get = router({'2026/08/': mk(403, XML_403, 'application/xml')})
    monkeypatch.setattr(handler.requests, 'get', get)
    clock = iter([0.0, 0.0, 0.5, 0.5, 100.0])   # deadline calc, attempt0 check, fetch start, attempt1 check, fetch start...
    monkeypatch.setattr(handler.time, 'monotonic', lambda: next(clock, 100.0))
    with pytest.raises(handler.ScanNotAvailable):
        handler.refresh({}, None)
    assert len(get.calls) < handler.MAX_LOOKBACK_DAYS + 1


def test_conversion_failure_raises_and_caches_nothing(monkeypatch, fake_s3):
    get = router({'2026/08/21': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)
    from pdf2image.exceptions import PDFPageCountError
    monkeypatch.setattr(handler, 'render_jpeg', mock.Mock(side_effect=PDFPageCountError('Unable to get page count.')))
    with pytest.raises(PDFPageCountError):
        handler.refresh({}, None)
    assert fake_s3.puts == 0


# --- caching ------------------------------------------------------------------

def test_refresh_caches_todays_scan(monkeypatch, render, fake_s3):
    get = router({'2026/08/21': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)

    assert handler.refresh({}, None) == {'updated': True, 'date': '2026-08-21'}

    stored = fake_s3.objects[handler.CACHE_KEY]
    assert stored['Body'] == FAKE_JPEG
    assert stored['ContentType'] == 'image/jpeg'
    assert stored['CacheControl'] == handler.CACHE_CONTROL
    assert stored['Metadata'] == {handler.DATE_META: '2026-08-21'}


def test_refresh_is_a_noop_once_today_is_cached(monkeypatch, render, fake_s3):
    seed(fake_s3, '2026-08-21')
    get = router({})                                   # any NYT request would fail the test
    monkeypatch.setattr(handler.requests, 'get', get)

    assert handler.refresh({}, None) == {'updated': False, 'date': '2026-08-21'}
    assert get.calls == []
    render.assert_not_called()
    assert fake_s3.puts == 0


def test_refresh_before_publication_keeps_yesterday_without_redownloading(monkeypatch, render, fake_s3):
    seed(fake_s3, '2026-08-20')
    get = router({'2026/08/21': mk(403, XML_403, 'application/xml')})
    monkeypatch.setattr(handler.requests, 'get', get)

    assert handler.refresh({}, None) == {'updated': False, 'date': '2026-08-20'}
    assert dates(get) == ['2026/08/21']                # only checked for today's scan
    render.assert_not_called()
    assert fake_s3.puts == 0


def test_refresh_replaces_yesterday_once_today_is_published(monkeypatch, render, fake_s3):
    seed(fake_s3, '2026-08-20')
    get = router({'2026/08/21': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)

    assert handler.refresh({}, None) == {'updated': True, 'date': '2026-08-21'}
    assert fake_s3.objects[handler.CACHE_KEY]['Metadata'] == {handler.DATE_META: '2026-08-21'}


def test_refresh_with_empty_cache_falls_back_to_yesterday(monkeypatch, render, fake_s3):
    get = router({'2026/08/21': mk(403, XML_403, 'application/xml'),
                  '2026/08/20': mk(200, FAKE_PDF, 'application/pdf')})
    monkeypatch.setattr(handler.requests, 'get', get)

    assert handler.refresh({}, None) == {'updated': True, 'date': '2026-08-20'}


def test_refresh_raises_and_keeps_cache_when_nothing_is_available(monkeypatch, render, fake_s3):
    seed(fake_s3, '2026-08-10')                        # older than the lookback window
    get = router({'2026/08/': mk(403, XML_403, 'application/xml')})
    monkeypatch.setattr(handler.requests, 'get', get)

    with pytest.raises(handler.ScanNotAvailable):
        handler.refresh({}, None)
    assert fake_s3.objects[handler.CACHE_KEY]['Metadata'] == {handler.DATE_META: '2026-08-10'}
