import pytest

from scout.fetch import Fetcher
from scout.fixtures import build, serve


@pytest.fixture(scope="session")
def fx():
    return build()


@pytest.fixture()
def site(fx):
    with serve(fx) as s:
        yield s


@pytest.fixture()
def fetcher():
    return Fetcher(allow_private=True, min_delay=0.0)   # loopback fixture only
