# ruff: noqa: FBT001
"""Download best subtitles command."""

from __future__ import annotations

import asyncio
import logging
import os
import warnings
from collections import defaultdict
from typing import TYPE_CHECKING, Any

import click

from subliminal import (
    Episode,
    Movie,
    Video,
    __version__,
    compute_score,
    get_scores,
    provider_manager,
    refiner_manager,
    save_subtitles,
)
from subliminal.core import ARCHIVE_EXTENSIONS, collect_video_filepaths, refine, scan_path
from subliminal.exceptions import GuessingError
from subliminal.extensions import get_default_providers, get_default_refiners
from subliminal.provider_pool import (
    DEFAULT_MAX_CONCURRENCY,
    DEFAULT_MAX_WORKERS,
    DEFAULT_TIMEOUT,
    AsyncProviderPool,
    _check_no_running_loop,
)
from subliminal.utils import NameResolver, merge_extend_and_ignore_unions

from ._format import AgeParamType, LanguageParamType, format_provider_errors, plural

if TYPE_CHECKING:
    from collections.abc import Sequence, Set
    from datetime import timedelta
    from typing import Literal

    from babelfish import Language

    from subliminal import Subtitle

logger = logging.getLogger(__name__)


LANGUAGE = LanguageParamType()

AGE = AgeParamType()

PROVIDER = click.Choice(['ALL', *sorted(provider_manager.names())])

REFINER = click.Choice(['ALL', *sorted(refiner_manager.names())])


@click.command()
@click.option(
    '-l',
    '--language',
    type=LANGUAGE,
    required=True,
    multiple=True,
    help='Language as IETF code, e.g. en, pt-BR (can be used multiple times).',
)
@click.option(
    '-p',
    '--provider',
    type=PROVIDER,
    multiple=True,
    help='Provider to use (can be used multiple times).',
)
@click.option(
    '-pp',
    '--extend-provider',
    type=PROVIDER,
    multiple=True,
    help=(
        'Provider to use, on top of the default list (can be used multiple times). '
        'Supersedes the providers used or ignored in the configuration file.'
    ),
)
@click.option(
    '-P',
    '--ignore-provider',
    type=PROVIDER,
    multiple=True,
    help=(
        'Provider to ignore (can be used multiple times). '
        'Supersedes the providers used or ignored in the configuration file.'
    ),
)
@click.option(
    '-r',
    '--refiner',
    type=REFINER,
    multiple=True,
    help='Refiner to use (can be used multiple times).',
)
@click.option(
    '-rr',
    '--extend-refiner',
    type=REFINER,
    multiple=True,
    help=(
        'Refiner to use, on top of the default list (can be used multiple times). '
        'Supersedes the refiners used or ignored in the configuration file.'
    ),
)
@click.option(
    '-R',
    '--ignore-refiner',
    type=REFINER,
    multiple=True,
    help=(
        'Refiner to ignore (can be used multiple times). '
        'Supersedes the refiners used or ignored in the configuration file.'
    ),
)
@click.option(
    '-I',
    '--ignore-subtitles',
    type=click.STRING,
    multiple=True,
    help='Subtitle ids to ignore (can be used multiple times).',
)
@click.option(
    '-a',
    '--age',
    type=AGE,
    help='Filter videos newer than AGE, e.g. 12h, 1w2d.',
)
@click.option(
    '--use-ctime/--no-use-ctime',
    is_flag=True,
    default=True,
    help=(
        'Use the latest of modification date and creation date to calculate the age. '
        'Otherwise, just use the modification date.'
    ),
)
@click.option(
    '-d',
    '--directory',
    type=click.STRING,
    metavar='DIR',
    help='Directory where to save subtitles, default is next to the video file.',
)
@click.option(
    '-e',
    '--encoding',
    type=click.STRING,
    metavar='ENC',
    default='utf-8',
    help='Force subtitle file encoding, set to an empty string to preserve the original encoding. Default is utf-8.',
)
@click.option(
    '-F',
    '--subtitle-format',
    type=click.STRING,
    metavar='FORMAT',
    default='',
    help="Force subtitle format, set to an empty string to preserve the original format. Default is ''.",
)
@click.option(
    '-s',
    '--single',
    is_flag=True,
    default=False,
    help=(
        'Save subtitle without language code in the file name, i.e. use .srt extension. '
        'Do not use this unless your media player requires it.'
    ),
)
@click.option(
    '--force-external-subtitles',
    is_flag=True,
    default=False,
    help='Force download even if an external subtitle already exists. Superseded by `--force`.',
)
@click.option(
    '--force-embedded-subtitles',
    is_flag=True,
    default=False,
    help='Force download even if an embedded subtitle already exists. Superseded by `--force`.',
)
@click.option(
    '-f',
    '--force',
    is_flag=True,
    default=False,
    help=(
        'Force download even if a subtitle already exists. '
        'Supersedes `--force-external-subtitles` and `--force-embedded-subtitles`.'
    ),
)
@click.option(
    '-W',
    '--skip-wrong-fps',
    is_flag=True,
    default=False,
    help='Skip subtitles with an FPS that do not match the video (if it can be detected).',
)
@click.option(
    '-fo',
    '--foreign-only',
    'foreign_only',
    is_flag=True,
    flag_value=True,
    multiple=True,
    deprecated=(
        'use `--subtitle-categories fo,n,hi` to favor fo (the current fallback) or `--subtitle-categories fo` '
        'to download fo only.'
    ),
    help='Prefer foreign-only subtitles.',
)
@click.option(
    '-FO',
    '--no-foreign-only',
    'foreign_only',
    is_flag=True,
    flag_value=False,
    multiple=True,
    deprecated=(
        'use `--subtitle-categories n,hi,fo` to disfavor fo (the current fallback) or `--subtitle-categories n,hi` '
        'to skip fo.'
    ),
    help='Disfavor foreign-only subtitles.',
)
@click.option(
    '-hi',
    '--hearing-impaired',
    'hearing_impaired',
    is_flag=True,
    flag_value=True,
    multiple=True,
    deprecated=(
        'use `--subtitle-categories hi,n,fo` to favor hi (the current fallback) or `--subtitle-categories hi` '
        'to download hi only.'
    ),
    help='Prefer hearing-impaired subtitles.',
)
@click.option(
    '-HI',
    '--no-hearing-impaired',
    'hearing_impaired',
    is_flag=True,
    flag_value=False,
    multiple=True,
    deprecated=(
        'use `--subtitle-categories n,fo,hi` to disfavor hi (the current fallback) or `--subtitle-categories n,fo` '
        'to skip hi.'
    ),
    help='Disfavor hearing-impaired subtitles.',
)
@click.option(
    '-C',
    '--subtitle-categories',
    type=click.STRING,
    default='',
    help=(
        'Comma-separated ordered list of subtitle categories to download. Skip one or two categories to filter out '
        'subtitles of these categories. The (exclusive) categories are: hi (hearing impaired), '
        'fo (foreign only) and n (narrative, standard subtitles). For instance, "hi,n,fo" would sort hearing impaired '
        'subtitles first and foreign only subtitles last; "hi" would only download hearing impaired subtitles. '
        'If set to an empty string (the default), no filtering or sorting is carried out.'
    ),
)
@click.option(
    '-m',
    '--min-score',
    type=click.IntRange(0, 100),
    default=0,
    help='Minimum score for a subtitle to be downloaded (0 to 100).',
)
@click.option(
    '--language-type-suffix/--no-language-type-suffix',
    is_flag=True,
    type=bool,
    default=None,
    deprecated='use `--category-suffix` instead',
    help=(
        'Add a suffix ("hi" or "fo") to the saved subtitle name with the subtitle category, '
        'hearing impaired or foreign only.'
    ),
)
@click.option(
    '--category-suffix/--no-category-suffix',
    is_flag=True,
    default=False,
    help=(
        'Add a suffix ("hi" or "fo") to the saved subtitle name with the subtitle category, '
        'hearing impaired or foreign only.'
    ),
)
@click.option(
    '--language-format',
    default='alpha2',
    help='Format of the language code in the saved subtitle name. Default is a 2-letter language code.',
)
@click.option(
    '-w',
    '--max-workers',
    type=click.IntRange(0, 50),
    default=0,
    help='Maximum number of threads to use. Default to the number of providers if set to 0.',
)
@click.option(
    '--max-concurrency',
    type=click.IntRange(1, 50),
    default=DEFAULT_MAX_CONCURRENCY,
    help='Maximum number of asynchronous concurrent connections.',
)
@click.option(
    '-t',
    '--timeout',
    type=click.FloatRange(min=0, clamp=True),
    default=DEFAULT_TIMEOUT,
    help=(
        'General connection timeout in seconds. Set to 0 to disable. It can be overridden '
        'to a shorter value for each provider.'
    ),
)
@click.option(
    '-ai',
    '--machine-generated',
    type=click.Choice(['allow', 'disallow', 'default']),
    default='default',
    help='Policy for listing machine generated subtitles: allow, disallow or use each provider default.',
)
@click.option(
    '-z/-Z',
    '--archives/--no-archives',
    default=True,
    show_default=True,
    help=f'Scan archives for videos (supported extensions: {", ".join(ARCHIVE_EXTENSIONS)}).',
)
@click.option(
    '--use-absolute-path',
    type=click.Choice(['fallback', 'always', 'never']),
    default='fallback',
    show_default=True,
    show_choices=True,
    help=(
        'Convert the given path to an absolute path if "always" or leave the path as-is if "never". '
        'If "fallback", first try without converting to absolute path, then if the guess failed, '
        'retry after converting to absolute path.'
    ),
)
@click.option(
    '-n',
    '--name',
    type=click.STRING,
    metavar='NAME',
    multiple=True,
    help=(
        'Name used instead of the path name for guessing information about the file '
        '(can be used multiple times). If used with a directory, `name` is passed to ALL the files. '
        'NAME may also be a sed-like substitution `s/pattern/replacement/flags`, applied '
        r'to each file path individually: back-references (\1, \2, ...) are available in '
        'the replacement, `&` is a literal character (unlike in sed) and the `g` (replace all) and `i` '
        '(case-insensitive) flags are supported. When used multiple times, the substitutions are '
        'applied in the order they are provided, mixing a static name with substitutions '
        '(or with other static names) is not allowed and it will result in an error.'
    ),
)
@click.option('-v', '--verbose', count=True, help='Increase verbosity.')
@click.argument('path', type=click.Path(), required=True, nargs=-1)
@click.pass_obj
def download(
    obj: dict[str, Any],
    provider: Sequence[str],
    extend_provider: Sequence[str],
    ignore_provider: Sequence[str],
    refiner: Sequence[str],
    extend_refiner: Sequence[str],
    ignore_refiner: Sequence[str],
    ignore_subtitles: Sequence[str],
    language: Sequence[Language],
    age: timedelta | None,
    use_ctime: bool,
    directory: str | None,
    encoding: str | None,
    subtitle_format: str | None,
    single: bool,
    force_external_subtitles: bool,
    force_embedded_subtitles: bool,
    force: bool,
    skip_wrong_fps: bool,
    hearing_impaired: tuple[bool | None, ...],
    foreign_only: tuple[bool | None, ...],
    subtitle_categories: str,
    min_score: int,
    language_type_suffix: bool | None,
    category_suffix: bool,
    language_format: str,
    max_workers: int,
    max_concurrency: int,
    timeout: float,
    machine_generated: str,
    archives: bool,
    use_absolute_path: str,
    name: Sequence[str],
    verbose: int,
    path: list[str],
) -> None:
    """Download best subtitles.

    PATH can be an directory containing videos, a video file path or a video file name. It can be used multiple times.

    If an existing subtitle is detected (external or embedded) in the correct language, the download is skipped for
    the associated video.

    """
    # process parameters
    language_set = set(language)

    # no encoding specified, default to None. Also convert to None --encoding=''
    if not encoding or encoding in ['""', "''"]:
        encoding = None
    # no subtitle_format specified, default to None Also convert to None --subtitle_format=''
    if not subtitle_format or subtitle_format in ['""', "''"]:
        subtitle_format = None

    # build the per-file name resolver (static name or sed-like substitutions)
    try:
        name_resolver = NameResolver.from_name(name)
    except ValueError as e:
        raise click.BadParameter(str(e), param_hint='--name') from e

    # TODO: deprecate
    # subtitle category
    hearing_impaired_flag: bool | None = None
    if len(hearing_impaired) > 0:
        hearing_impaired_flag = hearing_impaired[-1]
    foreign_only_flag: bool | None = None
    if len(foreign_only) > 0:
        foreign_only_flag = foreign_only[-1]
    if hearing_impaired_flag is not None:
        subtitle_categories = 'hi,n,fo' if hearing_impaired_flag else 'n,fo,hi'
    elif foreign_only_flag is not None:
        subtitle_categories = 'fo,n,hi' if foreign_only_flag else 'n,hi,fo'

    if language_type_suffix in [False, True]:  # pragma: no cover
        msg = '`--[no-]language_type_suffix` has been renamed `--[no-]category-suffix`'
        warnings.warn(msg, DeprecationWarning, stacklevel=2)
        category_suffix = language_type_suffix

    logger.info('Download with subliminal version %s', __version__)
    # Make sure verbose is maximal if debug is specified to show ALL the messages
    debug = obj.get('debug', False)
    if debug:
        verbose = 3

    # parse list of refiners
    use_providers = merge_extend_and_ignore_unions(
        {
            'select': provider,
            'extend': extend_provider,
            'ignore': ignore_provider,
        },
        obj['provider_lists'],
        get_default_providers(),
    )
    logger.info('Use providers: %s', use_providers)
    use_refiners = merge_extend_and_ignore_unions(
        {
            'select': refiner,
            'extend': extend_refiner,
            'ignore': ignore_refiner,
        },
        obj['refiner_lists'],
        get_default_refiners(),
    )
    logger.info('Use refiners: %s', use_refiners)

    # Convert to absolute path only with 'always'
    absolute_path = use_absolute_path == 'always'

    # scan videos
    videos = []
    ignored_videos = []
    errored_paths = []
    with click.progressbar(path, label='Collecting videos', item_show_func=lambda p: p or '') as bar:
        for p in bar:
            if debug:
                # print a new line, so the logs appear below the progressbar
                click.echo()
            # expand user in case an absolute path is provided
            p = os.path.expanduser(p)
            logger.debug('Collecting path %s', p)

            # collect files from directory
            collected_filepaths = [p]
            if os.path.isdir(p):
                # collect video files
                try:
                    collected_filepaths = collect_video_filepaths(p, age=age, archives=archives, use_ctime=use_ctime)
                except ValueError:  # pragma: no cover
                    logger.exception('Unexpected error while collecting directory path %s', p)
                    errored_paths.append(p)
                    continue

            # scan videos
            video_candidates: set[Video] = set()
            for filepath in collected_filepaths:
                # Try scanning the video at path
                video = scan_video_path(
                    filepath, absolute_path=absolute_path, name=name_resolver, verbose=verbose, debug=debug
                )
                if video is None:
                    # Fallback to scanning with absolute path
                    if use_absolute_path == 'fallback':
                        video = scan_video_path(
                            filepath,
                            absolute_path=True,
                            name=name_resolver,
                            verbose=verbose,
                            debug=debug,
                        )
                    # Cannot scan the video
                    if video is None:
                        errored_paths.append(filepath)
                        continue

                # Set the use_time attribute before refining
                video.use_ctime = use_ctime
                video_candidates.add(video)

            # check and refine videos
            refined_videos = refine(
                video_candidates,
                languages=language_set,
                refiners=use_refiners,
                refiner_configs=obj['refiner_configs'],
                check_kwargs={'languages': language_set, 'age': age, 'undefined': single},
                embedded_subtitles=not force and not force_embedded_subtitles,
                external_subtitles=not force and not force_external_subtitles,
                directory=directory,
                providers=use_providers,
            )
            videos.extend(list(refined_videos))
            ignored_videos.extend(list(video_candidates - refined_videos))

    # output errored paths
    if verbose > 0:
        for p in errored_paths:
            click.secho(f'{p} errored', fg='red')

    # output ignored videos
    if verbose > 1:
        for video in ignored_videos:
            video_name = os.path.split(video.name)[1]
            msg = f'{video_name!r} ignored'
            # Add information about existing subtitle languages
            langs = ', '.join(str(s) for s in video.subtitle_languages) or 'none'
            days = f'{video.age.days:d} day{"s" if video.age.days > 1 else ""}'
            msg += f' - existing subtitles: {langs}'
            # Add information about the video age
            if video.exists:
                days = f'{video.age.days:d} day{"s" if video.age.days > 1 else ""}'
                msg += f' - age: {days}'
            else:
                msg += ' - not a video file'
            click.secho(msg, fg='yellow')

    # report collected videos
    click.echo(
        '{} collected / {} ignored / {}'.format(
            plural(len(videos), 'video', fg='green' if videos else None),
            plural(len(ignored_videos), 'video', fg='yellow' if ignored_videos else None),
            plural(len(errored_paths), 'error', fg='red' if errored_paths else None),
        ),
    )

    # exit if no video collected; ignored videos already have subtitles, so
    # there was nothing to do and that is not a failure
    if not videos:
        if ignored_videos and not errored_paths:
            return
        raise click.exceptions.Exit(1)

    # exit if no providers are used
    if len(use_providers) == 0:
        click.echo('No provider was selected to download subtitles.')
        if verbose > 0:  # pragma: no cover
            if 'ALL' in ignore_provider:
                click.echo('All ignored from CLI argument: `--ignore-provider=ALL`')
            elif 'ALL' in obj['provider_lists']['ignore']:
                config_ignore = list(obj['provider_lists']['ignore'])
                click.echo(f'All ignored from configuration: `ignore_provider={config_ignore}`')
        raise click.exceptions.Exit(1)

    # download best subtitles
    downloaded_subtitles = list_subtitles(
        videos,
        language_set,
        providers=use_providers,
        provider_configs=obj['provider_configs'],
        debug=debug,
        max_workers=max_workers,
        max_concurrency=max_concurrency,
        timeout=timeout,
        machine_generated=machine_generated,
        min_score=min_score,
        subtitle_categories=subtitle_categories,
        skip_wrong_fps=skip_wrong_fps,
        only_one=single,
        ignore_subtitles=ignore_subtitles,
    )

    # save subtitles
    total_subtitles = 0
    for v, subtitles in downloaded_subtitles.items():
        saved_subtitles = save_subtitles(
            v,
            subtitles,
            single=single,
            directory=directory,
            encoding=encoding,
            subtitle_format=subtitle_format,
            category_suffix=category_suffix,
            language_format=language_format,
        )
        total_subtitles += len(saved_subtitles)

        if verbose > 0:
            click.echo(f'{plural(len(saved_subtitles), "subtitle")} downloaded for {os.path.split(v.name)[1]}')

        if verbose > 1:
            for s in saved_subtitles:
                matches = s.get_matches(v)
                score = compute_score(s, v)

                # score color
                score_color = None
                scores = get_scores(v)
                if isinstance(v, Movie):  # pragma: no cover
                    if score < scores['title']:
                        score_color = 'red'
                    elif score < scores['title'] + scores['year'] + scores['release_group']:
                        score_color = 'yellow'
                    else:
                        score_color = 'green'
                elif isinstance(v, Episode):  # pragma: no cover
                    if score < scores['series'] + scores['season'] + scores['episode']:
                        score_color = 'red'
                    elif score < scores['series'] + scores['season'] + scores['episode'] + scores['release_group']:
                        score_color = 'yellow'
                    else:
                        score_color = 'green'

                # scale score from 0 to 100
                scaled_score = score * 100 / scores['hash']

                # echo some nice colored output
                language_str = (
                    s.language.name if s.language.country is None else f'{s.language.name} ({s.language.country.name})'
                )
                click.echo(
                    '  - [{score}] {language} subtitle from {provider_name} (match on {matches})'.format(
                        score=click.style(f'{scaled_score:5.1f}', fg=score_color, bold=score >= scores['hash']),
                        language=language_str,
                        provider_name=s.provider_name,
                        matches=', '.join(sorted(matches, key=lambda m: scores.get(m, 0), reverse=True)),
                    ),
                )

    if verbose == 0:
        click.echo(f'Downloaded {plural(total_subtitles, "subtitle")}')

    # Scripts need to tell "downloaded something" from "found nothing":
    # both used to exit with status 0 (see #1049).
    if total_subtitles == 0:
        raise click.exceptions.Exit(1)


def scan_video_path(
    filepath: str | os.PathLike[str],
    *,
    name: str | NameResolver | None = None,
    absolute_path: bool = False,
    verbose: int = 0,
    debug: bool = False,
) -> Video | None:
    """Try to scan a video at path, with a option to convert to absolute path before."""
    exists = os.path.exists(filepath)
    # Take the absolute path, and only if the path exists
    if absolute_path and exists:
        filepath = os.path.abspath(filepath)
    # Resolve the name for this specific file, after the conversion to absolute path
    file_name = name(filepath) if isinstance(name, NameResolver) else name
    # Used for print
    filepath_or_name = f'{filepath} ({file_name})' if file_name else filepath

    try:
        video = scan_path(filepath, name=file_name)

    except GuessingError as e:
        logger.exception(
            'Cannot guess information about %s %s',
            'path' if exists else 'non-existing path',
            filepath_or_name,
        )
        # Show a simple error message
        if verbose > 0:  # pragma: no cover
            # new line was already added with debug
            if not debug:
                click.echo()
            click.secho(e, fg='yellow')
        return None

    except ValueError:  # pragma: no cover
        logger.exception(
            'Unexpected error while collecting %s %s',
            'path' if exists else 'non-existing path',
            filepath_or_name,
        )
        return None

    return video


def list_subtitles(*args: Any, **kwargs: Any) -> dict[Video, list[Subtitle]]:
    """Synchronous wrapper around :func:`async_list_subtitles`."""
    _check_no_running_loop()
    return asyncio.run(async_list_subtitles(*args, **kwargs))


async def async_list_subtitles(
    videos: Sequence[Video],
    language_set: Set[Language],
    *,
    providers: Sequence[str] | None = None,
    provider_configs: dict[str, Any] | None = None,
    debug: bool = False,
    min_score: int = 0,
    max_workers: int = DEFAULT_MAX_WORKERS,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: float = DEFAULT_TIMEOUT,
    machine_generated: Literal['allow', 'disallow', 'default'] = 'default',
    **kwargs: Any,
) -> dict[Video, list[Subtitle]]:
    """List subtitles from asynchronous AsyncRefinerPool."""
    providers = providers or []
    provider_configs = provider_configs or {}

    downloaded_subtitles = defaultdict(list)
    async with AsyncProviderPool(
        providers=providers,
        provider_configs=provider_configs,
        max_workers=max_workers,
        max_concurrency=max_concurrency,
        timeout=timeout,
        machine_generated=machine_generated,
    ) as pp:
        with click.progressbar(
            videos,
            label='Downloading subtitles',
            item_show_func=lambda v: os.path.split(v.name)[1] if v is not None else '',
        ) as bar:
            for v in bar:
                if debug:
                    # print a new line, so the logs appear below the progressbar
                    click.echo()
                scores = get_scores(v)
                subtitles = await pp.list_subtitles(v, language_set - v.subtitle_languages)
                downloaded_subtitles[v] = await pp.download_best_subtitles(
                    subtitles,
                    v,
                    language_set,
                    min_score=scores['hash'] * min_score // 100,
                    **kwargs,
                )

        if pp.failed_providers:
            click.secho(
                format_provider_errors(pp.failed_providers, pp.discarded_providers, video_count=len(videos)),
                fg='yellow',
            )
    return downloaded_subtitles
