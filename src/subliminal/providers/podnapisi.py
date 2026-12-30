"""Provider for Podnapisi (en.slo-podnapisi.net)."""

from __future__ import annotations

import io
import logging
import re
from typing import TYPE_CHECKING, ClassVar
from zipfile import ZipFile

from babelfish import Language  # type: ignore[import-untyped]
from bs4 import Tag  # type: ignore[import-untyped]
from requests import Session

from subliminal.exceptions import NotInitializedProviderError, ProviderError
from subliminal.matches import guess_matches
from subliminal.subtitle import Subtitle
from subliminal.utils import safely_guessit
from subliminal.video import Episode, Movie, Video

from . import ParserBeautifulSoup, Provider

if TYPE_CHECKING:
    from collections.abc import Sequence, Set


logger = logging.getLogger(__name__)

# The legacy podnapisi.net JSON API is gone; the site now lives at
# en.slo-podnapisi.net and serves server-rendered HTML search results.
LANGUAGE_IDS: dict[Language, int] = {
    Language('slv'): 1,
    Language('hrv'): 2,
    Language('eng'): 3,
}

FLAG_LANGUAGES: dict[str, Language] = {
    'slo': Language('slv'),
    'hr': Language('hrv'),
    'en': Language('eng'),
}

ROW_SELECTOR = '#podnapisi_okno_podatki .podnapisi_podnapisa_razdeli_zgornjo_vrsto'
INFO_LINK_RE = re.compile(r'/info/p/(?P<pid>\d+)/')
TITLE_YEAR_RE = re.compile(r'^(?P<title>.+) \((?P<year>\d{4})\)$')
SEASON_EPISODE_RE = re.compile(r'Sezona:\s*(?P<season>\d+)\s*-\s*Epizoda:\s*(?P<episode>\d+)')
PAGE_RE = re.compile(r'[?&]stran=(?P<page>\d+)')


class PodnapisiSubtitle(Subtitle):
    """Podnapisi Subtitle."""

    provider_name: ClassVar[str] = 'podnapisi'

    subtitle_id: str
    releases: Sequence[str]
    title: str | None
    season: int | None
    episode: int | None
    year: int | None
    download_url: str | None

    def __init__(
        self,
        language: Language,
        subtitle_id: str,
        *,
        hearing_impaired: bool = False,
        page_link: str | None = None,
        releases: Sequence[str] | None = None,
        title: str | None = None,
        season: int | None = None,
        episode: int | None = None,
        year: int | None = None,
        download_url: str | None = None,
    ) -> None:
        super().__init__(language, subtitle_id, hearing_impaired=hearing_impaired, page_link=page_link)
        self.releases = list(releases) if releases is not None else []
        self.title = title
        self.season = season
        self.episode = episode
        self.year = year
        self.download_url = download_url

    @property
    def info(self) -> str:
        """Information about the subtitle."""
        return ' '.join(self.releases) if self.releases else self.id

    def get_matches(self, video: Video) -> set[str]:
        """Get the matches against the `video`."""
        matches = guess_matches(
            video,
            {
                'title': self.title,
                'year': self.year,
                'season': self.season,
                'episode': self.episode,
            },
        )

        video_type = 'episode' if isinstance(video, Episode) else 'movie'
        for release in self.releases:
            matches |= guess_matches(video, safely_guessit(release, {'type': video_type}))

        return matches


class PodnapisiProvider(Provider):
    """Podnapisi Provider."""

    languages: ClassVar[Set[Language]] = {Language('eng'), Language('slv'), Language('hrv')}
    subtitle_class: ClassVar = PodnapisiSubtitle
    server_url: ClassVar[str] = 'https://en.slo-podnapisi.net'

    timeout: int
    session: Session | None

    def __init__(self, *, timeout: int = 10) -> None:
        self.timeout = timeout
        self.session = None

    def initialize(self) -> None:
        """Initialize the provider."""
        self.session = Session()
        self.session.headers['User-Agent'] = self.user_agent
        self.session.headers['Accept'] = 'text/html'

    def terminate(self) -> None:
        """Terminate the provider."""
        if self.session is None:
            raise NotInitializedProviderError

        self.session.close()

    def query(
        self,
        language: Language,
        keyword: str,
        *,
        season: int | None = None,
        episode: int | None = None,
        year: int | None = None,
    ) -> list[PodnapisiSubtitle]:
        """Query the provider for subtitles.

        :param :class:`~babelfish.language.Language` language: the language of the subtitles.
        :param str keyword: the query term.
        :param (int | None) season: the season number.
        :param (int | None) episode: the episode number.
        :param (int | None) year: the video year.
        :return: the list of found subtitles.
        :rtype: list[PodnapisiSubtitle]

        """
        if self.session is None:
            raise NotInitializedProviderError

        language_id = LANGUAGE_IDS.get(language)
        if language_id is None:
            logger.debug('Unsupported language for Podnapisi: %r', language)
            return []

        is_episode = season is not None and episode is not None
        params: dict[str, str | int] = {
            'isci': keyword,
            'j': language_id,
            'z': 2 if is_episode else 1,
        }
        if is_episode:
            assert season is not None  # noqa: S101
            assert episode is not None  # noqa: S101
            params['se'] = season
            params['ep'] = episode
        if year:
            params['l'] = year

        logger.info('Searching subtitles %r', params)
        subtitles: list[PodnapisiSubtitle] = []
        pids: set[str] = set()
        page = 1
        last_page: int | None = None
        while True:
            params['stran'] = page
            r = self.session.get(self.server_url + '/podnapisi/', params=params, timeout=self.timeout)
            r.raise_for_status()
            soup = ParserBeautifulSoup(r.content, ['lxml', 'html.parser'])

            if last_page is None:
                page_numbers = []
                for a in soup.select('#okvir_naprej_nazaj_podnapisi a[href]'):
                    href = a.get('href') if isinstance(a, Tag) else None
                    if isinstance(href, str):
                        pager_match = PAGE_RE.search(href)
                        if pager_match is not None:
                            page_numbers.append(int(pager_match.group('page')))
                last_page = max(page_numbers, default=1)

            rows = soup.select(ROW_SELECTOR)
            if not rows:
                break

            for row in rows:
                subtitle = self._parse_row(row, season=season, episode=episode)
                if subtitle is None or subtitle.subtitle_id in pids:
                    continue
                pids.add(subtitle.subtitle_id)
                subtitles.append(subtitle)

            if page >= last_page:
                break
            page += 1
            logger.debug('Getting page %d', page)

        return subtitles

    def _parse_row(
        self,
        row: Tag,
        *,
        season: int | None,
        episode: int | None,
    ) -> PodnapisiSubtitle | None:
        link = row.find('a', href=INFO_LINK_RE)
        if link is None:
            return None
        if not isinstance(link, Tag):
            return None
        href = link.get('href')
        if not isinstance(href, str):
            return None
        pid_match = INFO_LINK_RE.search(href)
        if pid_match is None:
            return None
        pid = pid_match.group('pid')

        match = TITLE_YEAR_RE.match(link.get_text(strip=True))
        if match is None:
            logger.debug('Failed to match subtitle title %r', link.get_text(strip=True))
            return None
        title = match.group('title')
        year = int(match.group('year'))

        flag = row.select_one('img.podnapisi_jezik_slikca')
        flag_src = flag.get('src') if flag is not None else None
        flag_stem = flag_src.rsplit('/', 1)[-1].rsplit('.', 1)[0] if isinstance(flag_src, str) else ''
        language = FLAG_LANGUAGES.get(flag_stem)
        if language is None:
            logger.debug('Unknown subtitle language flag %r', flag_stem)
            return None

        releases, detail_season, detail_episode, download_url = self._fetch_detail(href)

        return self.subtitle_class(
            language=language,
            subtitle_id=pid,
            page_link=href,
            releases=releases,
            title=title,
            season=detail_season if detail_season is not None else season,
            episode=detail_episode if detail_episode is not None else episode,
            year=year,
            download_url=download_url,
        )

    def _fetch_detail(self, page_link: str) -> tuple[list[str], int | None, int | None, str | None]:
        """Fetch release names, season/episode and the direct download link from a subtitle page."""
        if self.session is None:
            raise NotInitializedProviderError
        try:
            r = self.session.get(page_link, timeout=self.timeout)
            r.raise_for_status()
        except Exception:
            logger.debug('Failed to fetch subtitle page %r', page_link, exc_info=True)
            return [], None, None, None

        soup = ParserBeautifulSoup(r.content, ['lxml', 'html.parser'])

        releases: list[str] = []
        meta = soup.find('meta', attrs={'name': 'Description'})
        meta_content = meta.get('content') if isinstance(meta, Tag) else None
        if isinstance(meta_content, str):
            for part in meta_content.split(' || '):
                if part.startswith('Release: '):
                    release = part[len('Release: ') :].strip()
                    if release and release != 'No data':
                        releases.append(release)

        season = episode = None
        title_match = SEASON_EPISODE_RE.search(soup.title.get_text() if soup.title else '')
        if title_match is not None:
            season = int(title_match.group('season'))
            episode = int(title_match.group('episode'))

        download_link = soup.find('a', href=re.compile(r'/prenesi-podnapis/prenos/'))
        download_href = download_link.get('href') if isinstance(download_link, Tag) else None
        download_url = download_href if isinstance(download_href, str) else None

        return releases, season, episode, download_url

    def list_subtitles(self, video: Video, languages: Set[Language]) -> list[PodnapisiSubtitle]:
        """List all the subtitles for the video."""
        season = episode = None
        if isinstance(video, Episode):
            titles = [video.series, *video.alternative_series]
            season = video.season
            episode = video.episode
        elif isinstance(video, Movie):
            titles = [video.title, *video.alternative_titles]
        else:
            return []

        for title in titles:
            subtitles = [
                s
                for lang in languages
                if lang in LANGUAGE_IDS
                for s in self.query(lang, title, season=season, episode=episode, year=video.year)
            ]
            if subtitles:
                return subtitles

        return []

    def download_subtitle(self, subtitle: PodnapisiSubtitle) -> None:
        """Download the content of the subtitle."""
        if self.session is None:
            raise NotInitializedProviderError

        logger.info('Downloading subtitle %r', subtitle)
        download_url = subtitle.download_url
        if download_url is None and subtitle.page_link is not None:
            _, _, _, download_url = self._fetch_detail(subtitle.page_link)
        if download_url is None:
            msg = f'Cannot find the download link for subtitle {subtitle.subtitle_id}'
            raise ProviderError(msg)

        r = self.session.get(download_url, timeout=self.timeout)
        r.raise_for_status()

        # open the zip
        with ZipFile(io.BytesIO(r.content)) as zf:
            if len(zf.namelist()) > 1:
                msg = 'More than one file to unzip'
                raise ProviderError(msg)

            subtitle.set_content(zf.read(zf.namelist()[0]))
