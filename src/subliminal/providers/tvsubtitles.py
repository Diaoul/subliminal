"""Provider for TVsubtitles.net."""

from __future__ import annotations

import asyncio
import contextlib
import io
import logging
import re
import sys
from typing import TYPE_CHECKING, Any, ClassVar
from zipfile import ZipFile

if sys.version_info >= (3, 12):
    from typing import override
else:  # pragma: no cover
    from typing_extensions import override

import aiohttp
from babelfish import Language, language_converters  # type: ignore[import-untyped]

from subliminal.cache import EPISODE_EXPIRATION_TIME, SHOW_EXPIRATION_TIME, region
from subliminal.exceptions import NotInitializedProviderError, ProviderError
from subliminal.matches import guess_matches
from subliminal.subtitle import Subtitle
from subliminal.utils import safely_guessit, sanitize
from subliminal.video import Episode, Video

from . import AsyncProvider, ParserBeautifulSoup

if TYPE_CHECKING:
    from collections.abc import Mapping, Set

logger = logging.getLogger(__name__)

with contextlib.suppress(ValueError):
    language_converters.register('tvsubtitles = subliminal.converters.tvsubtitles:TVsubtitlesConverter')

link_re = re.compile(r'^(?P<series>.+?)(?: \(?\d{4}\)?| \((?:US|UK)\))? \((?P<first_year>\d{4})-\d{4}\)$')
episode_id_re = re.compile(r'^episode-\d+\.html$')
script_re = re.compile(r'var\s*s(?P<num>\d+)\s*=\s*\'(?P<string>[^\']+)\'')


# fmt: off
tvsubtitles_languages = {
    Language('por', 'BR')
} | {
    Language(lang) for lang in [
        'ara', 'bul', 'ces', 'dan', 'deu', 'ell', 'eng', 'fin', 'fra', 'hun', 'ita', 'jpn', 'kor', 'nld', 'pol', 'por',
        'ron', 'rus', 'spa', 'swe', 'tur', 'ukr', 'zho',
    ]
}
# fmt: on


class TVsubtitlesSubtitle(Subtitle):
    """TVsubtitles Subtitle."""

    provider_name: ClassVar[str] = 'tvsubtitles'

    series: str | None
    season: int | None
    episode: int | None
    year: int | None
    rip: str | None
    release: str | None

    def __init__(
        self,
        language: Language,
        subtitle_id: str,
        *,
        page_link: str | None = None,
        series: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        year: int | None = None,
        rip: str | None = None,
        release: str | None = None,
    ) -> None:
        super().__init__(language, subtitle_id, page_link=page_link)
        self.series = series
        self.season = season
        self.episode = episode
        self.year = year
        self.rip = rip
        self.release = release

    @property
    def info(self) -> str:
        """Information about the subtitle."""
        return self.release or self.rip or ''

    def get_matches(self, video: Video) -> set[str]:
        """Get the matches against the `video`."""
        matches = guess_matches(
            video,
            {
                'title': self.series,
                'season': self.season,
                'episode': self.episode,
                'year': self.year,
                'release_group': self.release,
            },
        )

        # other properties
        if self.release is not None:
            matches |= guess_matches(video, safely_guessit(self.release, {'type': 'episode'}), partial=True)
        if self.rip is not None:
            matches |= guess_matches(video, safely_guessit(self.rip, {'type': 'episode'}), partial=True)

        return matches


class TVsubtitlesProvider(AsyncProvider):
    """TVsubtitles Provider.

    :param int timeout: timeout in seconds. Default to 20.
    :param int max_concurrent_requests: maximum number of requests in flight for this provider.
        Default to 5
    """

    languages: ClassVar[Set[Language]] = tvsubtitles_languages
    video_types: ClassVar = (Episode,)
    server_url: ClassVar[str] = 'https://www.tvsubtitles.net'
    subtitle_class: ClassVar = TVsubtitlesSubtitle

    # Any user agent containing 'Subliminal' is blocked by TVSubtitles
    user_agent: str = (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
    )
    timeout: float
    max_concurrent_requests: int

    def __init__(
        self,
        *,
        timeout: int = 20,
        max_concurrent_requests: int = 5,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.timeout = timeout

        self._session = session
        self._owns_session = session is None
        self._max_concurrent_requests = max(1, max_concurrent_requests)
        self._semaphore: asyncio.Semaphore | None = None
        self._login_lock: asyncio.Lock | None = None

    @property
    def session(self) -> aiohttp.ClientSession:
        """The :class:`aiohttp.ClientSession` in use."""
        if self._session is None:
            raise NotInitializedProviderError
        return self._session

    @override
    async def initialize(self) -> None:
        """Initialize the provider.

        No network call is made here: authentication is lazy, so a provider that ends up
        being skipped for a given video never pays for a login.
        """
        self._semaphore = asyncio.Semaphore(self._max_concurrent_requests)
        self._login_lock = asyncio.Lock()

        if self._session is None:
            self._session = aiohttp.ClientSession()
            self._owns_session = True

    @override
    async def terminate(self) -> None:
        """Terminate the provider."""
        # Clear token
        self.token = None
        self.token_expires_at = None

        if self._owns_session and self._session is not None:
            await self._session.close()
            self._session = None

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        """Build the headers of a request.

        The session is shared with other async providers, so headers are never stored on it.
        """
        return {
            'User-Agent': self.user_agent,
            'Origin': f'{self.server_url}/',
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
    ) -> bytes:
        """Make a request to the API and return the decoded JSON body.

        Retries on '429 Too Many Requests', honoring the ``Retry-After`` header, and retries
        once on '401 Unauthorized' after a fresh login, as the cached token may be stale.
        """
        if self._semaphore is None:  # pragma: no cover
            raise NotInitializedProviderError

        url = path if path.startswith('http') else self.server_url + path

        if params:
            # sort and lowercase, the API is picky and it keeps the cache keys stable
            params = dict(sorted(params.items()))
            # aiohttp does not accept None or non-string scalars in params
            params = {
                k.lower(): (v.lower() if isinstance(v, str) else str(v)) for k, v in params.items() if v is not None
            }

        async with (
            self._semaphore,
            self.session.request(
                method,
                url,
                params=params,
                data=dict(data) if data is not None else None,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=self.timeout),
                raise_for_status=True,
            ) as response,
        ):
            # return the html content as bytes
            return await response.read()

    # ------------------------------------------------------------------
    # search
    # ------------------------------------------------------------------

    @region.cache_on_arguments(expiration_time=SHOW_EXPIRATION_TIME)
    async def search_show_id(self, series: str, year: int | None = None) -> int | None:
        """Search the show id from the `series` and `year`.

        :param str series: series of the episode.
        :param year: year of the series, if any.
        :type year: int
        :return: the show id, if any.
        :rtype: int

        """
        # make the search
        logger.info('Searching show id for %r', series)
        content = await self._request('POST', '/search2.php', data={'qs': series})
        soup = ParserBeautifulSoup(content, ['lxml', 'html.parser'])

        # get the series out of the suggestions
        sanitized = sanitize(series)
        show_id = None
        for suggestion in soup.select('div.left li div a', href=re.compile(r'\/tvshow-')):  # type: ignore[call-arg]  # ty: ignore[unknown-argument]
            match = link_re.match(suggestion.text)
            if not match:
                logger.error('Failed to match %s', suggestion.text)
                continue

            found_series = sanitize(match.group('series'))
            if found_series == sanitized:
                if year is not None and int(match.group('first_year')) != year:
                    logger.debug('Year does not match')
                    continue
                show_id = int(suggestion['href'][8:-5])  # type: ignore[arg-type]  # ty: ignore[invalid-argument-type]
                logger.debug('Found show id %d', show_id)
                break

        return show_id

    @region.cache_on_arguments(expiration_time=EPISODE_EXPIRATION_TIME)
    async def get_episode_ids(self, show_id: int, season: int) -> dict[int, int]:
        """Get episode ids from the show id and the season.

        :param int show_id: show id.
        :param int season: season of the episode.
        :return: episode ids per episode number.
        :rtype: dict

        """
        if not self.session:
            raise NotInitializedProviderError
        # get the page of the season of the show
        logger.info('Getting the page of show id %d, season %d', show_id, season)
        content = await self._request('GET', f'/tvshow-{show_id:d}-{season:d}.html')
        soup = ParserBeautifulSoup(content, ['lxml', 'html.parser'])

        # loop over episode rows
        episode_ids = {}
        for row in soup.select('table#table5 tr'):
            # skip rows that do not have a link to the episode page
            if not row('a', href=episode_id_re):
                continue

            # extract data from the cells
            cells = row('td')
            episode = int(cells[0].text.split('x')[1])
            episode_id = int(cells[1].a['href'][8:-5])
            episode_ids[episode] = episode_id

        if episode_ids:
            logger.debug('Found episode ids %r', episode_ids)
        else:
            logger.warning('No episode ids found')

        return episode_ids

    @override
    async def query(
        self,
        show_id: int,
        series: str,
        season: int,
        episode: int | None,
        year: int | None = None,
    ) -> list[TVsubtitlesSubtitle]:
        """Query the episode with the show_id."""
        if not self.session:
            raise NotInitializedProviderError
        # get the episode ids
        episode_ids = await self.get_episode_ids(show_id, season)

        if episode not in episode_ids:
            logger.error('Episode %d not found', episode)
            return []

        # get the episode page
        logger.info('Getting the page for episode %d', episode_ids[episode])
        content = await self._request('GET', f'/episode-{episode_ids[episode]:d}.html')
        soup = ParserBeautifulSoup(content, ['lxml', 'html.parser'])

        # loop over subtitles rows
        subtitles = []
        for row in soup.select('.subtitlen'):
            # read the item
            language = Language.fromtvsubtitles(row.h5.img['src'][13:-4])  # type: ignore[union-attr,index]  # ty: ignore[not-subscriptable, unresolved-attribute]
            subtitle_id = str(int(row.parent['href'][10:-5]))  # type: ignore[arg-type,index]  # ty: ignore[invalid-argument-type, not-subscriptable]
            page_link = self.server_url + f'/subtitle-{subtitle_id}.html'
            rip = row.find('p', title='rip').text.strip() or None  # type: ignore[union-attr]  # ty: ignore[unresolved-attribute]
            release = row.find('h5').text.strip() or None  # type: ignore[union-attr]  # ty: ignore[unresolved-attribute]

            subtitle = self.subtitle_class(
                language=language,
                subtitle_id=subtitle_id,
                page_link=page_link,
                series=series,
                season=season,
                episode=episode,
                year=year,
                rip=rip,
                release=release,
            )
            logger.debug('Found subtitle %s', subtitle)
            subtitles.append(subtitle)

        return subtitles

    async def list_subtitles(self, video: Video, languages: Set[Language]) -> list[TVsubtitlesSubtitle]:
        """List all the subtitles for the video."""
        if not isinstance(video, Episode):
            return []

        if video.episode is None:
            logger.error('No episode was provided')
            return []

        # lookup show_id, return the first match (titles are sorted by priority)
        titles = [video.series, *video.alternative_series]
        show_ids = await asyncio.gather(*(self.search_show_id(title, video.year) for title in titles))
        title, show_id = next(
            ((t, s) for t, s in zip(titles, show_ids, strict=True) if t is not None and s is not None),
            (None, None),
        )

        # show not found
        if show_id is None or title is None:
            logger.error('No show id found for %r (%r)', video.series, {'year': video.year})
            return []

        # query for subtitles with the show_id
        subtitles = await self.query(show_id, title, video.season, video.episode, video.year)
        return [s for s in subtitles if s.language in languages and s.episode == video.episode]

    async def download_subtitle(self, subtitle: TVsubtitlesSubtitle) -> None:
        """Download the content of the subtitle."""
        if not self.session:
            raise NotInitializedProviderError
        # download as a zip
        logger.info('Downloading subtitle %r', subtitle)
        content = await self._request('GET', f'/download-{subtitle.subtitle_id}.html')

        # Not direct download
        if b'</script>' in content:
            # Find the filename
            soup = ParserBeautifulSoup(content, ['lxml', 'html.parser'])
            parts = script_re.findall(soup.script.text)  # type: ignore[union-attr]  # ty: ignore[unresolved-attribute]
            filepath = ''.join(p[1] for p in parts)

            if not filepath:
                url = self.server_url + f'/download-{subtitle.subtitle_id}.html'
                msg = f'Cannot find the subtitle name to download from {url}'
                raise ValueError(msg)

            url = f'{self.server_url}/{filepath}'
            logger.debug(f'No direct download, reconstruct the file link: {url}')
            # Try the direct url to the file, don't forget the separator slash
            content = await self._request('GET', f'/{filepath}')

        # open the zip
        with ZipFile(io.BytesIO(content)) as zf:
            if len(zf.namelist()) > 1:
                msg = 'More than one file to unzip'
                raise ProviderError(msg)

            subtitle.set_content(zf.read(zf.namelist()[0]))
