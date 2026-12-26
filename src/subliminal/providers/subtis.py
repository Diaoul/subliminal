"""Provider for Subtis."""

from __future__ import annotations

import logging
import os
import struct
from typing import TYPE_CHECKING, ClassVar

from babelfish import Language
from requests import Session
from requests.exceptions import RequestException

from subliminal.exceptions import NotInitializedProviderError, ProviderError
from subliminal.matches import guess_matches
from subliminal.subtitle import Subtitle
from subliminal.utils import safely_guessit
from subliminal.video import Movie

from . import Provider

if TYPE_CHECKING:
    from collections.abc import Set

    from requests import Response

    from subliminal.video import Video

# >>> subtis_api
# fmt: off
import json
import re
from typing import Any

API_BASE = "https://api.subt.is/v2"
SRT_MEDIA_TYPE = "application/x-subrip"
MATCH_METHODS = ("oshash", "filebytes", "filename")
OSHASH_PATTERN = re.compile(r"[0-9a-f]{16}")
IMDB_ID_PATTERN = re.compile(r"tt[0-9]{7,10}")

FOUND = "found"
NONE = "none"
UNAVAILABLE = "unavailable"


def read_answer(status: int, body: bytes, found: Any) -> tuple[str, Any]:
    """
    Classify an answer of the /v2 API by the rule every Subtis client follows.

    `found` is what the route's parser made of the body, None when it does not fit. Returns
    `(kind, value)`:

    - `FOUND` and `found`: a 2xx whose body fits the route.
    - `NONE` and the API's message: a 400 or 404 whose body is the API's JSON error,
      `{"message": "..."}`. There is nothing for this request.
    - `UNAVAILABLE` and what went wrong: anything else. A plain 404 (a host without /v2), 401,
      403, 409, 429, a 5xx, a redirect or a body that does not fit. A network error or a timeout
      is unavailable too: the client says so without calling this.

    The value of `UNAVAILABLE` never includes the body, so it can be logged.
    """
    if 200 <= status < 300:
        if found is not None:
            return FOUND, found
        return UNAVAILABLE, f"Unexpected answer (HTTP {status})"
    if status in (400, 404):
        message = api_error_message(body)
        if message is not None:
            return NONE, message
    return UNAVAILABLE, f"HTTP {status}"


def api_error_message(body: bytes) -> str | None:
    """The message of the API's JSON error, `{"message": "..."}`, or None for any other body."""
    try:
        error = json.loads(body)
    except (ValueError, RecursionError):
        return None
    message = error.get("message") if isinstance(error, dict) else None
    return message if isinstance(message, str) else None


def read_match(status: int, body: bytes, api_base: str = API_BASE) -> tuple[str, Any]:
    """An answer of `/v2/subtitles/match`. Found is the match, a dict that `parse_match` checked."""
    found = parse_match(body, api_base) if 200 <= status < 300 else None
    return read_answer(status, body, found)


def parse_match(body: bytes, api_base: str = API_BASE) -> dict[str, Any] | None:
    """
    The match in a `/v2/subtitles/match` body, or None when it does not fit.

    It fits with positive pair IDs, the lookup that found it, an SRT, and as `subtitle_link` the
    pair's download link on this API, the only URL a client fetches. `is_synced`, `imdb_id` and
    `releases` are optional.
    """
    try:
        match = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(match, dict):
        return None
    torrent_id, subtitle_id = match.get("torrent_id"), match.get("subtitle_id")
    releases = match.get("releases", [])
    link = match.get("subtitle_link")
    if (
        type(torrent_id) is int
        and torrent_id > 0
        and type(subtitle_id) is int
        and subtitle_id > 0
        and match.get("matched_by") in MATCH_METHODS
        and match.get("file_extension", "srt") == "srt"
        and isinstance(match.get("imdb_id", ""), str)
        and isinstance(releases, list)
        and all(isinstance(release, str) for release in releases)
        and link == download_link(torrent_id, subtitle_id, api_base)
    ):
        return match
    return None


def read_srt(status: int, content_type: str, body: bytes) -> tuple[str, Any]:
    """
    An answer of a route that serves the SRT itself: `/v2/subtitles/auto` and a download link.

    Found is the SRT's bytes, served as `application/x-subrip`.
    """
    served = media_type(content_type) == SRT_MEDIA_TYPE and is_srt(body)
    return read_answer(status, body, body if served else None)


def is_srt(body: bytes) -> bool:
    """Whether the body starts like an SRT: a cue number or time, never HTML or JSON."""
    text = body.lstrip(b"\xef\xbb\xbf").lstrip()
    return text[:1].isdigit() and b"-->" in text


def media_type(content_type: str) -> str:
    """The media type of a Content-Type header, without its parameters."""
    return content_type.split(";", 1)[0].strip().lower()


def download_link(torrent_id: int, subtitle_id: int, api_base: str = API_BASE) -> str:
    """The pair's download link. Fetching it counts a download."""
    return f"{api_base}/torrents/{torrent_id}/subtitles/{subtitle_id}/download"


def imdb_id_of(value: object) -> str | None:
    """An IMDb ID such as `tt0133093`, or None for anything else (a TMDb ID, an empty string)."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if IMDB_ID_PATTERN.fullmatch(value) else None


def video_query(
    client: str,
    client_version: str,
    filename: str,
    filebytes: int | None = None,
    oshash: str | None = None,
    imdb_id: str | None = None,
) -> dict[str, str]:
    """
    The query of `/v2/subtitles/match` and `/v2/subtitles/auto`.

    It holds what the client knows of the video, its exact file name, size and OpenSubtitles
    hash, the movie's IMDb ID when the host knows it, and who asks. It leaves out what is unknown
    or malformed, which the API would reject.
    """
    query = {"filename": filename} if filename else {}
    if type(filebytes) is int and filebytes > 0:
        query["filebytes"] = str(filebytes)
    if isinstance(oshash, str) and OSHASH_PATTERN.fullmatch(oshash.lower()):
        query["oshash"] = oshash.lower()
    movie = imdb_id_of(imdb_id)
    if movie is not None:
        query["imdb_id"] = movie
    query["client"] = client
    query["client_version"] = client_version
    return query
# fmt: on
# <<< subtis_api

__version__ = '2.0.0'

logger = logging.getLogger(__name__)

SPANISH = Language('spa')

subtis_languages: set[Language] = {
    Language('spa', country)
    for country in [
        'AR',
        'BO',
        'CL',
        'CO',
        'CR',
        'DO',
        'EC',
        'GT',
        'HN',
        'MX',
        'NI',
        'PA',
        'PE',
        'PR',
        'PY',
        'SV',
        'US',
        'UY',
        'VE',
    ]
} | {SPANISH}


class SubtisSubtitle(Subtitle):
    """Subtis Subtitle."""

    provider_name: ClassVar[str] = 'subtis'

    def __init__(
        self,
        language: Language,
        subtitle_id: str,
        download_link: str,
        matched_by: str,
        imdb_id: str | None = None,
    ) -> None:
        super().__init__(language, subtitle_id, hearing_impaired=False)
        self.download_link = download_link
        self.matched_by = matched_by
        self.imdb_id = imdb_id

    def get_matches(self, video: Video) -> set[str]:
        """Get the matches against the `video`.

        Subtis matches the video file itself, so the video's own name describes the subtitle's release. A hash match
        is the API's, and when the API names the movie and it is the video's, that is an `imdb_id` match.
        """
        matches: set[str] = set()

        if not isinstance(video, Movie):
            return matches

        if self.matched_by == 'oshash':
            matches.add('hash')

        if self.imdb_id and self.imdb_id == video.external_ids.get('imdb_id'):
            matches.add('imdb_id')

        matches |= guess_matches(video, safely_guessit(os.path.basename(video.name), {'type': 'movie'}))

        return matches


class SubtisProvider(Provider[SubtisSubtitle]):
    """Subtis Provider.

    Provides Spanish subtitles for movies from the subt.is API.
    """

    languages: ClassVar[Set[Language]] = subtis_languages
    video_types: ClassVar = (Movie,)
    subtitle_class: ClassVar = SubtisSubtitle

    server_url: ClassVar[str] = API_BASE

    timeout: int
    session: Session | None

    def __init__(self, *, timeout: int = 20) -> None:
        self.timeout = timeout
        self.session = None

    @staticmethod
    def hash_video(video_path: str) -> str | None:
        """Compute a hash using OpenSubtitles' algorithm.

        :param video_path: path of the video file.
        :return: the hash string, or None if file is too small or error occurs.
        """
        from subliminal.refiners.hash import hash_opensubtitles

        try:
            return hash_opensubtitles(video_path)
        except (OSError, ValueError, struct.error):
            logger.debug('Could not compute the video hash')
            return None

    def initialize(self) -> None:
        """Initialize the provider."""
        self.session = Session()
        self.session.headers['User-Agent'] = self.user_agent
        self.session.headers['Accept'] = 'application/json'

    def terminate(self) -> None:
        """Terminate the provider."""
        if self.session is None:
            raise NotInitializedProviderError
        self.session.close()
        self.session = None

    def _get(self, url: str, params: dict[str, str] | None = None) -> Response:
        """GET a URL, raising when the API cannot be reached."""
        if self.session is None:
            raise NotInitializedProviderError

        try:
            return self.session.get(url, params=params, timeout=self.timeout, allow_redirects=False)
        except RequestException:
            logger.warning('Subtis network error')
            msg = 'Network error'
            raise SubtisError(msg) from None

    def query(self, video: Movie, language: Language) -> list[SubtisSubtitle]:
        """Ask for the video's subtitle with everything known of it, in one request."""
        params = video_query(
            'subliminal',
            __version__,
            os.path.basename(video.name),
            video.size,
            video.hashes.get('subtis') or self.hash_video(video.name),
            video.external_ids.get('imdb_id'),
        )
        response = self._get(f'{self.server_url}/subtitles/match', params)
        kind, match = read_match(response.status_code, response.content, self.server_url)
        if kind == NONE:
            logger.info('No subtitle found')
            return []
        if kind == UNAVAILABLE:
            logger.warning('Subtis unavailable: %s', match)
            raise SubtisError(match)

        logger.debug('Found subtitle by %s', match['matched_by'])
        return [
            SubtisSubtitle(
                language,
                str(match['subtitle_id']),
                match['subtitle_link'],
                match['matched_by'],
                match.get('imdb_id'),
            )
        ]

    def list_subtitles(self, video: Video, languages: Set[Language]) -> list[SubtisSubtitle]:
        """List all the subtitles for the video."""
        if not isinstance(video, Movie) or not languages:
            return []

        # Subtis has one Spanish subtitle per video, of no known variant: one request, one result, labelled plain
        # Spanish when that is wanted
        return self.query(video, SPANISH if SPANISH in languages else min(languages, key=str))

    def download_subtitle(self, subtitle: SubtisSubtitle) -> None:
        """Download the content of the subtitle, which counts a download.

        When the API no longer has it, the content stays empty and Subliminal moves on.
        """
        response = self._get(subtitle.download_link)
        kind, srt = read_srt(response.status_code, response.headers.get('Content-Type', ''), response.content)
        if kind == NONE:
            logger.info('Subtitle no longer available')
            return
        if kind == UNAVAILABLE:
            logger.warning('Subtis unavailable: %s', srt)
            raise SubtisError(srt)

        subtitle.set_content(srt)


class SubtisError(ProviderError):
    """Base class for non-generic :class:`SubtisProvider` exceptions."""
