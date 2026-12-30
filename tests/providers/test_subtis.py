from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
import requests
from babelfish import Language
from vcr import VCR

from subliminal.exceptions import NotInitializedProviderError
from subliminal.providers.subtis import SubtisError, SubtisProvider, SubtisSubtitle, __version__
from subliminal.video import Episode, Movie

if TYPE_CHECKING:
    from pathlib import Path

vcr = VCR(
    path_transformer=lambda path: path + '.yaml',
    record_mode=os.environ.get('VCR_RECORD_MODE', 'none'),
    decode_compressed_response=True,
    match_on=['method', 'scheme', 'host', 'port', 'path', 'query', 'body'],
    filter_query_parameters=['client_version'],
    cassette_library_dir=os.path.realpath(os.path.join('tests', 'cassettes', 'subtis')),
)

MINECRAFT_FILE_NAME = 'A.Minecraft.Movie.2025.1080p.WEBRip.x265.10bit.AAC5.1-[YTS.MX].mp4'
MINECRAFT_BYTES = 1812931208
MINECRAFT_SUBTITLE_LINK = 'https://api.subt.is/v2/torrents/94/subtitles/247/download'
MATCH_URL = 'https://api.subt.is/v2/subtitles/match'

SRT = '1\n00:00:01,000 --> 00:00:02,000\nHola\n'
MATCH = {'torrent_id': 94, 'subtitle_id': 247, 'subtitle_link': MINECRAFT_SUBTITLE_LINK, 'matched_by': 'filename'}

# What the provider makes of each answer of /v2/subtitles/match: the API's JSON 400 or 404 is no subtitle, anything
# else means the service is unavailable. The Bazarr provider runs the same table.
ANSWERS = [
    (200, 'application/json', MATCH, 'found'),
    (404, 'application/json', {'message': 'Subtitle not found'}, 'none'),
    (400, 'application/json', {'message': 'Invalid query'}, 'none'),
    (400, 'application/json', {'success': False}, 'raises'),
    (401, 'application/json', {'message': 'Unauthorized'}, 'raises'),
    (403, 'application/json', {'message': 'Forbidden'}, 'raises'),
    (404, 'application/json', 'invalid', 'raises'),
    (404, 'text/plain; charset=UTF-8', '404 Not Found', 'raises'),
    (409, 'application/json', {'message': 'Conflict'}, 'raises'),
    (429, 'application/json', {'message': 'Too Many Requests'}, 'raises'),
    (500, 'application/json', {'message': 'Internal Server Error'}, 'raises'),
    (502, 'text/html', '<html>Bad Gateway</html>', 'raises'),
    (200, 'text/html', '<html></html>', 'raises'),
    (200, 'application/json', [], 'raises'),
    (200, 'application/json', {'message': 'OK'}, 'raises'),
    (200, 'application/json', {**MATCH, 'file_extension': 'ass'}, 'raises'),
]


def answer(status: int, content_type: str, body: object) -> requests.Response:
    """Build a response of the API, with a JSON body unless `body` is a string."""
    response = requests.Response()
    response.status_code = status
    response.headers['Content-Type'] = content_type
    response._content = (body if isinstance(body, str) else json.dumps(body)).encode()
    response.url = MATCH_URL
    return response


def test_get_matches_movie(movies: dict[str, Movie]) -> None:
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    matches = subtitle.get_matches(movies['man_of_steel'])
    assert 'title' in matches
    assert 'year' in matches
    assert 'hash' not in matches


def test_get_matches_movie_with_release_info() -> None:
    video = Movie(
        'Novocaine.2025.1080p.WEBRip.V2.x264.Dual.YG.mkv',
        'Novocaine',
        source='Web',
        release_group='YG',
        resolution='1080p',
        video_codec='H.264',
        year=2025,
    )
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    matches = subtitle.get_matches(video)
    assert 'title' in matches
    assert 'year' in matches
    assert 'release_group' in matches
    assert 'source' in matches
    assert 'resolution' in matches
    assert 'video_codec' in matches


def test_get_matches_movie_hash() -> None:
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025)
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'oshash')

    matches = subtitle.get_matches(video)
    assert 'hash' in matches
    assert 'title' in matches
    assert 'year' in matches


def test_get_matches_episode_returns_empty() -> None:
    video = Episode('The.Show.S01E01.mkv', 'The Show', 1, 1)
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    matches = subtitle.get_matches(video)
    assert len(matches) == 0


def test_initialize() -> None:
    provider = SubtisProvider()
    assert provider.session is None
    provider.initialize()
    assert provider.session is not None
    provider.terminate()


def test_terminate() -> None:
    provider = SubtisProvider()
    provider.initialize()
    provider.terminate()
    assert provider.session is None


def test_terminate_without_initialization() -> None:
    provider = SubtisProvider()
    with pytest.raises(NotInitializedProviderError):
        provider.terminate()


def test_list_subtitles_episode_returns_empty() -> None:
    video = Episode('The.Show.S01E01.mkv', 'The Show', 1, 1)

    with SubtisProvider() as provider:
        subtitles = provider.list_subtitles(video, {Language('spa')})
        assert len(subtitles) == 0


@pytest.mark.parametrize(('status', 'content_type', 'body', 'outcome'), ANSWERS)
def test_list_subtitles_answer(status: int, content_type: str, body: object, outcome: str) -> None:
    """Only the API's JSON is an answer. Anything else means the service is unavailable."""
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025)

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', return_value=answer(status, content_type, body)),
    ):
        if outcome == 'raises':
            with pytest.raises(SubtisError):
                provider.list_subtitles(video, {Language('spa')})
            return
        subtitles = provider.list_subtitles(video, {Language('spa')})

    assert [subtitle.id for subtitle in subtitles] == (['247'] if outcome == 'found' else [])


@pytest.mark.parametrize('error', [requests.ConnectionError('refused'), requests.Timeout('slow')])
def test_list_subtitles_network_error(error: requests.RequestException) -> None:
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025)

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', side_effect=error),
        pytest.raises(SubtisError),
    ):
        provider.list_subtitles(video, {Language('spa')})


def test_list_subtitles_hash() -> None:
    """A hash from a refiner is used without the file on disk. No hash in the recorded data is known, so it's mocked."""
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025, hashes={'subtis': '1234567890abcdef'})
    match = {'torrent_id': 94, 'subtitle_id': 247, 'subtitle_link': MINECRAFT_SUBTITLE_LINK, 'matched_by': 'oshash'}

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', return_value=answer(200, 'application/json', match)) as mock_get,
    ):
        subtitles = provider.list_subtitles(video, {Language('spa')})

    assert mock_get.call_args.kwargs['params']['oshash'] == '1234567890abcdef'
    assert 'imdb_id' not in mock_get.call_args.kwargs['params']
    assert len(subtitles) == 1
    assert subtitles[0].id == '247'
    assert 'hash' in subtitles[0].get_matches(video)


def test_hash_video_unreadable(tmp_path: Path) -> None:
    """A file that shrinks while it is read, or a path that cannot exist, has no hash."""
    video = tmp_path / 'movie.mkv'
    video.write_bytes(b'0' * 1000)
    with patch('subliminal.refiners.hash.os.path.getsize', return_value=200_000):
        assert SubtisProvider.hash_video(str(video)) is None
    assert SubtisProvider.hash_video('/a\0b.mkv') is None


def test_list_subtitles_no_language(movies: dict[str, Movie]) -> None:
    with SubtisProvider() as provider, patch.object(provider.session, 'get') as get:
        assert provider.list_subtitles(movies['man_of_steel'], set()) == []
    get.assert_not_called()


@pytest.mark.integration
@vcr.use_cassette
def test_list_subtitles_one_request() -> None:
    """One request carries everything the provider knows of the video, and the API picks the match."""
    video = Movie(
        os.path.join('A Minecraft Movie (2025)', MINECRAFT_FILE_NAME),
        'A Minecraft Movie',
        year=2025,
        size=123,
        hashes={'subtis': '1234567890abcdef'},
    )

    with SubtisProvider() as provider:
        assert provider.session is not None
        with patch.object(provider.session, 'get', wraps=provider.session.get) as spy_get:
            subtitles = provider.list_subtitles(video, {Language('spa')})

    spy_get.assert_called_once()
    assert spy_get.call_args.args == (MATCH_URL,)
    assert spy_get.call_args.kwargs['params'] == {
        'filename': MINECRAFT_FILE_NAME,
        'oshash': '1234567890abcdef',
        'filebytes': '123',
        'client': 'subliminal',
        'client_version': __version__,
    }
    assert len(subtitles) == 1
    assert subtitles[0].id == '247'
    assert subtitles[0].matched_by == 'filename'
    assert 'hash' not in subtitles[0].get_matches(video)


@pytest.mark.integration
@vcr.use_cassette
def test_list_subtitles_movie_with_size() -> None:
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025, size=MINECRAFT_BYTES)

    with SubtisProvider() as provider:
        subtitles = provider.list_subtitles(video, {Language('spa')})

    assert len(subtitles) == 1
    subtitle = subtitles[0]
    assert subtitle.id == '247'
    assert subtitle.language == Language('spa')
    assert subtitle.download_link == MINECRAFT_SUBTITLE_LINK
    assert subtitle.matched_by == 'filebytes'


@pytest.mark.integration
@vcr.use_cassette
def test_list_subtitles_filename() -> None:
    video = Movie(os.path.join('A Minecraft Movie (2025)', MINECRAFT_FILE_NAME), 'A Minecraft Movie', year=2025)

    with SubtisProvider() as provider:
        subtitles = provider.list_subtitles(video, {Language('spa')})

    assert len(subtitles) == 1
    assert subtitles[0].id == '247'
    assert subtitles[0].matched_by == 'filename'


@pytest.mark.integration
@vcr.use_cassette
def test_list_subtitles_no_match() -> None:
    video = Movie('nope.mkv', 'Nope', size=123)

    with SubtisProvider() as provider:
        subtitles = provider.list_subtitles(video, {Language('spa')})
        assert len(subtitles) == 0


@pytest.mark.integration
@vcr.use_cassette
def test_download_subtitle() -> None:
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025, size=MINECRAFT_BYTES)

    with SubtisProvider() as provider:
        subtitles = provider.list_subtitles(video, {Language('spa')})
        assert len(subtitles) == 1
        subtitle = subtitles[0]
        provider.download_subtitle(subtitle)

    assert subtitle.content is not None
    assert subtitle.is_valid() is True


@pytest.mark.parametrize(
    ('status', 'content_type', 'body'),
    [
        (500, 'text/plain', 'Internal Server Error'),
        (200, 'application/x-subrip', '<html>Bad Gateway</html>'),
        (200, 'application/x-subrip', ''),
        (200, 'text/html', SRT),
    ],
)
def test_download_subtitle_error(status: int, content_type: str, body: str) -> None:
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', return_value=answer(status, content_type, body)),
        pytest.raises(SubtisError),
    ):
        provider.download_subtitle(subtitle)


def test_download_subtitle_gone() -> None:
    """A subtitle the API no longer has is no subtitle, not a failing provider."""
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', return_value=answer(404, 'application/json', {'message': 'Gone'})),
    ):
        provider.download_subtitle(subtitle)

    assert subtitle.content is None


def test_list_subtitles_imdb_id() -> None:
    """The video's IMDb ID goes with the fingerprints, and the API naming the same movie is an imdb_id match."""
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025, external_ids={'imdb_id': 'tt3566834'})

    with (
        SubtisProvider() as provider,
        patch.object(
            provider.session, 'get', return_value=answer(200, 'application/json', {**MATCH, 'imdb_id': 'tt3566834'})
        ) as mock_get,
    ):
        subtitles = provider.list_subtitles(video, {Language('spa')})

    assert mock_get.call_args.kwargs['params']['imdb_id'] == 'tt3566834'
    assert 'imdb_id' in subtitles[0].get_matches(video)
    other = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename', 'tt0000001')
    assert 'imdb_id' not in other.get_matches(video)


@pytest.mark.parametrize(
    ('wanted', 'label'),
    [({Language('spa', 'MX')}, Language('spa', 'MX')), ({Language('spa'), Language('spa', 'AR')}, Language('spa'))],
)
def test_list_subtitles_language(wanted: set[Language], label: Language) -> None:
    """One request answers every Spanish variant, labelled plain Spanish when that is wanted."""
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025)

    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', return_value=answer(200, 'application/json', MATCH)) as mock_get,
    ):
        subtitles = provider.list_subtitles(video, wanted)

    mock_get.assert_called_once()
    assert [subtitle.language for subtitle in subtitles] == [label]


def test_download_subtitle_without_initialization() -> None:
    subtitle = SubtisSubtitle(Language('spa'), '247', MINECRAFT_SUBTITLE_LINK, 'filename')

    provider = SubtisProvider()
    with pytest.raises(NotInitializedProviderError):
        provider.download_subtitle(subtitle)


def test_list_subtitles_without_initialization(movies: dict[str, Movie]) -> None:
    provider = SubtisProvider()
    with pytest.raises(NotInitializedProviderError):
        provider.list_subtitles(movies['man_of_steel'], {Language('spa')})


def test_errors_and_logs_exclude_fingerprints(caplog: pytest.LogCaptureFixture) -> None:
    video = Movie(MINECRAFT_FILE_NAME, 'A Minecraft Movie', year=2025)
    with (
        SubtisProvider() as provider,
        patch.object(provider.session, 'get', side_effect=requests.ConnectionError(MINECRAFT_FILE_NAME)),
        pytest.raises(SubtisError) as failure,
    ):
        provider.list_subtitles(video, {Language('spa')})
    assert MINECRAFT_FILE_NAME not in caplog.text
    assert MINECRAFT_FILE_NAME not in str(failure.value)
