from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock
from xmlrpc.client import ProtocolError

import aiohttp
import pytest
import requests
from babelfish import Country  # type: ignore[import-untyped]

from subliminal.exceptions import ServiceUnavailable
from subliminal.utils import (
    NameResolver,
    clip,
    creation_date,
    decorate_imdb_id,
    ensure_list,
    ensure_str,
    get_age,
    get_extend_and_ignore_union,
    handle_async_exception,
    handle_exception,
    matches_extended_title,
    merge_extend_and_ignore_unions,
    modification_date,
    parse_sed_expression,
    safely_guessit,
    sanitize,
    sanitize_id,
    sanitize_release_group,
    split_esc,
    trim_pattern,
    unescape_delimiter,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

# Core test
pytestmark = pytest.mark.core


@pytest.fixture
def docstring() -> str:
    """Generate a docstring with arguments."""
    return """Some class or function.

        This object has only one purpose: parsing.

        :param :class:`~babelfish.language.Language` language: the language of the subtitles.
        :param str keyword: the query term.
        :param (int | None) season: the season number.
        :param episode: the episode number.
        :type episode: int
        :param (int | None) year: the video year and
            on another line.
        :return: something
        """


def test_safely_guessit_with_valid_string() -> None:
    result = safely_guessit('The.Big.Bang.Theory.S01E01.720p.BluRay.x264')
    assert isinstance(result, dict)
    assert result.get('title') == 'The Big Bang Theory'
    assert result.get('season') == 1
    assert result.get('episode') == 1
    assert result.get('type') == 'episode'


def test_safely_guessit_with_options() -> None:
    result = safely_guessit('The.Matrix.1999.1080p', {'type': 'movie'})
    assert isinstance(result, dict)
    assert result.get('title') == 'The Matrix'
    assert result.get('year') == 1999
    assert result.get('type') == 'movie'


def test_safely_guessit_country() -> None:
    result = safely_guessit('Shameless.US.S08E01.720p.HDTV.x264')

    assert result['country'] == Country('US')
    assert isinstance(result['country'], Country)


def test_safely_guessit_several_countries(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('subliminal.utils.guessit', lambda *_: {'country': [Country('US'), Country('GB')]})

    assert safely_guessit('name')['country'] == Country('US')


def test_safely_guessit_with_none() -> None:
    result = safely_guessit(None)
    assert result == {}


def test_safely_guessit_with_empty_string() -> None:
    result = safely_guessit('')
    assert result == {}


def test_safely_guessit_with_error() -> None:
    """Regression test for https://github.com/subliminal-org/subliminal/issues/1351"""
    result = safely_guessit(
        'ed2k://|file|ehad%20mishelanu.[wnet.co.il].avi|734373888|D26A70D1ECD306AFA3E8B9A55D681E4B|/',
        {'type': 'movie'},
    )
    assert result == {}


def test_safely_guessit_force_formatting() -> None:
    """Regression test for https://github.com/subliminal-org/subliminal/issues/1235"""
    name = 'Adam-12 1968 Season 1 Complete x264 [i_c]/Adam-12 S01E02 Log 141 The Color TV Bandit.mkv'
    result = safely_guessit(name)

    assert 'title' in result
    assert isinstance(result['title'], str)


def test_safely_guessit_formatting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Test that safely_guessit formats outputs correctly (force_int, force_list_str, str)."""

    def mock_guessit(string: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            'title': 'Test Movie',
            'alternative_title': 'Alt Title',
            'season': 1,
            'year': '2020',
            'type': 'episode',
        }

    monkeypatch.setattr('subliminal.utils.guessit', mock_guessit)
    result = safely_guessit('test_string')
    assert result['title'] == 'Test Movie'
    assert result['alternative_title'] == ['Alt Title']
    assert result['season'] == 1
    assert result['year'] == 2020
    assert result['type'] == 'episode'


def test_sanitize() -> None:
    assert sanitize(None) is None
    assert sanitize("Marvel's Agents of S.H.I.E.L.D.") == 'marvels agents of s h i e l d'


def test_sanitize_release_group() -> None:
    assert sanitize_release_group(None) is None
    assert sanitize_release_group(' Lol[x264]') == 'LOL'


def test_sanitize_id() -> None:
    assert sanitize_id(None) is None
    assert sanitize_id('tt0770828') == '770828'

    assert decorate_imdb_id(sanitize_id(None)) is None
    assert decorate_imdb_id(sanitize_id('tt0770828')) == 'tt0770828'

    assert decorate_imdb_id(203) == 'tt0000203'


def test_get_creation_date(tmp_path: Path) -> None:
    NOW = datetime.datetime.now(datetime.UTC)

    content = 'content'
    p = tmp_path / 'test.txt'
    p.write_text(content, encoding='utf-8')

    mdate = datetime.datetime.fromtimestamp(modification_date(p), tz=datetime.UTC)
    cdate = datetime.datetime.fromtimestamp(creation_date(p), tz=datetime.UTC)
    assert abs((cdate - mdate).total_seconds()) < 2
    assert abs((cdate - NOW).total_seconds()) < 2


def test_get_age(monkeypatch: pytest.MonkeyPatch) -> None:
    NOW = datetime.datetime.now(datetime.UTC)

    # mock file age
    def mock_modification_date(filepath: str, **kwargs: Any) -> float:
        return (NOW - datetime.timedelta(weeks=2)).timestamp()

    def mock_creation_date_later(*args: Any) -> float:
        return (NOW - datetime.timedelta(weeks=1)).timestamp()

    def mock_creation_date_sooner(*args: Any) -> float:
        return (NOW - datetime.timedelta(weeks=3)).timestamp()

    monkeypatch.setattr('subliminal.utils.modification_date', mock_modification_date)
    monkeypatch.setattr('subliminal.utils.creation_date', mock_creation_date_later)

    age = get_age(__file__, use_ctime=False, reference_date=NOW)
    assert age == datetime.timedelta(weeks=2)

    c_age = get_age(__file__, use_ctime=True, reference_date=NOW)
    assert c_age == datetime.timedelta(weeks=1)

    not_file_age = get_age('not-a-file.txt', reference_date=NOW)
    assert not_file_age == datetime.timedelta()

    # creation sooner
    monkeypatch.setattr('subliminal.utils.creation_date', mock_creation_date_sooner)

    c_age_2 = get_age(__file__, use_ctime=True, reference_date=NOW)
    assert c_age_2 == datetime.timedelta(weeks=2)


@pytest.mark.parametrize(
    ('actual', 'title', 'alt', 'expected'),
    [
        (None, 'The Big Bang Theory', [], False),
        ('The Big Bang Theory', None, [], False),
        ('the.big.bang.theory', 'The Big Bang Theory', [], True),
        ('the.big.bang.theory', 'Big Bang Theory', None, False),
        ('the.big.bang.theory', 'Big Bang Theory', ['The Big Bang Theory'], True),
        ('the.big.bang.theory', 'Big Bang Theory', ['Not The Big Bang Theory'], False),
        ('the.big.bang.theory', 'The Big', ['Bang Theory'], True),
    ],
)
def test_matches_extended_title(actual: str | None, title: str | None, alt: list[str], expected: bool) -> None:
    ret = matches_extended_title(actual, title, alt)
    assert ret == expected


@pytest.mark.parametrize(
    ('err', 'msg'),
    [
        (requests.Timeout(), 'Request timed out'),
        (ServiceUnavailable(), 'Service unavailable'),
        (ProtocolError('', 0, '', {}), 'Service unavailable'),
        (requests.exceptions.HTTPError(response=requests.Response()), 'HTTP error'),
        (requests.exceptions.SSLError(''), 'SSL error'),
        (ValueError(), 'Unexpected error'),
    ],
)
def test_handle_exception(caplog: pytest.LogCaptureFixture, err: Exception, msg: str) -> None:
    handle_exception(err, '')
    for record in caplog.records:
        assert record.levelname == 'ERROR'
        assert record.message.startswith(msg)


@pytest.mark.parametrize(
    ('error', 'expected'),
    [
        (TimeoutError(), 'Request timed out'),
        (aiohttp.ServerTimeoutError(), 'Request timed out'),
        (aiohttp.ClientResponseError(Mock(), (), status=404), 'HTTP error 404'),
        (aiohttp.ClientResponseError(Mock(), (), status=503), 'HTTP error 503'),
        (aiohttp.ClientConnectionError('no route to host'), 'Connection error'),
    ],
    ids=['timeout', 'server-timeout', 'http-client-error', 'http-server-error', 'connection-error'],
)
def test_handle_async_exception(error: Exception, expected: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.ERROR):
        handle_async_exception(error, 'Provider foo')

    assert expected in caplog.text
    assert 'Provider foo' in caplog.text


def test_ensure_list() -> None:
    ret: list = ensure_list(None)
    assert isinstance(ret, list)
    assert ret == []

    ret = ensure_list('a')
    assert isinstance(ret, list)
    assert set(ret) == {'a'}

    ret = ensure_list(('a', 'b'))
    assert isinstance(ret, list)
    assert set(ret) == {'a', 'b'}

    ret = ensure_list({'a', 'b'})  # type: ignore[arg-type]
    assert isinstance(ret, list)
    assert set(ret) == {'a', 'b'}


def test_ensure_str() -> None:
    ret: str = ensure_str(None)
    assert isinstance(ret, str)
    assert ret == ''

    ret = ensure_str('a')
    assert isinstance(ret, str)
    assert ret == 'a'

    ret = ensure_str(('a', 'b'))
    assert isinstance(ret, str)
    assert ret == 'a b'

    ret = ensure_str(['a', 'b'], sep=' - ')
    assert isinstance(ret, str)
    assert ret == 'a - b'


@pytest.mark.parametrize(
    ('select', 'extend', 'ignore', 'defaults', 'expected'),
    [
        (None, None, None, None, set()),
        (None, None, None, ['a', 'b'], {'a', 'b'}),
        ([], None, None, ['a', 'b'], {'a', 'b'}),
        ([], [], ['a'], ['a', 'b'], {'b'}),
        ([], ['c'], ['a'], ['a', 'b'], {'b', 'c'}),
        (['a'], ['b'], ['c'], ['a', 'b'], {'a', 'b'}),
        (['a', 'b', 'c'], ['c'], ['a'], ['a', 'b'], {'b', 'c'}),
        (['a', 'b'], ['c'], ['c'], ['a', 'b'], {'a', 'b'}),
        ([], ['c'], ['c'], ['a', 'b'], {'a', 'b'}),
        (['ALL'], ['b'], [], ['a', 'b'], {'a', 'b'}),
        (['ALL'], ['c'], [], ['a', 'b'], {'a', 'b', 'c'}),
        (['ALL'], [], ['b'], ['a', 'b'], {'a'}),
        (['c'], ['ALL'], [], ['a', 'b'], {'a', 'b', 'c'}),
        ([], [], ['ALL'], ['a', 'b'], set()),
        (['ALL'], [], ['ALL'], ['a', 'b'], set()),
        (['ALL'], ['ALL'], ['ALL'], ['a', 'b'], set()),
    ],
)
def test_get_extend_and_ignore_union(
    select: list[str] | None,
    extend: list[str] | None,
    ignore: list[str] | None,
    defaults: list[str] | None,
    expected: set[str],
) -> None:
    final = set(get_extend_and_ignore_union(select, extend, ignore, defaults))
    assert final == expected


@pytest.mark.parametrize(
    ('lists', 'default_lists', 'defaults', 'expected'),
    [
        (
            {'select': None, 'extend': None, 'ignore': None},
            {'select': None, 'extend': None, 'ignore': None},
            ['a', 'b'],
            {'a', 'b'},
        ),
        (
            {'select': None, 'extend': None, 'ignore': 'ALL'},
            {'select': None, 'extend': None, 'ignore': None},
            ['a', 'b'],
            set(),
        ),
        (
            {'select': None, 'extend': None, 'ignore': None},
            {'select': None, 'extend': None, 'ignore': 'ALL'},
            ['a', 'b'],
            set(),
        ),
        (
            {'select': ['c'], 'extend': None, 'ignore': None},
            {'select': None, 'extend': None, 'ignore': 'ALL'},
            ['a', 'b'],
            {'c'},
        ),
        (
            {'select': ['c'], 'extend': ['ALL'], 'ignore': None},
            {'select': None, 'extend': None, 'ignore': 'ALL'},
            ['a', 'b'],
            {'a', 'b', 'c'},
        ),
    ],
)
def test_merge_extend_and_ignore_unions(
    lists: dict,
    default_lists: dict,
    defaults: list[str],
    expected: set[str],
) -> None:
    final = set(merge_extend_and_ignore_unions(lists, default_lists, defaults))  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
    assert final == expected


@pytest.mark.parametrize(
    ('value', 'minimum', 'maximum', 'expected'),
    [
        (1, None, None, 1),
        (1, 0, 2, 1),
        (1, 2, 0, 2),
        (1, -1, 0, 0),
        (1, 2, 4, 2),
    ],
)
def test_clip(value: float, minimum: float | None, maximum: float | None, expected: float) -> None:
    out = clip(value, minimum, maximum)
    assert out == expected


@pytest.mark.parametrize(
    ('string', 'patterns', 'sep', 'expected'),
    [
        ('en', 'hi', '.', ('en', '')),
        ('[hi].en', '[hi]', '.', ('en', '[hi]')),
        ('fra.sdh', ('sdh',), '.', ('fra', 'sdh')),
        ('ukr-UA-cyrl.[fo]', ('[fo]',), '.', ('ukr-UA-cyrl', '[fo]')),
        ('fo.hi', ('fo',), '.', ('hi', 'fo')),
        ('fo.hi', ('hi',), '.', ('fo', 'hi')),
        ('mkv.it', ('hi', 'cc', 'sdh'), '.', ('mkv.it', '')),
    ],
)
def test_trim_pattern(string: str, patterns: str | Sequence[str], sep: str, expected: tuple[str, str]) -> None:
    res = trim_pattern(string, patterns, sep=sep)
    assert res == expected


def test_unescape_delimiter() -> None:
    string = r'unescape_\/delim'
    delim = '/'
    out = unescape_delimiter(string, delim)

    expected = 'unescape_/delim'
    assert out == expected


@pytest.mark.parametrize(
    ('string', 'delimiter', 'expected'),
    [
        ('a/b/', '/', ['a', 'b', '']),
        ('a/b', '/', ['a', 'b']),
        (r'a\/b/c/', '/', ['a/b', 'c', '']),  # escaped delimiter is not split on
        (r'a/b\//c', '/', ['a', 'b/', 'c']),  # escaped delimiter
        (r'a\1/b/', '/', [r'a\1', 'b', '']),  # escaped non-delimiter is kept
        ('a/b\\', '/', ['a', 'b']),  # trailing backslash
        ('', '/', ['']),
    ],
)
def test_split_esc(string: str, delimiter: str, expected: list[str]) -> None:
    assert list(split_esc(string, delimiter)) == expected


@pytest.mark.parametrize(
    ('expr', 'expected'),
    [
        ('s/a/b/', ('a', 'b', '')),
        ('s/a/b/gi', ('a', 'b', 'gi')),
        (r's/a\/b/c/', ('a/b', 'c', '')),  # escaped delimiter inside pattern, unescaped
        ('s|a|b|', ('a', 'b', '')),  # alternative delimiter
        (r's/.*S(\d+)E(\d+).*/S\1E\2/', (r'.*S(\d+)E(\d+).*', r'S\1E\2', '')),
        ('s/a/b', None),  # missing closing delimiter
        ('s/a/b/c/d', None),  # too many segments
        ('show.s01.e01.mkv', None),  # plain name with several dots
        ('s.w.a.t.2017.s01e01.mkv', None),  # plain name starting with 's' and a non-alphanumeric character
        ('My Show S01E01.mkv', None),  # plain name
        ('sea/b/c', None),  # delimiter is alphanumeric
        ('', None),
    ],
)
def test_parse_sed_expression(expr: str, expected: tuple[str, str, str] | None) -> None:
    assert parse_sed_expression(expr) == expected


def test_name_resolver_static() -> None:
    resolver = NameResolver.from_name('My Show S01E01.mkv')
    assert resolver.mode == 'static'
    # same name returned for every file
    assert resolver('whatever.mkv') == 'My Show S01E01.mkv'
    assert resolver('other.mkv') == 'My Show S01E01.mkv'


def test_name_resolver_none() -> None:
    resolver = NameResolver.from_name(None)
    assert resolver('whatever.mkv') is None


def test_name_resolver_sed() -> None:
    resolver = NameResolver.from_name(r's/.*YP-1R-([0-9]+)x([0-9]+).*/My Little Pony S\1E\2.mkv/')
    assert resolver.mode == 'sed'
    assert resolver('/path/to/YP-1R-01x05-720p.mkv') == 'My Little Pony S01E05.mkv'
    # non-matching file falls back to filepath
    assert resolver('unrelated.mkv') == 'unrelated.mkv'


def test_name_resolver_sed_matches_full_path() -> None:
    # the substitution is applied to the whole path, so it can match parent directories
    resolver = NameResolver.from_name(r's#.*Season ([0-9]+)/Episode ([0-9]+).*#My Show S\1E\2.mkv#')
    assert resolver('/videos/My Show/Season 02/Episode 05.mkv') == 'My Show S02E05.mkv'
    assert resolver('Episode 05.mkv') == 'Episode 05.mkv'


def test_name_resolver_sed_flags() -> None:
    # without g, only the first occurrence is replaced
    assert NameResolver.from_name('s/a/X/')('aaa.mkv') == 'Xaa.mkv'
    # g replaces all occurrences
    assert NameResolver.from_name('s/a/X/g')('aaa.mkv') == 'XXX.mkv'
    # i is case-insensitive
    assert NameResolver.from_name('s/a/X/gi')('AaA.mkv') == 'XXX.mkv'


def test_name_resolver_sed_ampersand_is_literal() -> None:
    # unlike sed, & is a literal character (not the whole match)
    assert NameResolver.from_name('s/[0-9]+/[&]/')('ep12.mkv') == 'ep[&].mkv'
    # \& is not unescaped, it is passed as-is to re.sub which keeps it verbatim
    assert NameResolver.from_name(r's/[0-9]+/\&/')('ep12.mkv') == r'ep\&.mkv'
    # so a real-world title with & needs no escaping
    resolver = NameResolver.from_name(r's/.*_-_([0-9]+)_.*/Panty & Stocking S01E\1.mkv/')
    assert resolver('Garterbelt_-_07_xyz.mkv') == 'Panty & Stocking S01E07.mkv'
    # non-matching file falls back to filepath
    assert resolver('Garterbelt.mkv') == 'Garterbelt.mkv'


def test_name_resolver_bad_group_reference() -> None:
    # the pattern compiles, but the replacement references a missing group: the
    # substitution fails at call time and the file is left untouched
    resolver = NameResolver.from_name(r's/(a)/X\2Y/')
    assert resolver.mode == 'sed'
    assert resolver('aaa.mkv') == 'aaa.mkv'


def test_name_resolver_invalid_sed_flag() -> None:
    with pytest.raises(ValueError, match='Unsupported flag'):
        NameResolver.from_name('s/a/b/x')


def test_name_resolver_invalid_regex() -> None:
    with pytest.raises(ValueError, match='Invalid regular expression'):
        NameResolver.from_name('s/(/x/')


def test_name_resolver_multiple_sed() -> None:
    resolver = NameResolver.from_name(
        [
            r's#.*path/to/(.*)#My Little Pony/\1#',
            r's/(.*)YP-1R-([0-9]+)x([0-9]+).*/\1My Little Pony S\2E\3.mkv/',
        ],
    )
    assert resolver.mode == 'sed'

    # only one match
    assert resolver('/path/to/s01e05.mkv') == 'My Little Pony/s01e05.mkv'
    assert resolver('YP-1R-01x05-720p.mkv') == 'My Little Pony S01E05.mkv'
    # all matches
    assert resolver('/path/to/YP-1R-01x05-720p.mkv') == 'My Little Pony/My Little Pony S01E05.mkv'
    # non-matching file falls back to filepath
    assert resolver('unrelated.mkv') == 'unrelated.mkv'


def test_name_resolver_multiple_invalid_mixedin() -> None:
    # Static mixed-in with sed
    with pytest.raises(ValueError, match='A static name was found mixed-in'):
        NameResolver.from_name(
            [
                r's#path/to/#My Little Pony/#',
                'My Show S01E01.mkv',
            ],
        )

    # Several static names
    with pytest.raises(ValueError, match='A static name was found mixed-in'):
        NameResolver.from_name(
            [
                'My Show S01E01.mkv',
                'Other Show S02E04.mkv',
            ],
        )
